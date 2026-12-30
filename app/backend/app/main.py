from __future__ import annotations

import hmac
import logging
import os
import secrets
import time
from datetime import timedelta
from functools import wraps


import re

# #755: a FHIR Organization reference must carry a GUID. `Organization/None` is
# what a Python None looks like after an f-string, and it reads as a legitimate
# reference to everything downstream.
_ORG_GUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

import requests as http_requests

from flask import Flask, g, jsonify, redirect, render_template_string, request, session
from flask_cors import CORS
from flask_jwt_extended import JWTManager, create_access_token, get_jwt, jwt_required
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import Config
from .consent_emitter import (
    emit_patient_consents,
    revoke_patient_consents,
    revoke_removed_parties,
    _LIFECYCLE_REVOKE_STATUSES,
)
from .consent_reconciler import reconcile as reconcile_consents
from .db import make_engine, make_session_factory
from .fhir import (
    ACTIVE_SCOPE_STATUSES,
    build_capability_statement,
    has_explicit_concept_scope,
    ensure_contract_shape,
    get_contract_scope,
    scope_is_closed,
)
from .reform_identity import care_unit_guids_from_blob
from . import clinical_note
from .scope_validation import extract_scope_concept_guids, verify_concepts_exist
from .signer_resolver import verify_signer_references
from .models import Base, ContractRecord, User
from .security import hash_password, verify_password
from .sso import get_sso_login_url, validate_token

logger = logging.getLogger(__name__)


def _role_from_blob(blob: dict) -> str:
    """SSO access blob -> local role. Only a super user may edit contracts
    by hand (decision 2026-12-29); every other authenticated user, including
    professionals, is a reader. onboard.pdhc writes with X-Service-Key."""
    return "admin" if blob.get("is_su_admin") is True else "reader"


