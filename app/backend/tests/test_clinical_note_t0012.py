"""T-0012 — Clinical Note can be selected in the editor and stored in, and
read back from, a contract's return_scope."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from app import clinical_note
from tests.test_plan_picker_1011 import _resp, keyed  # noqa: F401
from tests.test_scope import (  # noqa: F401
    _create_contract, _make_scoped_contract, _set_env, admin_token, auth, client)

GUID = "00000000-0000-4000-8000-00000000c101"
OPTION = {"guid": GUID, "concept_name": "Clinical Note"}


def _listed(client, token, body, kind="concepts"):  # noqa: F811
    from app import main
    with patch.object(main.http_requests, "get", return_value=_resp(200, body)):
        return client.get(f"/api/v1/plan/{kind}", headers=auth(token)).json


@pytest.mark.parametrize("body,expected", [
    ({"items": [{"guid": "a"}], "total": 900},
     {"items": [{"guid": "a"}, OPTION], "total": 900}),
    ({"items": []}, {"items": [OPTION]}),
    ([{"guid": "a"}], [{"guid": "a"}, OPTION]),
])
def test_the_editor_is_always_offered_clinical_note(
        client, admin_token, keyed, body, expected):  # noqa: F811
    assert _listed(client, admin_token, body) == expected


def test_plans_own_entry_is_used_when_listed(client, admin_token, keyed):  # noqa: F811
    body = {"items": [{"guid": GUID.upper(), "concept_name": "Klinisk anteckning"}]}
    assert _listed(client, admin_token, body) == body


def test_other_lists_are_untouched(client, admin_token, keyed):  # noqa: F811
    body = {"items": [{"guid": "p"}]}
    assert _listed(client, admin_token, body, "plandefinitions") == body


def test_an_unknown_shape_is_passed_through():
    assert clinical_note.ensure_listed({"items": None}) == {"items": None}


@pytest.mark.parametrize("kind", ["optional_return", "obligatory_return"])
def test_it_is_published_in_the_contracts_return_scope(client, admin_token, kind):  # noqa: F811
    contract = _make_scoped_contract()
    url = f"https://plan.pdhc.se/api/v1/concepts/{GUID}"
    contract["term"] = [{
        "type": {"text": "return_scope"},
        "asset": [{"type": [{"text": kind}], "typeReference": [
            {"reference": url, "display": "Clinical Note"}]}]}]
    created = _create_contract(client, admin_token, contract)
    guid = created if isinstance(created, str) else created["id"]
    scope = client.get(f"/fhir/Contract/{guid}/scope").json
    assert scope["scope_defined"] is True
    assert scope["return_scope"][kind] == [{"concept_guid": GUID, "concept_url": url}]
