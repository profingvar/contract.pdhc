"""GDPR step 5B: explicit concept scope on contracts that come into force.

A contract with no request_scope/return_scope concept terms permits every
concept. With REQUIRE_EXPLICIT_CONTRACT_SCOPE on (the default), a write that
makes a contract active (executed/renewed) must name at least one concept,
unless an SU admin sends X-Allow-Unscoped-Contract: 1, which is audited.

Settings go on ``app.config`` directly because Config freezes the environment
at first import.
"""
from __future__ import annotations

import logging
import uuid

import pytest

KEY = "gdpr-step5-service-key"
PLAN = "https://plan.test"
PAYER = str(uuid.uuid4())
PROVIDER = str(uuid.uuid4())
PLANDEF = str(uuid.uuid4())
CONCEPT_A = str(uuid.uuid4())
CONCEPT_B = str(uuid.uuid4())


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
        REQUIRE_EXPLICIT_CONTRACT_SCOPE=True,
        AUTH_DISABLED=True, INTERNAL_SERVICE_KEY=KEY,
        REQUEST_BASE_URL="", IPS_BASE_URL="",
    )
    return app


@pytest.fixture()
def client(app):
    return app.test_client()


def _token(app, role="admin", **claims):
    from flask_jwt_extended import create_access_token
    with app.app_context():
        return {"Authorization": "Bearer " + create_access_token(
            identity="u-" + role, additional_claims={"role": role, **claims})}


@pytest.fixture()
def su_admin(app):
    return _token(app, user_guid="su-guid-1", email="su@example.test",
                  is_su_admin=True)


@pytest.fixture()
def plain_admin(app):
    # role=admin but no is_su_admin claim, e.g. a local AUTH_DISABLED login.
    return _token(app)


def _ref(guid):
    return {"reference": f"{PLAN}/api/v1/concepts/{guid}"}


def _scope_terms():
    return [
        {"type": {"text": "request_scope"},
         "asset": [{"type": [{"text": "outbound_concept"}],
                    "typeReference": [_ref(CONCEPT_A), _ref(CONCEPT_B)]}]},
        {"type": {"text": "return_scope"},
         "asset": [{"type": [{"text": "obligatory_return"}],
                    "typeReference": [_ref(CONCEPT_A)]},
                   {"type": [{"text": "optional_return"}],
                    "typeReference": [_ref(CONCEPT_B)]}]},
    ]


def _contract(status="executed", terms=None):
    c = {"resourceType": "Contract", "status": status}
    if terms is not None:
        c["term"] = terms
    return c


# ── (a) unscoped active contract rejected ─────────────────────────

@pytest.mark.parametrize("status", ["executed", "renewed"])
def test_unscoped_active_contract_rejected(client, su_admin, status):
    r = client.post("/fhir/Contract", json=_contract(status), headers=su_admin)
    assert r.status_code == 400, r.json
    assert r.json["error"] == "explicit_scope_required"
    assert "all concepts are permitted" in r.json["message"]


def test_empty_scope_term_does_not_count(client, su_admin):
    empty = [{"type": {"text": "return_scope"},
              "asset": [{"type": [{"text": "optional_return"}],
                         "typeReference": []}]}]
    r = client.post("/fhir/Contract", json=_contract(terms=empty),
                    headers=su_admin)
    # Either the shape validator or the guard refuses it; never 201.
    assert r.status_code == 400, r.json


def test_service_key_unscoped_rejected(client):
    r = client.post("/fhir/Contract", json=_contract(),
                    headers={"X-Service-Key": KEY})
    assert r.status_code == 400
    assert r.json["error"] == "explicit_scope_required"


def test_put_activating_unscoped_contract_rejected(client, su_admin):
    r = client.post("/fhir/Contract", json=_contract("negotiable"),
                    headers=su_admin)
    assert r.status_code == 201, r.json
    guid = r.json["id"]
    r = client.put(f"/fhir/Contract/{guid}", json=_contract("executed"),
                   headers=su_admin)
    assert r.status_code == 400
    assert r.json["error"] == "explicit_scope_required"
    assert client.get(f"/fhir/Contract/{guid}").json["status"] == "negotiable"


def test_put_removing_last_concept_from_active_contract_rejected(
        client, su_admin):
    r = client.post("/fhir/Contract", json=_contract(terms=_scope_terms()),
                    headers=su_admin)
    guid = r.json["id"]
    r = client.put(f"/fhir/Contract/{guid}", json=_contract(terms=[]),
                   headers=su_admin)
    assert r.status_code == 400
    assert r.json["error"] == "explicit_scope_required"


