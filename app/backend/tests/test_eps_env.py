"""#1020 (epic #1015): contract reads EPS_* first, IPS_* as the deprecated fallback.

contract's IPS_* environment reads are IPS_BASE_URL and IPS_API_KEY, in two
places: `Config` (read once at import, used by consent_emitter) and
`signer_resolver` (env over app.config, re-read per call). Both go through
`app.eps_env.eps_env`. Pinned for each:

- the new name wins over the old one;
- the old name alone still works (an un-migrated .env keeps running);
- both unset is exactly what it was before: "" in Config, and in
  signer_resolver "fall through to app.config" (#833: no invented default).
"""
from __future__ import annotations

import importlib.util
import os
import pathlib

import pytest

from app.eps_env import eps_env

NEW_URL, OLD_URL = "http://eps.test", "http://ips.test"
NEW_KEY, OLD_KEY = "n" * 40, "o" * 40
NAMES = ("EPS_BASE_URL", "IPS_BASE_URL", "EPS_API_KEY", "IPS_API_KEY")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", "test")
    monkeypatch.setenv("DATABASE_URL", os.getenv(
        "TEST_DATABASE_URL", "sqlite+pysqlite:///:memory:"))
    monkeypatch.setenv("BOOTSTRAP_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", "password")
    monkeypatch.setenv("AUTH_DISABLED", "true")
    monkeypatch.setenv("FLASK_ENV", "development")
    for k in NAMES:
        monkeypatch.delenv(k, raising=False)


def _fresh_config():
    """Evaluate config.py's class body NOW, against the current environment,
    without replacing the `app.config` module other tests already imported."""
    path = pathlib.Path(__file__).resolve().parents[1] / "app" / "config.py"
    spec = importlib.util.spec_from_file_location("app._config_probe_1020", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.Config


# -- the helper ------------------------------------------------------------

def test_helper_new_name_wins(monkeypatch):
    monkeypatch.setenv("EPS_API_KEY", NEW_KEY)
    monkeypatch.setenv("IPS_API_KEY", OLD_KEY)
    assert eps_env("API_KEY") == NEW_KEY


# Phase 4 (#1028, 2026-12-04): the IPS_* fallback is REMOVED. Each test that
# proved the old name still worked now proves the old name is never read.
def test_helper_old_name_is_never_read(monkeypatch):
    monkeypatch.setenv("IPS_API_KEY", OLD_KEY)
    assert eps_env("API_KEY") == ""


def test_helper_blank_new_name_does_not_fall_back(monkeypatch):
    # docker-compose `EPS_API_KEY: ${EPS_API_KEY:-}` delivers an absent key as "".
    monkeypatch.setenv("EPS_API_KEY", "")
    monkeypatch.setenv("IPS_API_KEY", OLD_KEY)
    assert eps_env("API_KEY") == ""


def test_helper_both_unset_returns_the_callers_default():
    assert eps_env("BASE_URL") == ""
    assert eps_env("BASE_URL", None) is None


# -- Config ------------------------------------------------------------------

def test_config_new_names_win(monkeypatch):
    for k, v in (("EPS_BASE_URL", NEW_URL), ("IPS_BASE_URL", OLD_URL),
                 ("EPS_API_KEY", NEW_KEY), ("IPS_API_KEY", OLD_KEY)):
        monkeypatch.setenv(k, v)
    c = _fresh_config()
    assert (c.IPS_BASE_URL, c.IPS_API_KEY) == (NEW_URL, NEW_KEY)


def test_config_old_names_are_never_read(monkeypatch):
    monkeypatch.setenv("IPS_BASE_URL", OLD_URL)
    monkeypatch.setenv("IPS_API_KEY", OLD_KEY)
    c = _fresh_config()
    assert OLD_URL not in (c.IPS_BASE_URL, c.IPS_API_KEY)
    assert OLD_KEY not in (c.IPS_BASE_URL, c.IPS_API_KEY)


def test_config_both_unset_is_empty_so_consent_emission_stays_a_noop():
    c = _fresh_config()
    assert (c.IPS_BASE_URL, c.IPS_API_KEY) == ("", "")


# -- signer_resolver (env over app.config) ----------------------------------

@pytest.fixture()
def app():
    from app.main import create_app
    return create_app()


def test_resolver_new_names_win(app, monkeypatch):
    from app import signer_resolver as sr
    for k, v in (("EPS_BASE_URL", NEW_URL + "/"), ("IPS_BASE_URL", OLD_URL),
                 ("EPS_API_KEY", NEW_KEY), ("IPS_API_KEY", OLD_KEY)):
        monkeypatch.setenv(k, v)
    with app.app_context():
        assert sr._ips_base() == NEW_URL
        assert sr._ips_headers()["Authorization"] == f"ApiKey {NEW_KEY}"


def test_resolver_never_reads_the_old_names(app, monkeypatch):
    from app import signer_resolver as sr
    # Values that exist ONLY in the old env names: the suite's app.config
    # legitimately carries IPS_BASE_URL = OLD_URL as a config KEY.
    only_old_url, only_old_key = "http://only-in-ips-env.test", "z" * 40
    monkeypatch.setenv("IPS_BASE_URL", only_old_url)
    monkeypatch.setenv("IPS_API_KEY", only_old_key)
    with app.app_context():
        assert sr._ips_base() != only_old_url
        assert only_old_key not in sr._ips_headers().get("Authorization", "")


def test_resolver_both_unset_falls_through_to_app_config(app):
    """Neither name in the environment -> app.config decides, as before. A
    helper that invented a URL here would make signer validation call out
    from an install that configured nothing."""
    from app import signer_resolver as sr
    with app.app_context():
        app.config["IPS_BASE_URL"] = ""
        app.config.pop("IPS_API_KEY", None)
        app.config.pop("INTERNAL_SERVICE_KEY", None)
        assert sr._ips_base() == ""
        assert "Authorization" not in sr._ips_headers()
        app.config["IPS_BASE_URL"] = "http://from-config.test/"
        assert sr._ips_base() == "http://from-config.test"


# -- compose plumbing --------------------------------------------------------

def test_compose_passes_the_EPS_names_to_the_api_container():
    """contract's api lists its environment explicitly (no env_file), so an
    EPS_* key the operator adds to .env never reaches the process unless it
    is named here. The IPS_* names were dropped from it on purpose (#1028)."""
    compose = (pathlib.Path(__file__).resolve().parents[2]
               / "docker-compose.yml").read_text()
    for k in ("EPS_BASE_URL", "EPS_API_KEY"):
        assert f"      {k}: ${{{k}:-}}\n" in compose, k