def create_app() -> Flask:
    app = Flask(__name__)
    app.config.from_object(Config)
    CORS(app, origins=os.getenv("CORS_ORIGINS", "*"))
    # One reverse proxy (host nginx) sits in front and appends the client
    # address to X-Forwarded-For. Without this every caller shares the
    # proxy's address, and therefore one rate-limit bucket.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)

    engine = make_engine(app.config["DATABASE_URL"])
    SessionLocal = make_session_factory(engine)

    def wait_for_db(timeout_s: int = 30) -> None:
        deadline = time.time() + timeout_s
        last_err: Exception | None = None
        while time.time() < deadline:
            try:
                with engine.connect() as conn:
                    conn.execute(text("SELECT 1"))
                return
            except (OperationalError, Exception) as e:
                last_err = e
                time.sleep(1)
        raise RuntimeError("Database not ready after waiting") from last_err

    wait_for_db(int(os.getenv("DB_WAIT_TIMEOUT_S", "30")))
    Base.metadata.create_all(engine)

    jwt = JWTManager(app)

    limiter = Limiter(
        key_func=get_remote_address,
        app=app,
        storage_uri=os.getenv("LIMITER_STORAGE_URI", "memory://"),
    )

    def db_session():
        return SessionLocal()

    def require_role(*roles: str, allow_service_key: bool = False):
        """Require a local JWT carrying one of `roles`.

        `allow_service_key=True` additionally accepts a valid
        `X-Service-Key` (#706). That path exists because a sibling service
        cannot obtain a contract.pdhc JWT at all: the only issuer is
        `/api/v1/auth/callback`, a browser redirect flow with CSRF state in
        a session. onboard.pdhc writes the agreement it has just negotiated
        and had nowhere to authenticate — it was sending the right
        credential at a door that had never been connected, since
        `require_service_key` and `INTERNAL_SERVICE_KEY` both already
        existed and were applied to nothing.

        The key is an ALTERNATIVE, never a replacement: a JWT caller is
        unaffected, and a caller with neither is still refused. The key is
        compared in constant time and is only honoured where a route opts
        in, so it cannot silently widen anything else.
        """
        def decorator(fn):
            @wraps(fn)
            def wrapper(*args, **kwargs):
                if allow_service_key:
                    expected = app.config.get("INTERNAL_SERVICE_KEY") or ""
                    provided = request.headers.get("X-Service-Key", "")
                    if expected and provided and hmac.compare_digest(
                            provided, expected):
                        g.service_caller = True
                        return fn(*args, **kwargs)

                # No key, or not offered: fall through to the JWT path,
                # which raises its own 401 when the header is missing.
                @jwt_required()
                def _jwt_path():
                    claims = get_jwt()
                    if claims.get("role") not in roles:
                        return jsonify({"error": "forbidden"}), 403
                    return fn(*args, **kwargs)

                return _jwt_path()

            return wrapper

        return decorator

    def require_service_key(fn):
        """Validate X-Service-Key header for internal service-to-service calls."""
        def wrapper(*args, **kwargs):
            key = app.config.get("INTERNAL_SERVICE_KEY")
            if not key:
                # Not configured → reject all. No details leaked.
                return jsonify({"error": "unauthorized"}), 401
            provided = request.headers.get("X-Service-Key", "")
            if not provided or not hmac.compare_digest(provided, key):
                return jsonify({"error": "unauthorized"}), 401
            return fn(*args, **kwargs)
        wrapper.__name__ = fn.__name__
        return wrapper

    def seed_admin_if_needed():
        if not app.config.get("AUTH_DISABLED"):
            return
        username = os.getenv("BOOTSTRAP_ADMIN_USERNAME")
        password = os.getenv("BOOTSTRAP_ADMIN_PASSWORD")
        if not username or not password:
            return
        with db_session() as s:
            existing = s.scalar(select(User).where(User.username == username))
            if existing:
                return
            s.add(
                User(
                    username=username,
                    password_hash=hash_password(password),
                    role="admin",
                    is_active=True,
                )
            )
            s.commit()

    seed_admin_if_needed()

    # ── Party extraction helper (used by internal scope endpoint) ──

    def _extract_contract_parties(contract_resource):
        """Pull requesting + provider org guids out of FHIR Contract.party[].

        Role conventions (matches contract.pdhc UI):
          payer    → requesting/ordering organisation
          provider → fulfilling organisation
        """
        requesting = None
        providers: list[str] = []
        for party in contract_resource.get("party", []) or []:
            role_codes = []
            for role in party.get("role", []) or []:
                for c in role.get("coding", []) or []:
                    if c.get("code"):
                        role_codes.append(c["code"])
            if not role_codes:
                continue
            org_guids = []
            for ref in party.get("reference", []) or []:
                ref_str = (ref or {}).get("reference", "")
                if ref_str.startswith("Organization/"):
                    org_guids.append(ref_str.split("/", 1)[1])
            if "payer" in role_codes and org_guids and requesting is None:
                requesting = org_guids[0]
            if "provider" in role_codes:
                providers.extend(org_guids)
        return {
            "requesting_org_guid": requesting,
            "provider_org_guids": providers,
        }

    # ── Auto-provision PAT helper ────────────────────────────────

    def _validate_scope_concepts(resource):
        """Verify every concept referenced in term[] exists in plan.pdhc.

        Returns a Flask response tuple on rejection, or None to proceed
        (#135). When STRICT_SCOPE_CONCEPTS is false, a plan.pdhc outage
        falls through to None — useful for local dev where plan isn't
        running. Audit logs the verdict either way.
        """
        guids = extract_scope_concept_guids(resource)
        ok, info = verify_concepts_exist(guids)
        app.logger.info(
            'contract scope concept validation: contract_id=%s guids=%d ok=%s info=%s',
            resource.get('id', '?'), len(guids), ok, info,
        )
        if ok:
            return None
        if info.get('missing'):
            return jsonify({
                'error': 'scope_concept_missing',
                'message': "One or more concept GUIDs in term[] do not exist in plan.pdhc",
                'missing_concept_guids': info['missing'],
            }), 422
        return jsonify({
            'error': 'scope_validation_unavailable',
            'message': 'plan.pdhc unreachable; cannot verify scope concepts',
            'detail': info.get('detail'),
        }), 503

    def _skip_auto_provision():
        """True when the caller asked us not to auto-provision a PAT (#599).

        Header `X-Skip-Auto-Provision: 1` (also true/yes). Only honoured on
        routes already gated by @require_role("admin"), so this is not a
        privilege the header itself grants.
        """
        return (request.headers.get("X-Skip-Auto-Provision") or "").strip().lower() in (
            "1", "true", "yes",
        )

    def _auto_provision_pat(contract_resource):
        """Extract provider org from contract party[] and ask request.pdhc to auto-provision a PAT."""
        request_base = app.config.get("REQUEST_BASE_URL", "").rstrip("/")
        service_key = app.config.get("INTERNAL_SERVICE_KEY", "")
        if not request_base or not service_key:
            return

        contract_guid = contract_resource.get("id", "")
        status = contract_resource.get("status", "")
        if status not in ("executed", "executable", "offered", "renewed"):
            return

        # Find provider org GUIDs from party[] with role "provider"
        for party in contract_resource.get("party", []):
            role_codings = []
            for role in party.get("role", []):
                role_codings.extend(role.get("coding", []))
            is_provider = any(c.get("code") == "provider" for c in role_codings)
            if not is_provider:
                continue

            for ref in party.get("reference", []):
                ref_str = ref.get("reference", "")
                if ref_str.startswith("Organization/"):
                    provider_org_guid = ref_str.split("/", 1)[1]
                    # #755: three live contracts carry `Organization/None` —
                    # a Python None formatted straight into a FHIR reference by
                    # whatever built them. Splitting on "/" yields the literal
                    # string "None", and without this guard it is POSTed to
                    # request.pdhc as the provider org, minting a Provider
                    # Access Token bound to an organisation called "None".
                    #
                    # No such PAT exists today, so the risk was latent — but the
                    # path is live and all three contracts are `executed`, which
                    # is in the trigger list above.
                    if not _ORG_GUID_RE.match(provider_org_guid):
                        app.logger.warning(
                            "contract %s names provider %r, which is not a GUID "
                            "— refusing to auto-provision a PAT for it (#755)",
                            contract_guid, ref_str)
                        continue
                    try:
                        from .session_headers import outbound_session_headers
                        resp = http_requests.post(
                            f"{request_base}/api/v1/internal/auto-provision-pat",
                            json={
                                "provider_org_guid": provider_org_guid,
                                "contract_guid": contract_guid,
                            },
                            headers={"X-Service-Key": service_key,
                                     **outbound_session_headers()},
                            timeout=10,
                        )
                        logger.info(
                            "Auto-provision PAT for org=%s contract=%s → %s",
                            provider_org_guid, contract_guid, resp.status_code,
                        )
                    except http_requests.RequestException as e:
                        logger.warning(
                            "Failed to auto-provision PAT for org=%s: %s",
                            provider_org_guid, e,
                        )

    def _emit_consents_for_lifecycle(contract_resource):
        """Dispatch to the consent emitter on status change.

        - executed / renewed -> emit grants for each patient signer.
        - End-of-life statuses (_LIFECYCLE_REVOKE_STATUSES) -> revoke
          any consents that linked back to this contract.

        Best-effort; ips-side failures are logged but never propagate
        to the contract write."""
        try:
            status = (contract_resource.get("status") or "").lower()
            if status in _LIFECYCLE_REVOKE_STATUSES:
                summary = revoke_patient_consents(
                    contract_resource,
                    reason=f"contract_status:{status}",
                )
                logger.info(
                    "contract consent revoke contract=%s status=%s -> %s",
                    contract_resource.get("id", "?"), status, summary,
                )
            else:
                summary = emit_patient_consents(contract_resource)
                logger.info(
                    "contract consent emit contract=%s status=%s -> %s",
                    contract_resource.get("id", "?"), status, summary,
                )
        except Exception:
            logger.warning(
                "consent emitter raised for contract %s",
                contract_resource.get("id", "?"), exc_info=True,
            )

    # ── Health ────────────────────────────────────────────────────

    @app.get("/health")
    def health():
        # Shape per CLAUDE.md §10 — matches cgm.pdhc / plan.pdhc.
        db_ok = False
        try:
            with db_session() as s:
                s.execute(text("SELECT 1"))
            db_ok = True
        except Exception:  # noqa: S110 - reported as 503 below
            pass
        status = "ok" if db_ok else "degraded"
        code = 200 if db_ok else 503
        resp = jsonify({
            "status": status,
            "database": "connected" if db_ok else "unavailable",
            "service": "contract.pdhc",
            "version": os.environ.get("APP_VERSION", "dev"),
        })
        # Ticket #70 / CLAUDE.md §10: let www.pdhc.se/services.html read the
        # JSON body cross-origin so it can drive real status/DB dots. Specific
        # origin + Vary: Origin (not "*") keeps future Allow-Credentials
        # spec-compliant.
        resp.headers["Access-Control-Allow-Origin"] = "https://www.pdhc.se"
        resp.headers["Access-Control-Allow-Methods"] = "GET"
        resp.headers["Vary"] = "Origin"
        resp.headers["Cache-Control"] = "no-store"
        return resp, code

    # ── SSO Auth (H1–H4) ─────────────────────────────────────────

    @app.get("/api/v1/auth/login")
    def sso_login():
        """H1 — redirect to SSO for authentication."""
        if app.config.get("AUTH_DISABLED"):
            # The SPA now NAVIGATES here rather than rendering a button, so a
            # JSON body at this URL would put raw JSON in the browser window
            # with no way back. Redirect onto the SPA's own stop-surface
            # instead, which already knows how to display an `sso_error`.
            #
            # AUTH_DISABLED is local-dev only (Rule 23) and production is
            # false, so this is about not leaving a dead end in dev — not
            # about a production path.
            base = os.getenv("PUBLIC_WEB_URL", "")
            return redirect(
                f"{base}/?sso_error=Auth+disabled+(AUTH_DISABLED%3Dtrue)"
                "+%E2%80%94+no+SSO+handshake+in+local+dev")
        state = secrets.token_urlsafe(32)
        session["sso_state"] = state
        return redirect(get_sso_login_url(state))

    @app.get("/api/v1/auth/callback")
    def sso_callback():
        """H3→H4 — receive JWT from SSO redirect, validate, issue local JWT."""
        if app.config.get("AUTH_DISABLED"):
            return jsonify({"error": "Auth disabled"}), 400

        # Check for SSO error response
        error = request.args.get("error")
        if error:
            desc = request.args.get("error_description", "Authentication failed")
            return redirect(f"/?sso_error={desc}")

        # CSRF state validation
        state = request.args.get("state", "")
        expected_state = session.pop("sso_state", None)
        if not state or state != expected_state:
            return redirect("/?sso_error=CSRF+state+mismatch")

        token = request.args.get("token", "")
        if not token:
            return redirect("/?sso_error=No+token+received")

        # H4 — validate token with SSO
        blob = validate_token(token)
        if blob is None:
            return redirect("/?sso_error=Token+validation+failed")

        # Ticket #55 / SSO #43: refuse to mint a local JWT while SSO requires
        # a password change. Bounce the user to SSO's change-password page;
        # once cleared there, a second SSO login will land here with the
        # flag off and minting proceeds normally.
        if blob.get("must_change_password"):
            sso_base = app.config["SSO_BASE_URL"].rstrip("/")
            return redirect(f"{sso_base}/change-password")

        # Map SSO access blob to local JWT claims
        role = _role_from_blob(blob)
        local_token = create_access_token(
            identity=blob.get("user_guid", "sso-user"),
            additional_claims={
                "role": role,
                "email": blob.get("email", ""),
                "user_type": blob.get("user_type", ""),
                "user_guid": blob.get("user_guid", ""),
                "is_su_admin": blob.get("is_su_admin", False),
                # M0 #409: the legacy-named claims are now SOURCED from the
                # reform fields (affiliations[]/session_phases) with a
                # legacy-blob fallback, so they stay populated after sso
                # stops dual-emitting organization_ids/effective_phases.
                "effective_phases": (blob.get("session_phases")
                                     or blob.get("effective_phases", [])),
                "organization_ids": (care_unit_guids_from_blob(blob)
                                     or blob.get("organization_ids", [])),
                # Reform identity (M0 #414), dual with the legacy fields above.
                "session_phases": blob.get("session_phases", []),
                "care_unit_guids": care_unit_guids_from_blob(blob),
                "sso": True,
            },
            expires_delta=timedelta(hours=8),
        )

        # Redirect to SPA with the JWT in query param
        base_url = os.getenv("PUBLIC_WEB_URL", "")
        return redirect(f"{base_url}/?sso_token={local_token}")

    @app.get("/api/v1/auth/logout")
    def sso_logout():
        """Log out HERE and at sso.pdhc (operator 2026-12-03: after Logout,
        "Sign in" let them straight back in without credentials).

        The SPA's Logout used to drop only its own local JWT, so the browser's
        sso.pdhc session lived on and the next "Sign in" round-trip came back
        authenticated with no password. Same fix as dashboard/rosetta/request:
        a logged-out page that POSTs to sso.pdhc /logout in a hidden frame,
        which also bumps the user's revocation epoch (#862) so every SSO token
        of theirs stops validating."""
        session.clear()
        base = (app.config.get("SSO_BASE_URL") or "").rstrip("/")
        sso_logout_url = f"{base}/logout" if base and not app.config.get("AUTH_DISABLED") else ""
        body = render_template_string(_LOGGED_OUT_PAGE, sso_logout_url=sso_logout_url)
        resp = app.response_class(body, mimetype="text/html")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/v1/auth/me")
    @jwt_required()
    def sso_me():
        """Return current user claims from JWT."""
        claims = get_jwt()
        return jsonify({
            "user_guid": claims.get("user_guid", claims.get("sub", "")),
            "email": claims.get("email", claims.get("username", "")),
            "role": claims.get("role", "reader"),
            "user_type": claims.get("user_type", ""),
            "is_su_admin": claims.get("is_su_admin", False),
            "effective_phases": claims.get("effective_phases", []),
            "organization_ids": claims.get("organization_ids", []),
            "session_phases": claims.get("session_phases", []),
            "care_unit_guids": claims.get("care_unit_guids", []),
            "sso": claims.get("sso", False),
        })

    # ── Local auth (fallback for AUTH_DISABLED mode) ──────────────

    # #1011: plan.pdhc gates its reads. The contract editor's pickers used to
    # fetch /plandefinitions and /concepts from the BROWSER with no
    # credential; they now come through here, carrying contract's own
    # read_only plan key (#931). Two fixed collections only, so this is not a
    # general proxy; a logged-in contract user is required.
    _PLAN_PICKER_LISTS = {"plandefinitions": 200, "concepts": 500}

    @app.get("/api/v1/plan/<kind>")
    @require_role("admin", "reader")
    def plan_picker_list(kind: str):
        cap = _PLAN_PICKER_LISTS.get(kind)
        if cap is None:
            return jsonify({"error": "not_found"}), 404
        try:
            per_page = min(max(int(request.args.get("per_page", cap)), 1), cap)
        except ValueError:
            return jsonify({"error": "per_page must be an integer"}), 400
        from .scope_validation import plan_read_headers
        from .session_headers import outbound_session_headers
        base = (os.environ.get("PLAN_BASE_URL")
                or app.config.get("PLAN_BASE_URL", "")).rstrip("/")
        if not base:
            return jsonify({"error": "plan_not_configured"}), 503
        try:
            r = http_requests.get(
                f"{base}/api/v1/{kind}", params={"per_page": per_page},
                headers={"Accept": "application/json",
                         **outbound_session_headers(), **plan_read_headers()},
                timeout=15)
        except http_requests.RequestException as e:
            logger.warning("plan %s list unreachable: %s", kind, e)
            return jsonify({"error": "plan_unreachable"}), 502
        if r.status_code != 200:
            logger.warning("plan %s list answered %d", kind, r.status_code)
            return jsonify({"error": "plan_refused", "status": r.status_code}), 502
        listed = r.json()
        if kind == "concepts":
            listed = clinical_note.ensure_listed(listed)
        return jsonify(listed)

    @app.post("/auth/login")
    def login():
        if not app.config.get("AUTH_DISABLED"):
            return jsonify({"error": "Local auth disabled — use SSO", "sso_login_url": "/api/v1/auth/login"}), 400
        data = request.get_json(force=True, silent=True) or {}
        username = data.get("username", "")
        password = data.get("password", "")
        with db_session() as s:
            user = s.scalar(select(User).where(User.username == username))
            if not user or not user.is_active or not verify_password(password, user.password_hash):
                return jsonify({"error": "invalid_credentials"}), 401

            token = create_access_token(
                identity=user.guid,
                additional_claims={"role": user.role, "username": user.username},
                expires_delta=timedelta(hours=8),
            )
            return jsonify({"access_token": token, "role": user.role})

    # ── FHIR endpoints ────────────────────────────────────────────

    @app.get("/fhir/metadata")
    @limiter.limit(app.config["READ_RATE_LIMIT"])
    def capability_statement():
        return jsonify(build_capability_statement()), 200, {"Content-Type": "application/fhir+json"}

    def _contract_has_party(contract_resource, party_ref):
        """True if this Contract names `party_ref` in any party[].reference[].

        FHIR Contract.party.reference is 0..*, so each party entry holds a
        LIST of references, not one. Matching is exact on the full
        "Organization/<guid>" string; a bare guid is also accepted since
        callers commonly have only that.
        """
        want = party_ref.strip()
        bare = want.split("/", 1)[1] if "/" in want else want
        for party in contract_resource.get("party", []) or []:
            for ref in party.get("reference", []) or []:
                ref_str = (ref or {}).get("reference", "")
                if ref_str == want or ref_str.endswith(f"/{bare}"):
                    return True
        return False

    @app.get("/fhir/Contract")
    @limiter.limit(app.config["READ_RATE_LIMIT"])
    def list_contracts():
        # FHIR search paging: _count (1..200, default 50) + _offset. Without a
        # cap the whole table is serialised on every call as contracts grow.
        try:
            count = min(max(int(request.args.get("_count", 50)), 1), 200)
            offset = max(int(request.args.get("_offset", 0)), 0)
        except (TypeError, ValueError):
            count, offset = 50, 0

        # #599 item 1: server-side party[] and status filters. Every consumer
        # previously pulled the whole searchset and filtered client-side.
        party = (request.args.get("party") or "").strip()
        status_filter = (request.args.get("status") or "").strip()

        with db_session() as s:
            if not party and not status_filter:
                # Unfiltered: keep the cheap SQL path — count + page in the DB.
                total = s.scalar(select(func.count()).select_from(ContractRecord))
                rows = s.scalars(
                    select(ContractRecord)
                    .order_by(ContractRecord.updated_at.desc())
                    .offset(offset)
                    .limit(count)
                ).all()
                resources = [r.fhir_contract for r in rows]
            else:
                # party[] is nested inside the fhir_contract JSON blob and is
                # not indexed, so filtering happens in Python. It must happen
                # BEFORE paging, or `total` and the page window would both be
                # computed over the unfiltered set. Contracts are
                # low-cardinality (roughly one per org relationship), and the
                # unfiltered path above already counted the full table.
                all_rows = s.scalars(
                    select(ContractRecord)
                    .order_by(ContractRecord.updated_at.desc())
                ).all()
                matched = [
                    r.fhir_contract for r in all_rows
                    if (not party or _contract_has_party(r.fhir_contract, party))
                    and (not status_filter
                         or r.fhir_contract.get("status") == status_filter)
                ]
                total = len(matched)
                resources = matched[offset:offset + count]

            return jsonify(
                {
                    "resourceType": "Bundle",
                    "type": "searchset",
                    "total": total,
                    "entry": [{"resource": res} for res in resources],
                }
            )

    @app.get("/fhir/Contract/<guid>")
    @limiter.limit(app.config["READ_RATE_LIMIT"])
    def get_contract(guid: str):
        with db_session() as s:
            row = s.get(ContractRecord, guid)
            if not row:
                return jsonify({"error": "not_found"}), 404
            return jsonify(row.fhir_contract)

    def _scope_payload(guid, contract):
        """Body of both scope endpoints."""
        status = contract.get("status", "unknown")
        # parties are already public via GET /fhir/Contract/<guid> (party[]);
        # surface them here too so a cross-service caller reaching the public
        # endpoint (e.g. gateway.pdhc, whose reverse proxy routes /internal
        # to the web UI) gets the same shape as /internal (fetch_parties).
        parties = _extract_contract_parties(contract)
        payload = {"contract_guid": guid, "status": status, "parties": parties}

        # Not in force (status, or period.end passed) -> empty scope, all
        # submissions rejected.
        if scope_is_closed(contract):
            payload.update(
                scope_defined=True,
                request_scope=[],
                return_scope={"obligatory_return": [], "optional_return": []},
            )
            return payload

        scope = get_contract_scope(contract)
        payload.update(
            scope_defined=scope is not None,
            request_scope=(scope or {}).get("request_scope"),
            return_scope=(scope or {}).get("return_scope"),
        )
        return payload

    @app.get("/fhir/Contract/<guid>/scope")
    @limiter.limit(app.config["READ_RATE_LIMIT"])
    def get_contract_scope_endpoint(guid: str):
        """Lightweight scope endpoint — returns concept scope + contract status.
        Public + rate-limited, or via X-Service-Key (bypasses rate limit on /internal path).
        """
        with db_session() as s:
            row = s.get(ContractRecord, guid)
            if not row:
                return jsonify({"error": "not_found"}), 404

            return jsonify(_scope_payload(guid, row.fhir_contract))

    @app.get("/internal/contract/<guid>/scope")
    @require_service_key
    def get_contract_scope_internal(guid: str):
        """Internal scope endpoint — same logic, X-Service-Key auth, no rate limit."""
        with db_session() as s:
            row = s.get(ContractRecord, guid)
            if not row:
                return jsonify({"error": "not_found"}), 404

            return jsonify(_scope_payload(guid, row.fhir_contract))

    def _verify_signers(resource):
        """Ticket #230 — resolve every signer reference against the
        relevant catalogue. Returns a Flask response tuple on
        rejection or ``None`` to proceed."""
        with db_session() as s:
            failures = verify_signer_references(resource, session=s)
        if failures:
            return jsonify({
                "error": "signer_unresolved",
                "message": (
                    "One or more signer references could not be "
                    "resolved"
                ),
                "failures": failures,
            }), 400
        return None

    def _explicit_scope_guard(resource, previous=None):
        """GDPR step 5B — refuse to put an unscoped contract in force.

        A contract with no request_scope/return_scope concept terms permits
        every concept. When REQUIRE_EXPLICIT_CONTRACT_SCOPE is on, a write
        whose resulting status is active (executed/renewed) must name at
        least one concept, or it is refused with 400.

        `previous` is the stored resource on PUT (None on POST). A contract
        that is ALREADY active and ALREADY unscoped stays editable: that
        write widens nothing (grandfathered legacy data; the UI flags it).
        Removing the last concept from an active contract, or activating an
        unscoped one, is refused.

        Override: `X-Allow-Unscoped-Contract: 1` from a JWT caller whose
        token carries is_su_admin=true. Never from the service key. Every
        override is written to the audit log. Returns a response tuple to
        refuse, or None to proceed.
        """
        if not app.config.get("REQUIRE_EXPLICIT_CONTRACT_SCOPE", True):
            return None
        status = resource.get("status")
        if status not in ACTIVE_SCOPE_STATUSES:
            return None
        if has_explicit_concept_scope(resource):
            return None
        if (previous is not None
                and previous.get("status") in ACTIVE_SCOPE_STATUSES
                and not has_explicit_concept_scope(previous)):
            logger.warning(
                "AUDIT contract_unscoped_grandfathered contract=%s status=%s "
                "(already active and unscoped before this write)",
                resource.get("id", "?"), status)
            return None

        wants_override = (request.headers.get("X-Allow-Unscoped-Contract")
                          or "").strip() == "1"
        claims = {}
        if not getattr(g, "service_caller", False):
            try:
                claims = get_jwt() or {}
            except Exception:
                claims = {}
        is_su_admin = claims.get("is_su_admin") is True
        actor = claims.get("user_guid") or claims.get("sub") or (
            "service-key" if getattr(g, "service_caller", False) else "?")

        if wants_override and is_su_admin:
            logger.warning(
                "AUDIT contract_unscoped_override contract=%s status=%s "
                "actor=%s email=%s method=%s — all concepts permitted",
                resource.get("id", "?"), status, actor,
                claims.get("email", ""), request.method)
            return None

        logger.warning(
            "AUDIT contract_unscoped_refused contract=%s status=%s actor=%s "
            "override_requested=%s",
            resource.get("id", "?"), status, actor, wants_override)
        body = {
            "error": "explicit_scope_required",
            "message": (
                "Unscoped contract: with no request_scope or return_scope "
                "concept terms, all concepts are permitted. Add explicit "
                f"concept scope before setting status '{status}'."),
            "status": status,
        }
        if wants_override:
            body["override"] = ("refused: X-Allow-Unscoped-Contract is "
                                "honoured only for an SU admin")
        return jsonify(body), 400

    @app.post("/fhir/Contract")
    @require_role("admin", allow_service_key=True)
    def create_contract():
        resource = request.get_json(force=True, silent=True) or {}
        try:
            resource = ensure_contract_shape(resource)
        except ValueError as e:
            return jsonify({"error": "validation", "message": str(e)}), 400

        resp = _explicit_scope_guard(resource)
        if resp is not None:
            return resp

        resp = _validate_scope_concepts(resource)
        if resp is not None:
            return resp

        resp = _verify_signers(resource)
        if resp is not None:
            return resp

        guid = resource["id"]
        with db_session() as s:
            if s.get(ContractRecord, guid):
                return jsonify({"error": "conflict", "message": "Contract id already exists"}), 409
            s.add(ContractRecord(guid=guid, fhir_contract=resource))
            s.commit()
        # #599 item 3 / onboard.pdhc OB-13 decision 1(c): an admin caller that
        # mints the PAT itself opts out of auto-provisioning, so the contract
        # is not left with a second, dangling token whose raw value nobody
        # ever saw. Already admin-only via @require_role("admin").
        if not _skip_auto_provision():
            _auto_provision_pat(resource)
        _emit_consents_for_lifecycle(resource)
        return jsonify(resource), 201

    @app.put("/fhir/Contract/<guid>")
    @require_role("admin")
    def update_contract(guid: str):
        resource = request.get_json(force=True, silent=True) or {}
        try:
            resource = ensure_contract_shape(resource)
        except ValueError as e:
            return jsonify({"error": "validation", "message": str(e)}), 400

        resource["id"] = guid
        with db_session() as s:
            stored = s.get(ContractRecord, guid)
            stored_resource = dict(stored.fhir_contract or {}) if stored else None
        if stored_resource is not None:
            resp = _explicit_scope_guard(resource, previous=stored_resource)
            if resp is not None:
                return resp

        resp = _validate_scope_concepts(resource)
        if resp is not None:
            return resp

        resp = _verify_signers(resource)
        if resp is not None:
            return resp

        with db_session() as s:
            row = s.get(ContractRecord, guid)
            if not row:
                return jsonify({"error": "not_found"}), 404
            previous = dict(row.fhir_contract or {})
            row.fhir_contract = resource
            s.commit()
        try:
            removed = revoke_removed_parties(previous, resource)
            if removed:
                logger.info(
                    "contract consent revoke (party removed) contract=%s -> %s",
                    guid, removed,
                )
        except Exception:
            logger.warning(
                "consent revoke after party removal failed for contract %s",
                guid, exc_info=True,
            )
        _auto_provision_pat(resource)
        _emit_consents_for_lifecycle(resource)
        return jsonify(resource)

    @app.delete("/fhir/Contract/<guid>")
    @require_role("admin")
    def delete_contract(guid: str):
        with db_session() as s:
            row = s.get(ContractRecord, guid)
            if not row:
                return jsonify({"error": "not_found"}), 404
            existing_resource = dict(row.fhir_contract or {})
            existing_resource["id"] = guid
            s.delete(row)
            s.commit()
        # Best-effort revoke of any auto-emitted consents linked back
        # to this contract.
        try:
            revoke_patient_consents(
                existing_resource, reason=f"contract_deleted:{guid}",
            )
        except Exception:
            logger.warning(
                "consent revoke after delete failed for contract %s",
                guid, exc_info=True,
            )
        return "", 204

    # ── Admin: Users (only available in AUTH_DISABLED mode) ───────

    @app.get("/admin/users")
    @require_role("admin")
    def list_users():
        with db_session() as s:
            users = s.scalars(select(User).order_by(User.created_at.desc())).all()
            return jsonify(
                [
                    {
                        "guid": u.guid,
                        "username": u.username,
                        "role": u.role,
                        "is_active": u.is_active,
                        "created_at": u.created_at.isoformat(),
                    }
                    for u in users
                ]
            )

    @app.post("/admin/users")
    @require_role("admin")
    def create_user():
        data = request.get_json(force=True, silent=True) or {}
        username = (data.get("username") or "").strip()
        password = data.get("password") or ""
        role = data.get("role") or "reader"
        if role not in ("admin", "reader"):
            return jsonify({"error": "validation", "message": "role must be admin|reader"}), 400
        if not username or not password:
            return jsonify({"error": "validation", "message": "username and password required"}), 400
        with db_session() as s:
            if s.scalar(select(User).where(User.username == username)):
                return jsonify({"error": "conflict", "message": "username already exists"}), 409
            u = User(username=username, password_hash=hash_password(password), role=role, is_active=True)
            s.add(u)
            s.commit()
            return jsonify({"guid": u.guid, "username": u.username, "role": u.role, "is_active": u.is_active}), 201

    @app.put("/admin/users/<guid>")
    @require_role("admin")
    def update_user(guid: str):
        data = request.get_json(force=True, silent=True) or {}
        with db_session() as s:
            user = s.get(User, guid)
            if not user:
                return jsonify({"error": "not_found"}), 404
            if "role" in data:
                if data["role"] not in ("admin", "reader"):
                    return jsonify({"error": "validation", "message": "role must be admin|reader"}), 400
                user.role = data["role"]
            if "is_active" in data:
                user.is_active = bool(data["is_active"])
            s.commit()
            return jsonify({"guid": user.guid, "username": user.username, "role": user.role, "is_active": user.is_active})

    @app.post("/admin/users/<guid>/reset-password")
    @require_role("admin")
    def reset_user_password(guid: str):
        data = request.get_json(force=True, silent=True) or {}
        new_password = data.get("password", "")
        if not new_password:
            return jsonify({"error": "validation", "message": "password required"}), 400
        with db_session() as s:
            user = s.get(User, guid)
            if not user:
                return jsonify({"error": "not_found"}), 404
            user.password_hash = hash_password(new_password)
            s.commit()
            return jsonify({"ok": True, "guid": user.guid, "username": user.username})

    # ── Reconciler CLI (#243) ─────────────────────────────────────
    @app.cli.command("reconcile-consents")
    def _reconcile_consents_cli():  # noqa: D401
        """Walk every contract in a lifecycle status, re-emit / re-revoke
        the consents IPS should be holding. Recovers from the silent-drop
        failure mode documented in consent_emitter.py."""
        import click as _click
        with db_session() as s:
            summary = reconcile_consents(s)
        _click.echo(
            "reconcile-consents "
            f"checked={summary['checked']} "
            f"grants_re_emitted={summary['grants_re_emitted']} "
            f"revokes_re_called={summary['revokes_re_called']} "
            f"grant_attempts={summary['grant_attempts']} "
            f"revoke_attempts={summary['revoke_attempts']} "
            f"errors={summary['errors']}"
        )

    return app


app = create_app()


_LOGGED_OUT_PAGE = """<!doctype html>
<html lang="sv"><head><meta charset="utf-8"><title>Utloggad — contract.pdhc</title>
<style>body{font-family:system-ui,sans-serif;display:flex;justify-content:center;align-items:center;
min-height:100vh;margin:0;background:#f5f5f5}.box{text-align:center;background:#fff;padding:2rem 3rem;
border-radius:8px;box-shadow:0 1px 4px rgba(0,0,0,.1)}a{color:#2563eb;text-decoration:none;font-weight:600}</style>
</head><body><div class="box"><h2>Du är utloggad</h2><p><a href="/">Logga in igen</a></p></div>
{% if sso_logout_url %}<iframe name="sso_frame" style="display:none"></iframe>
<form id="ssoLogout" method="post" action="{{ sso_logout_url }}" target="sso_frame"></form>
<script>document.getElementById('ssoLogout').submit();</script>{% endif %}
</body></html>
"""