def test_already_active_unscoped_contract_stays_editable(app, client, su_admin):
    """Grandfathered legacy data: editing it widens nothing."""
    app.config["REQUIRE_EXPLICIT_CONTRACT_SCOPE"] = False
    guid = client.post("/fhir/Contract", json=_contract(),
                       headers=su_admin).json["id"]
    app.config["REQUIRE_EXPLICIT_CONTRACT_SCOPE"] = True
    body = _contract()
    body["note"] = "edited"
    r = client.put(f"/fhir/Contract/{guid}", json=body, headers=su_admin)
    assert r.status_code == 200, r.json


def test_guard_off_allows_unscoped(app, client, su_admin):
    app.config["REQUIRE_EXPLICIT_CONTRACT_SCOPE"] = False
    r = client.post("/fhir/Contract", json=_contract(), headers=su_admin)
    assert r.status_code == 201


@pytest.mark.parametrize("raw,expected", [
    (None, True), ("", True), ("  ", True), ("true", True), ("1", True),
    ("yes", True), ("garbage", True),
    ("false", False), ("FALSE", False), ("0", False), ("no", False),
    ("off", False),
])
def test_env_flag_is_fail_closed(monkeypatch, raw, expected):
    from app.config import env_flag_default_true
    if raw is None:
        monkeypatch.delenv("REQUIRE_EXPLICIT_CONTRACT_SCOPE", raising=False)
    else:
        monkeypatch.setenv("REQUIRE_EXPLICIT_CONTRACT_SCOPE", raw)
    assert env_flag_default_true("REQUIRE_EXPLICIT_CONTRACT_SCOPE") is expected


# ── (b) scoped contract accepted ──────────────────────────────────

def test_scoped_active_contract_accepted(client, su_admin):
    r = client.post("/fhir/Contract", json=_contract(terms=_scope_terms()),
                    headers=su_admin)
    assert r.status_code == 201, r.json
    scope = client.get(f"/fhir/Contract/{r.json['id']}/scope").json
    assert scope["scope_defined"] is True


def test_return_scope_alone_is_explicit(client, su_admin):
    """The web editor writes only return_scope; that is explicit scope."""
    r = client.post("/fhir/Contract",
                    json=_contract(terms=[_scope_terms()[1]]),
                    headers=su_admin)
    assert r.status_code == 201, r.json


# ── (c) draft allowed without scope ───────────────────────────────

@pytest.mark.parametrize("status", ["negotiable", "offered", "executable",
                                    "terminated"])
def test_non_active_contract_allowed_without_scope(client, su_admin, status):
    r = client.post("/fhir/Contract", json=_contract(status), headers=su_admin)
    assert r.status_code == 201, r.json


# ── (d) SU admin override, audited ────────────────────────────────

OVERRIDE = {"X-Allow-Unscoped-Contract": "1"}


def test_su_admin_override_accepted_and_logged(client, su_admin, caplog):
    with caplog.at_level(logging.WARNING, logger="app.main"):
        r = client.post("/fhir/Contract", json=_contract(),
                        headers={**su_admin, **OVERRIDE})
    assert r.status_code == 201, r.json
    audit = [rec.getMessage() for rec in caplog.records
             if "AUDIT contract_unscoped_override" in rec.getMessage()]
    assert len(audit) == 1
    assert r.json["id"] in audit[0]
    assert "actor=su-guid-1" in audit[0]
    assert "su@example.test" in audit[0]


def test_override_refused_for_non_su_admin(client, plain_admin, caplog):
    with caplog.at_level(logging.WARNING, logger="app.main"):
        r = client.post("/fhir/Contract", json=_contract(),
                        headers={**plain_admin, **OVERRIDE})
    assert r.status_code == 400
    assert r.json["error"] == "explicit_scope_required"
    assert "SU admin" in r.json["override"]
    assert any("AUDIT contract_unscoped_refused" in rec.getMessage()
               and "override_requested=True" in rec.getMessage()
               for rec in caplog.records)


def test_override_refused_for_su_admin_string_claim(app, client):
    """is_su_admin must be the boolean true, as in _role_from_blob."""
    hdr = _token(app, is_su_admin="true")
    r = client.post("/fhir/Contract", json=_contract(),
                    headers={**hdr, **OVERRIDE})
    assert r.status_code == 400


def test_override_refused_for_service_key(client):
    r = client.post("/fhir/Contract", json=_contract(),
                    headers={"X-Service-Key": KEY, **OVERRIDE})
    assert r.status_code == 400
    assert r.json["error"] == "explicit_scope_required"


