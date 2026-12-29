from __future__ import annotations

import os

from .eps_env import eps_env


def getenv_required(name: str) -> str:
    v = os.getenv(name)
    if not v:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return v


def env_flag_default_true(name: str) -> bool:
    """A fail-closed boolean: True unless the variable is explicitly
    false/0/no/off. Unset or EMPTY counts as True, so a blank line in .env
    cannot silently switch a safeguard off."""
    return os.getenv(name, "").strip().lower() not in ("false", "0", "no", "off")


def _session_cookie_secure(production: bool) -> bool:
    """#816 — mark the session cookie Secure so it never travels in clear.

    This cookie carries the SSO token and the access blob. nginx terminates
    TLS and proxies plain HTTP to gunicorn, so Flask sees an http request and
    cannot infer the flag; it has to be set deliberately.

    The vhost's `return 301 https://` does not make it unnecessary: a browser
    holding a non-Secure cookie attaches it to the cleartext request and only
    THEN receives the redirect, so the token is already on the wire. HSTS is
    what prevents that first request. contract.pdhc.se is one of only two
    vhosts that already sends it (#816 Part B covers the other nine).

    Off outside production, where the service is plain http://localhost and a
    Secure cookie would simply never be stored.

    Overridable, because the flag has one real cost: production reached
    directly on 127.0.0.1:<port> through an ssh forward is plain HTTP, so a
    logged-in page cannot be debugged that way while this is on. An EMPTY
    value counts as unset rather than false — reading `FOO=` as false would
    silently disable it in production.
    """
    raw = os.getenv("SESSION_COOKIE_SECURE", "").strip()
    if raw:
        return raw.lower() in ("1", "true", "yes")
    return production


class Config:
    ENV = os.getenv("FLASK_ENV", "production")
    JWT_SECRET_KEY = getenv_required("JWT_SECRET_KEY")
    SECRET_KEY = os.getenv("SECRET_KEY", os.getenv("JWT_SECRET_KEY", ""))
    DATABASE_URL = getenv_required("DATABASE_URL")

    # Rate limit: 100 read requests/hour per IP
    READ_RATE_LIMIT = os.getenv("READ_RATE_LIMIT", "100 per hour")

    # Internal service key — gateway.pdhc uses this to call scope endpoint without SSO
    INTERNAL_SERVICE_KEY = os.getenv("INTERNAL_SERVICE_KEY", "")

    # request.pdhc — for auto-provisioning PATs on contract save
    REQUEST_BASE_URL = os.getenv("REQUEST_BASE_URL", "http://localhost:9060")

    # eps.pdhc (formerly ips.pdhc) — for auto-emitting PatientConsent when a
    # contract is signed by a patient (#231). Empty -> consent emission is a
    # noop (local dev / standalone install). The API key is optional; when
    # absent the emitter falls back to INTERNAL_SERVICE_KEY.
    # #1020 (epic #1015): EPS_BASE_URL / EPS_API_KEY are read first, the
    # deprecated IPS_* names only when the new one is blank. The config KEYS
    # keep their old names, so every reader of app.config is unchanged.
    IPS_BASE_URL = eps_env("BASE_URL", "")
    IPS_API_KEY = eps_env("API_KEY", "")

    # Ticket #230 — Contract.signer[] reference resolution.
    # When True (default), a signer pointing at a non-existent Patient,
    # User, or Practitioner rejects the contract write with 400.
    # When False, every resolution failure is downgraded to a warning
    # and the write proceeds. Local dev sets this False so writes work
    # without IPS running.
    STRICT_SIGNER_VALIDATION = os.getenv(
        "STRICT_SIGNER_VALIDATION", "true"
    ).lower() in ("true", "1", "yes")

    # plan.pdhc — used by scope-concept existence validation (#135).
    PLAN_BASE_URL = os.getenv("PLAN_BASE_URL", "https://plan.pdhc.se")

    # When True, contract create/update verifies each concept GUID in
    # term[] actually exists in plan.pdhc. If plan.pdhc is unreachable,
    # the contract write is refused (503). Set to false during local
    # dev when plan.pdhc isn't running.
    STRICT_SCOPE_CONCEPTS = os.getenv(
        "STRICT_SCOPE_CONCEPTS", "true"
    ).lower() in ("true", "1", "yes")

    # GDPR step 5B — a contract with no request_scope/return_scope concept
    # terms permits every concept. When True (the default, everywhere), a
    # write that makes a contract active (status executed/renewed) without
    # explicit concept scope is refused with 400 explicit_scope_required,
    # unless an SU admin sends X-Allow-Unscoped-Contract: 1 (audited).
    # Only an explicit false/0/no/off turns it off; an EMPTY value counts as
    # unset, so a blank `REQUIRE_EXPLICIT_CONTRACT_SCOPE=` cannot disable it.
    REQUIRE_EXPLICIT_CONTRACT_SCOPE = env_flag_default_true(
        "REQUIRE_EXPLICIT_CONTRACT_SCOPE")

    # SSO integration
    AUTH_DISABLED = os.getenv("AUTH_DISABLED", "false").lower() in ("true", "1", "yes")
    # Rollup #350 §5.1 — refuse to boot with AUTH_DISABLED=true unless
    # FLASK_ENV=development. Matches the pattern in request.pdhc's
    # config.py §91 guard. A stale prod .env with AUTH_DISABLED=true
    # would otherwise silently open contract writes to anonymous
    # callers.
    if AUTH_DISABLED and ENV != "development":
        raise RuntimeError(
            "AUTH_DISABLED=true requires FLASK_ENV=development. "
            f"Refusing to start with auth bypassed in FLASK_ENV={ENV!r}."
        )

    # ---- #816: session cookie hardening ------------------------------
    SESSION_COOKIE_SECURE = _session_cookie_secure(not AUTH_DISABLED)
    # No script should read this cookie. Flask already defaults it True;
    # stated so a future edit argues with a line, not an absence.
    SESSION_COOKIE_HTTPONLY = True
    # 'Lax', NOT 'Strict', and load-bearing: SSO login finishes with a
    # top-level GET redirect from sso.pdhc.se back to SSO_CALLBACK_URL
    # below. Lax sends the cookie on a top-level navigation; Strict
    # withholds it and breaks login with no error anyone can read.
    SESSION_COOKIE_SAMESITE = "Lax"

    SSO_BASE_URL = os.getenv("SSO_BASE_URL", "https://sso.pdhc.se")
    SSO_CLIENT_ID = os.getenv("SSO_CLIENT_ID", "")
    SSO_CLIENT_SECRET = os.getenv("SSO_CLIENT_SECRET", "")
    SSO_CALLBACK_URL = os.getenv("SSO_CALLBACK_URL", "https://contract.pdhc.se/api/v1/auth/callback")
