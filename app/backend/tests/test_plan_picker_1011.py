"""#1011 — the contract editor's plan pickers go through contract's backend,
carrying contract's read_only plan key, because plan now gates the reads the
browser used to make with no credential."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from tests.test_health_and_contracts import _set_env, client, admin_token, auth  # noqa: F401


def _resp(code=200, body=None):
    r = MagicMock(status_code=code)
    r.json.return_value = body if body is not None else {"items": [{"guid": "g1"}]}
    return r


@pytest.fixture()
def keyed(monkeypatch):
    monkeypatch.setenv("PLAN_BASE_URL", "http://plan-test")
    monkeypatch.setenv("PLAN_SERVICE_KEY", "k1011")
    monkeypatch.delenv("PLAN_SOURCE_SERVICE", raising=False)


@pytest.mark.parametrize("kind,cap", [("plandefinitions", 200), ("concepts", 500)])
def test_picker_list_is_fetched_with_contracts_key(client, admin_token, keyed, kind, cap):
    from app import main
    with patch.object(main.http_requests, "get", return_value=_resp()) as g:
        r = client.get(f"/api/v1/plan/{kind}?per_page=99999", headers=auth(admin_token))
    assert r.status_code == 200 and r.json == {"items": [{"guid": "g1"}]}
    url, kw = g.call_args.args[0], g.call_args.kwargs
    assert url == f"http://plan-test/api/v1/{kind}"
    assert kw["params"] == {"per_page": cap}
    assert kw["headers"]["X-Service-Key"] == "k1011"
    assert kw["headers"]["X-Source-Service"] == "contract.pdhc"


def test_without_a_login_it_is_refused(client, keyed):
    from app import main
    with patch.object(main.http_requests, "get", return_value=_resp()) as g:
        r = client.get("/api/v1/plan/concepts")
    assert r.status_code == 401 and not g.called


def test_it_is_not_a_general_proxy(client, admin_token, keyed):
    from app import main
    with patch.object(main.http_requests, "get", return_value=_resp()) as g:
        r = client.get("/api/v1/plan/forms", headers=auth(admin_token))
    assert r.status_code == 404 and not g.called


def test_a_plan_refusal_is_an_error_not_an_empty_list(client, admin_token, keyed):
    from app import main
    with patch.object(main.http_requests, "get", return_value=_resp(401, {})):
        r = client.get("/api/v1/plan/concepts", headers=auth(admin_token))
    assert r.status_code == 502 and r.json["status"] == 401


def test_the_page_no_longer_reads_plan_from_the_browser():
    from pathlib import Path
    page = (Path(__file__).resolve().parents[2] / "web/dist/index.html").read_text()
    assert 'fetch(PLAN_URL' not in page
    assert 'api("/api/v1/plan/plandefinitions' in page and 'api("/api/v1/plan/concepts' in page
