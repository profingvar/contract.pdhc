"""Auto-emit PatientConsent on contract.pdhc lifecycle events (#231).

When a contract is in force (status executed / renewed -- an offer or an
executable draft is not yet an agreement) and has a patient in ``signer[]``, post a PatientConsent
row to ips.pdhc. The consent's ``grantee_caregiver_guid`` is the
contract's provider org (extracted from ``party[role=provider]``);
its ``granted_via='contract'``; its ``contract_guid`` is the linkback;
and ``expires_at`` mirrors the contract's ``period.end`` when present.

When the contract is cancelled / terminated / revoked / rejected /
entered-in-error / deleted, or a patient signer or provider org is removed
on update, the revoke path POSTs to the consent's revoke endpoint with a reason
linking back to this contract.

Idempotency: before posting a grant, GET the patient's consents
(including revoked ones) and skip when an active one already names this
``contract_guid`` and this grantee. Re-signing the same contract (PUT to
the same id) is therefore a no-op for ANY patient/grantee pair that's
already covered.

A revoked consent for the same contract + grantee also blocks the grant,
unless this service revoked it (reason starts with one of
``_OWN_REVOKE_REASONS``): a patient's own revocation must never be undone
by a later write or by ``reconcile-consents``.

Best-effort: HTTP failures are logged at WARNING and swallowed so a
flaky IPS doesn't break the contract write. The contract author
should never lose work because consent emission is sluggish — the
follow-up reconciliation job (out of scope here) is the recovery
path.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Iterable, Optional

import requests as http_requests
from flask import current_app


log = logging.getLogger(__name__)


_LIFECYCLE_GRANT_STATUSES = (
    "executed", "renewed",
)
_LIFECYCLE_REVOKE_STATUSES = (
    "cancelled", "terminated", "revoked", "rejected", "entered-in-error",
)

# Prefixes of the revoke reasons written by this service. Anything else
# (a patient's own words, or no reason at all) is someone else's decision.
_OWN_REVOKE_REASONS = (
    "contract_status:",
    "reconcile:contract_status:",
    "contract_deleted:",
    "contract_party_removed:",
)


# ---------------------------------------------------------------------------
# FHIR parsing
# ---------------------------------------------------------------------------

def _extract_patient_signers(contract_resource: dict) -> list[str]:
    """Patient GUIDs from ``contract.signer[].party.reference``.

    FHIR Contract.signer[].party is a Reference. We accept either a
    single party object (older shapes) or the canonical list form.
    """
    out: list[str] = []
    seen: set[str] = set()
    for signer in contract_resource.get("signer") or []:
        if not isinstance(signer, dict):
            continue
        party = signer.get("party")
        parties = party if isinstance(party, list) else [party]
        for p in parties:
            ref = (p or {}).get("reference", "") if isinstance(p, dict) else ""
            if not isinstance(ref, str):
                continue
            if ref.startswith("Patient/"):
                guid = ref.split("/", 1)[1]
                if guid and guid not in seen:
                    seen.add(guid)
                    out.append(guid)
    return out


def _extract_provider_org_guids(contract_resource: dict) -> list[str]:
    """First-level provider organisation GUIDs from
    ``party[role=provider].reference``. Mirrors the helper inside
    ``main._extract_contract_parties`` (kept private here to avoid
    main.py import cycles)."""
    out: list[str] = []
    seen: set[str] = set()
    for party in contract_resource.get("party") or []:
        if not isinstance(party, dict):
            continue
        role_codes: list[str] = []
        for role in party.get("role") or []:
            for c in (role or {}).get("coding") or []:
                code = (c or {}).get("code")
                if code:
                    role_codes.append(code)
        if "provider" not in role_codes:
            continue
        for ref in party.get("reference") or []:
            ref_str = (ref or {}).get("reference", "") if isinstance(ref, dict) else ""
            if ref_str.startswith("Organization/"):
                guid = ref_str.split("/", 1)[1]
                if guid and guid not in seen:
                    seen.add(guid)
                    out.append(guid)
    return out


def _extract_expires_at(contract_resource: dict) -> Optional[str]:
    """Contract.period.end as an ISO-8601 string, or None when absent."""
    period = contract_resource.get("period") or {}
    end = period.get("end")
    if isinstance(end, str) and end.strip():
        return end
    return None


# ---------------------------------------------------------------------------
# IPS calls
# ---------------------------------------------------------------------------

def _ips_base() -> str:
    return (current_app.config.get("IPS_BASE_URL") or "").rstrip("/")


def _ips_headers() -> dict:
    from .session_headers import outbound_session_headers
    h = {"Accept": "application/json", "Content-Type": "application/json"}
    key = current_app.config.get("IPS_API_KEY") or \
        current_app.config.get("INTERNAL_SERVICE_KEY") or ""
    if key:
        # ips require_auth reads ONLY the Authorization header (Bearer/ApiKey);
        # X-API-Key is silently ignored → 401 (same bug fixed for request→ips
        # in #558). Send the ApiKey scheme.
        h["Authorization"] = f"ApiKey {key}"
    h.update(outbound_session_headers())
    return h


def _norm(guid) -> str:
    """GUIDs compare case-insensitively (eps returns them lower-case)."""
    return str(guid or "").lower()


def _is_revoked(consent: dict) -> bool:
    return bool(consent.get("revoked_at"))


def _is_active(consent: dict) -> bool:
    # eps reports is_active=False for expired as well as revoked rows.
    return not _is_revoked(consent) and consent.get("is_active") is not False


def _blocks_regrant(consent: dict) -> bool:
    """True for a revocation this service did not make (e.g. the patient's)."""
    if not _is_revoked(consent):
        return False
    reason = consent.get("revoked_reason") or ""
    return not reason.startswith(_OWN_REVOKE_REASONS)


def _is_past(iso: Optional[str]) -> bool:
    if not iso:
        return False
    try:
        end = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return False
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    return end <= datetime.now(timezone.utc)


def _list_consents(patient_guid: str) -> Optional[list[dict]]:
    """All consents, revoked and expired included, or ``None`` when eps did not answer 200.

    #1030: this used to return ``[]`` on ANY failure, so a 403 read as
    "this patient has no consents" -- the emitter then posted into the same
    refusal and the revoke path revoked nothing, both silently. ``None``
    lets the callers count the failure instead of mistaking it for data.
    """
    base = _ips_base()
    if not base:
        return []
    try:
        r = http_requests.get(
            f"{base}/api/v1/patients/{patient_guid}/consents",
            params={"active": "false"},
            headers=_ips_headers(),
            timeout=5,
        )
    except http_requests.RequestException as e:
        log.warning("ips list consents failed for %s: %s",
                    patient_guid[:12], e)
        return None
    if r.status_code != 200:
        log.warning("ips list consents %s -> %s", patient_guid[:12],
                    r.status_code)
        return None
    payload = r.json() or {}
    items = payload.get("items") or []
    return [it for it in items if isinstance(it, dict)]


def _post_grant(
    patient_guid: str,
    *,
    grantee_caregiver_guid: str,
    contract_guid: str,
    expires_at: Optional[str],
    note: Optional[str],
) -> bool:
    base = _ips_base()
    if not base:
        return False
    body = {
        "grantee_caregiver_guid": grantee_caregiver_guid,
        "granted_via": "contract",
        "contract_guid": contract_guid,
    }
    if expires_at:
        body["expires_at"] = expires_at
    if note:
        body["granted_note"] = note
    try:
        r = http_requests.post(
            f"{base}/api/v1/patients/{patient_guid}/consents",
            headers=_ips_headers(),
            json=body, timeout=5,
        )
    except http_requests.RequestException as e:
        log.warning("ips grant consent failed for %s: %s",
                    patient_guid[:12], e)
        return False
    if r.status_code == 409:
        # IPS server-side duplicate check fired; nothing wrong with that
        # — treat as success (idempotency at the other end).
        return True
    if r.status_code not in (200, 201):
        log.warning(
            "ips grant consent %s -> %s body=%s",
            patient_guid[:12], r.status_code, r.text[:200],
        )
        return False
    return True


def _post_revoke(
    patient_guid: str, consent_guid: str, *, reason: str,
) -> bool:
    base = _ips_base()
    if not base:
        return False
    try:
        r = http_requests.post(
            f"{base}/api/v1/patients/{patient_guid}/"
            f"consents/{consent_guid}/revoke",
            headers=_ips_headers(),
            json={"reason": reason}, timeout=5,
        )
    except http_requests.RequestException as e:
        log.warning("ips revoke consent failed for %s/%s: %s",
                    patient_guid[:12], consent_guid[:12], e)
        return False
    if r.status_code in (200, 409):  # 409 = already revoked/expired
        return True
    log.warning("ips revoke consent %s/%s -> %s",
                patient_guid[:12], consent_guid[:12], r.status_code)
    return False


# ---------------------------------------------------------------------------
# Lifecycle hooks
# ---------------------------------------------------------------------------

def emit_patient_consents(contract_resource: dict) -> dict:
    """Idempotently emit PatientConsent rows for every patient signer.

    Returns a small summary suitable for logging:
      {posted: N, skipped: N, attempted: N, status: "ok"|"skipped"|"noop"}

    Behaviour:
      - status not in ``_LIFECYCLE_GRANT_STATUSES`` -> noop.
      - No patient signers -> noop.
      - No provider orgs -> noop (nothing to grant TO).
      - IPS_BASE_URL missing -> noop (local dev).
      - ``period.end`` already passed -> noop (an expired grant would be
        re-posted by every reconcile run).
      - For each (patient, grantee) cross-product: check the consents; if a
        row with the same ``contract_guid`` for that grantee is active, or
        was revoked by someone other than this service, skip; otherwise
        POST.
    """
    summary = {
        "posted": 0, "skipped": 0, "attempted": 0, "failed": 0,
        "status": "noop",
    }
    status = (contract_resource.get("status") or "").lower()
    if status not in _LIFECYCLE_GRANT_STATUSES:
        return summary
    if not _ips_base():
        return summary

    patients = _extract_patient_signers(contract_resource)
    grantees = _extract_provider_org_guids(contract_resource)
    if not patients or not grantees:
        return summary

    contract_guid = contract_resource.get("id", "")
    expires_at = _extract_expires_at(contract_resource)
    if _is_past(expires_at):
        return summary
    note = f"contract={contract_guid}"

    summary["status"] = "ok"
    for patient_guid in patients:
        consents = _list_consents(patient_guid)
        if consents is None:
            # Cannot tell what exists, so do not post blind; the hourly
            # reconcile retries. Counted, so the failure is visible (#1030).
            summary["failed"] += 1
            continue
        for grantee in grantees:
            summary["attempted"] += 1
            already = any(
                _norm(c.get("contract_guid")) == _norm(contract_guid)
                and _norm(c.get("grantee_caregiver_guid")) == _norm(grantee)
                and (_is_active(c) or _blocks_regrant(c))
                for c in consents
            )
            if already:
                summary["skipped"] += 1
                continue
            ok = _post_grant(
                patient_guid,
                grantee_caregiver_guid=grantee,
                contract_guid=contract_guid,
                expires_at=expires_at,
                note=note,
            )
            if ok:
                summary["posted"] += 1
            else:
                summary["failed"] += 1
    if summary["failed"]:
        summary["status"] = "error"
    return summary


def revoke_removed_parties(old_resource: dict, new_resource: dict) -> dict:
    """Revoke consents for patient signers / provider orgs that an update
    removed. ``old_resource`` is the contract as stored before the write."""
    contract_guid = new_resource.get("id", "")
    reason = f"contract_party_removed:{contract_guid}"
    old_patients = _extract_patient_signers(old_resource)
    new_patients = _extract_patient_signers(new_resource)
    gone_patients = [p for p in old_patients if p not in new_patients]
    gone_grantees = (
        {_norm(g) for g in _extract_provider_org_guids(old_resource)}
        - {_norm(g) for g in _extract_provider_org_guids(new_resource)}
    )
    summaries = {}
    if gone_patients:
        summaries["patients"] = revoke_patient_consents(
            new_resource, reason=reason, patients=gone_patients,
        )
    if gone_grantees:
        summaries["providers"] = revoke_patient_consents(
            new_resource, reason=reason, grantees=gone_grantees,
            patients=[p for p in old_patients if p in new_patients],
        )
    return summaries


def revoke_patient_consents(
    contract_resource: dict, *, reason: str,
    patients: Optional[Iterable[str]] = None,
    grantees: Optional[Iterable[str]] = None,
    keep_grantees: Optional[Iterable[str]] = None,
) -> dict:
    """Revoke every consent on ips.pdhc whose ``contract_guid`` matches.

    ``patients`` overrides the contract's patient signers; ``grantees``
    limits the revocation to those grantees, ``keep_grantees`` spares them.

    Used by:
      - status flip into ``_LIFECYCLE_REVOKE_STATUSES`` (update path)
      - DELETE /fhir/Contract/<guid>
      - a patient signer or provider org removed on update
    """
    summary = {
        "revoked": 0, "attempted": 0, "failed": 0, "status": "noop",
    }
    if not _ips_base():
        return summary
    if patients is None:
        patients = _extract_patient_signers(contract_resource)
    if not patients:
        return summary
    contract_guid = contract_resource.get("id", "")
    if grantees is not None:
        grantees = {_norm(g) for g in grantees}
    if keep_grantees is not None:
        keep_grantees = {_norm(g) for g in keep_grantees}

    summary["status"] = "ok"
    for patient_guid in patients:
        consents = _list_consents(patient_guid)
        if consents is None:
            # A failed list must not read as "nothing to revoke": the
            # consent would outlive its contract unnoticed (#1030).
            summary["failed"] += 1
            continue
        for c in consents:
            if (_norm(c.get("contract_guid")) != _norm(contract_guid)
                    or not _is_active(c)):
                continue
            grantee = _norm(c.get("grantee_caregiver_guid"))
            if grantees is not None and grantee not in grantees:
                continue
            if keep_grantees is not None and grantee in keep_grantees:
                continue
            consent_guid = c.get("guid")
            if not consent_guid:
                continue
            summary["attempted"] += 1
            if _post_revoke(
                patient_guid, consent_guid, reason=reason,
            ):
                summary["revoked"] += 1
            else:
                summary["failed"] += 1
    if summary["failed"]:
        summary["status"] = "error"
    return summary