@pytest.mark.parametrize("value", ["true", "yes", "0", ""])
def test_override_header_must_be_exactly_1(client, su_admin, value):
    r = client.post("/fhir/Contract", json=_contract(),
                    headers={**su_admin, "X-Allow-Unscoped-Contract": value})
    assert r.status_code == 400


def test_su_admin_override_on_put_activation(client, su_admin, caplog):
    guid = client.post("/fhir/Contract", json=_contract("negotiable"),
                       headers=su_admin).json["id"]
    with caplog.at_level(logging.WARNING, logger="app.main"):
        r = client.put(f"/fhir/Contract/{guid}", json=_contract("executed"),
                       headers={**su_admin, **OVERRIDE})
    assert r.status_code == 200, r.json
    assert any("AUDIT contract_unscoped_override" in rec.getMessage()
               and "method=PUT" in rec.getMessage()
               for rec in caplog.records)


# ── (e) onboard.pdhc payload compatibility ────────────────────────
# Mirrors onboard.pdhc app/services/contract_writer.py build_contract() /
# _scope_terms() / write_contract(): status "executed", an onboarding_terms
# term first, then request_scope + return_scope only when the room has
# obligatory/optional concepts; POSTed with X-Service-Key and
# X-Skip-Auto-Provision: 1.

ONBOARD_HEADERS = {"Accept": "application/json", "X-Skip-Auto-Provision": "1",
                   "X-Service-Key": KEY}


def _onboard_contract(obligatory=(), optional=()):
    def sig(code, org, data):
        return {"type": {"code": code},
                "party": {"reference": f"Organization/{org}"},
                "signature": [{"type": [{"code": "1.2.840.10065.1.12.1.1"}],
                               "who": {"reference": f"Organization/{org}"},
                               "data": data}]}
    contract = {
        "resourceType": "Contract",
        "status": "executed",
        "topic": [{"reference": f"PlanDefinition/{PLANDEF}"}],
        "party": [
            {"reference": [{"reference": f"Organization/{PAYER}"}],
             "role": [{"coding": [{"code": "payer"}]}]},
            {"reference": [{"reference": f"Organization/{PROVIDER}"}],
             "role": [{"coding": [{"code": "provider"}]}]},
        ],
        "signer": [
            sig("payer", PAYER, "acting-admin:admin-guid"),
            sig("provider", PROVIDER,
                "signed-by:Jane Doe <jane@example.test> CTO"),
        ],
        "term": [{
            "type": {"text": "onboarding_terms"},
            "offer": {"text": "Data exchange by poll: the provider fetches "
                              "requests from PDHC."},
            "asset": [{"type": [{"text": "delivery_mode"}],
                       "valueString": "poll"}],
        }],
    }
    obl = [_ref(g) for g in obligatory]
    opt = [_ref(g) for g in optional]
    if obl or opt:
        contract["term"].append({
            "type": {"text": "request_scope"},
            "offer": {"text": "Concepts PDHC may ask this provider for."},
            "asset": [{"type": [{"text": "outbound_concept"}],
                       "typeReference": obl + opt}],
        })
        assets = []
        if obl:
            assets.append({"type": [{"text": "obligatory_return"}],
                           "typeReference": obl})
        if opt:
            assets.append({"type": [{"text": "optional_return"}],
                           "typeReference": opt})
        contract["term"].append({
            "type": {"text": "return_scope"},
            "offer": {"text": "Concepts the provider returns."},
            "asset": assets,
        })
    return contract


@pytest.mark.parametrize("obligatory,optional", [
    ((CONCEPT_A,), (CONCEPT_B,)),
    ((CONCEPT_A,), ()),
    ((), (CONCEPT_B,)),
])
def test_onboard_scoped_payload_accepted(client, obligatory, optional):
    r = client.post("/fhir/Contract",
                    json=_onboard_contract(obligatory, optional),
                    headers=ONBOARD_HEADERS)
    assert r.status_code == 201, r.json
    assert r.json.get("id")  # write_contract() reads the id from the body


def test_onboard_payload_without_concepts_rejected_readably(client):
    """A room with every concept excluded yields onboarding_terms only.
    onboard.pdhc surfaces r.text[:200] to the admin, so the reason must
    fit in that window."""
    r = client.post("/fhir/Contract", json=_onboard_contract(),
                    headers=ONBOARD_HEADERS)
    assert r.status_code == 400
    assert "explicit_scope_required" in r.get_data(as_text=True)[:200]


def test_onboarding_terms_never_count_as_scope():
    from app.fhir import has_explicit_concept_scope
    assert has_explicit_concept_scope(_onboard_contract()) is False
    assert has_explicit_concept_scope(
        _onboard_contract(obligatory=(CONCEPT_A,))) is True
