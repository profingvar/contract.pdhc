"""#931 — contract's scope check reads plan.pdhc with its own read_only key."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from tests.test_scope import _set_env  # noqa: F401  (autouse env)


@pytest.fixture()
def app():
    from app.main import create_app
    return create_app()


def _ok():
    r = MagicMock(status_code=200); r.json.return_value = {}
    return r


def test_unset_key_sends_no_credential(app, monkeypatch):
    monkeypatch.delenv("PLAN_SERVICE_KEY", raising=False)
    from app import scope_validation as sv
    with app.app_context():
        assert sv.plan_read_headers() == {}


def test_the_concept_lookup_carries_the_key(app, monkeypatch):
    monkeypatch.setenv("STRICT_SCOPE_CONCEPTS", "true")
    monkeypatch.setenv("PLAN_BASE_URL", "http://plan-test")
    monkeypatch.setenv("PLAN_SERVICE_KEY", "k931")
    monkeypatch.delenv("PLAN_SOURCE_SERVICE", raising=False)
    from app import scope_validation as sv
    with app.app_context(), patch.object(sv.requests, "get", return_value=_ok()) as g:
        ok, _ = sv.verify_concepts_exist(["11111111-1111-1111-1111-111111111111"])
    assert ok and g.called
    h = g.call_args.kwargs["headers"]
    assert h["X-Service-Key"] == "k931" and h["X-Source-Service"] == "contract.pdhc"
