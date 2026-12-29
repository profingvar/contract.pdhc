"""QC wave 2: role mapping, consent lifecycle, /scope closure, ProxyFix.

Settings are applied to ``app.config`` / ``Config`` directly because Config
freezes environment values at first import.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

KEY = "qc-wave2-service-key"
CONCEPT = str(uuid.uuid4())


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for name, value in {
        "JWT_SECRET_KEY": "test",
        "DATABASE_URL": "sqlite+pysqlite:///:memory:",
        "BOOTSTRAP_ADMIN_USERNAME": "admin",
        "BOOTSTRAP_ADMIN_PASSWORD": "password",
        "AUTH_DISABLED": "true",
        "FLASK_ENV": "development",
        "STRICT_SCOPE_CONCEPTS": "false",
        "STRICT_SIGNER_VALIDATION": "false",
    }.items():
        monkeypatch.setenv(name, value)


@pytest.fixture()
def app():
    from app.main import create_app
    app = create_app()
    app.config.update(
        # GDPR step 5B: legacy consent tests use unscoped executed contracts.
        REQUIRE_EXPLICIT_CONTRACT_SCOPE=False,
        AUTH_DISABLED=True, INTERNAL_SERVICE_KEY=KEY, REQUEST_BASE_URL="",
        IPS_BASE_URL="http://eps.test", IPS_API_KEY="test-key",
    )
    return app


def _token(app, role):
    from flask_jwt_extended import create_access_token
    with app.app_context():
        return {"Authorization": "Bearer " + create_access_token(
            identity="u", additional_claims={"role": role})}


@pytest.fixture()
def admin(app):
    return _token(app, "admin")


# ── Roles (DEBT-16) ──────────────────────────────────────────────

@pytest.mark.parametrize("blob,role", [
    ({"is_su_admin": True}, "admin"),
    ({"is_su_admin": True, "user_type": "professional"}, "admin"),
    ({"user_type": "professional"}, "reader"),
    ({"user_type": "professional", "is_su_admin": False}, "reader"),
    ({"is_su_admin": "false"}, "reader"),
    ({}, "reader"),
])
def test_only_su_admin_is_admin(app, blob, role):
    from app.main import _role_from_blob
    assert _role_from_blob(blob) == role


def test_reader_cannot_write_but_service_key_can_create(app):
    client = app.test_client()
    body = {"resourceType": "Contract", "status": "negotiable"}
    reader = _token(app, "reader")
    assert client.post("/fhir/Contract", json=body, headers=reader).status_code == 403
    assert client.put("/fhir/Contract/x", json=body, headers=reader).status_code == 403
    assert client.delete("/fhir/Contract/x", headers=reader).status_code == 403
    assert client.post("/fhir/Contract", json=body,
                       headers={"X-Service-Key": KEY}).status_code == 201
    assert client.get("/fhir/Contract").status_code == 200  # public read


# ── Consent lifecycle (DEBT-14) ──────────────────────────────────

class FakeEps:
    """Stateful stand-in for the three eps consent routes."""

    def __init__(self):
        self.rows = []

    def get(self, url, params=None, headers=None, timeout=None):
        patient = url.split("/patients/")[1].split("/")[0]
        items = [r for r in self.rows if r["patient"] == patient]
        if (params or {}).get("active") != "false":
            items = [r for r in items if not r.get("revoked_at")]
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"items": [dict(r) for r in items]}
        return resp

    def post(self, url, json=None, headers=None, timeout=None):
        parts = url.split("/patients/")[1].split("/")
        if parts[-1] == "revoke":
            self.revoke(parts[2], json["reason"])
            return MagicMock(status_code=200)
        self.rows.append({**json, "patient": parts[0], "guid": str(len(self.rows))})
        return MagicMock(status_code=201)

    def revoke(self, guid, reason):
        row = next(r for r in self.rows if r["guid"] == guid)
        row.update(revoked_at="2026-01-01T00:00:00Z", revoked_reason=reason)

    def active(self):
        return {(r["patient"], r["grantee_caregiver_guid"])
                for r in self.rows if not r.get("revoked_at")}


@pytest.fixture()
def eps():
    fake = FakeEps()
    with patch("app.consent_emitter.http_requests") as m:
        m.get.side_effect = fake.get
        m.post.side_effect = fake.post
        m.RequestException = Exception
        yield fake


def _contract(status="executed", patients=("pat-a",), providers=("org-a",),
              end="2099-12-31T00:00:00Z"):
    return {
        "resourceType": "Contract",
        "id": "c-1",
        "status": status,
        "period": {"end": end},
        "signer": [{
            "type": {"coding": [{"code": "SELF"}]},
            "party": {"reference": f"Patient/{p}"},
            "signature": [{"data": "eA=="}],
        } for p in patients],
        "party": [{
            "role": [{"coding": [{"code": "provider"}]}],
            "reference": [{"reference": f"Organization/{o}"}],
        } for o in providers],
    }


@pytest.mark.parametrize("status", ["offered", "executable", "negotiable"])
def test_no_grant_before_agreement(app, eps, status):
    from app.consent_emitter import emit_patient_consents
    with app.app_context():
        emit_patient_consents(_contract(status))
    assert eps.rows == []


def test_no_grant_after_period_end(app, eps):
    from app.consent_emitter import emit_patient_consents
    with app.app_context():
        emit_patient_consents(_contract(end="2000-01-01T00:00:00Z"))
    assert eps.rows == []


@pytest.mark.parametrize("reason", [None, "I withdraw"])
def test_patient_revocation_is_never_regranted(app, admin, eps, reason):
    client = app.test_client()
    assert client.post("/fhir/Contract", json=_contract(), headers=admin).status_code == 201
    eps.revoke("0", reason)

    assert client.put("/fhir/Contract/c-1", json=_contract("renewed"),
                      headers=admin).status_code == 200
    result = app.test_cli_runner().invoke(args=["reconcile-consents"])
    assert result.exit_code == 0, result.output
    assert "grants_re_emitted=0" in result.output
    assert len(eps.rows) == 1 and eps.active() == set()


def test_own_revocation_does_not_block_reactivation(app, admin, eps):
    client = app.test_client()
    client.post("/fhir/Contract", json=_contract(), headers=admin)
    client.put("/fhir/Contract/c-1", json=_contract("terminated"), headers=admin)
    assert eps.active() == set()
    client.put("/fhir/Contract/c-1", json=_contract(), headers=admin)
    assert eps.active() == {("pat-a", "org-a")}


@pytest.mark.parametrize("status", ["rejected", "entered-in-error", "cancelled",
                                    "terminated", "revoked"])
def test_end_statuses_revoke(app, admin, eps, status):
    client = app.test_client()
    client.post("/fhir/Contract", json=_contract(), headers=admin)
    client.put("/fhir/Contract/c-1", json=_contract(status), headers=admin)
    assert eps.active() == set()


@pytest.mark.parametrize("status", ["executed", "negotiable", "terminated"])
def test_removed_patient_and_provider_are_revoked(app, admin, eps, status):
    client = app.test_client()
    both = _contract(patients=("pat-a", "pat-b"), providers=("org-a", "org-b"))
    client.post("/fhir/Contract", json=both, headers=admin)
    assert len(eps.active()) == 4
    client.put("/fhir/Contract/c-1", json=_contract(status), headers=admin)
    expected = set() if status == "terminated" else {("pat-a", "org-a")}
    assert eps.active() == expected


def test_reconcile_retries_provider_removal(app, admin, eps):
    client = app.test_client()
    client.post("/fhir/Contract", json=_contract(providers=("org-a", "org-b")),
                headers=admin)
    with patch("app.main.revoke_removed_parties", side_effect=RuntimeError):
        client.put("/fhir/Contract/c-1", json=_contract(), headers=admin)
    assert len(eps.active()) == 2
    app.test_cli_runner().invoke(args=["reconcile-consents"])
    assert eps.active() == {("pat-a", "org-a")}


def test_reconcile_keeps_consent_when_reference_is_upper_case(app, admin, eps):
    client = app.test_client()
    client.post("/fhir/Contract", json=_contract(providers=("ORG-A",)), headers=admin)
    eps.rows[0]["grantee_caregiver_guid"] = "org-a"  # eps lower-cases GUIDs
    app.test_cli_runner().invoke(args=["reconcile-consents"])
    assert len(eps.rows) == 1 and eps.active() == {("pat-a", "org-a")}


# ── /scope (DEBT-17) ─────────────────────────────────────────────

def _scoped(app, admin, status="executed", end=None):
    body = {
        "resourceType": "Contract",
        "status": status,
        "term": [{"type": {"text": "request_scope"}, "asset": [{
            "type": [{"text": "outbound_concept"}],
            "typeReference": [{"reference": f"https://plan.test/api/v1/concepts/{CONCEPT}"}],
        }]}],
    }
    if end:
        body["period"] = {"end": end}
    client = app.test_client()
    with patch.dict("os.environ", {"STRICT_SCOPE_CONCEPTS": "false"}):
        guid = client.post("/fhir/Contract", json=body, headers=admin).json["id"]
    public = client.get(f"/fhir/Contract/{guid}/scope").json
    internal = client.get(f"/internal/contract/{guid}/scope",
                          headers={"X-Service-Key": KEY}).json
    assert public == internal
    return public


def _day(offset):
    day = datetime.now(timezone.utc) + timedelta(days=offset)
    return day.strftime("%Y-%m-%dT00:00:00Z")


@pytest.mark.parametrize("status", ["negotiable", "disputed", "rejected",
                                    "entered-in-error", "revoked",
                                    "terminated", "cancelled"])
def test_scope_empty_for_inactive_status(app, admin, status):
    data = _scoped(app, admin, status)
    assert data["scope_defined"] is True and data["request_scope"] == []


def test_scope_empty_after_period_end(app, admin):
    assert _scoped(app, admin, end=_day(-2))["request_scope"] == []


@pytest.mark.parametrize("end", [None, _day(0), _day(30)])
def test_scope_open_through_last_day(app, admin, end):
    assert len(_scoped(app, admin, end=end)["request_scope"]) == 1


def test_scope_closed_fails_closed_and_honours_time_of_day(app):
    from app.fhir import scope_is_closed
    now = datetime(2030, 5, 1, 12, tzinfo=timezone.utc)
    closed = lambda end: scope_is_closed(
        {"status": "executed", "period": {"end": end}}, now)
    assert closed("2030-05-01T11:00:00Z")
    assert not closed("2030-05-01T13:00:00+00:00")
    assert not closed("2030-05-01")
    assert closed("2030-04-30")
    assert closed("not a date")


# ── ProxyFix (DEBT-17) ───────────────────────────────────────────

def test_rate_limit_is_per_forwarded_client(monkeypatch):
    from app.config import Config
    from app.main import create_app
    monkeypatch.setattr(Config, "READ_RATE_LIMIT", "2 per hour")
    client = create_app().test_client()

    def hit(forwarded):
        return client.get("/fhir/metadata",
                          headers={"X-Forwarded-For": forwarded}).status_code

    assert [hit("192.0.2.1") for _ in range(3)] == [200, 200, 429]
    assert hit("192.0.2.2") == 200
    # Only the entry our own proxy appended is trusted.
    assert hit("203.0.113.9, 192.0.2.1") == 429
