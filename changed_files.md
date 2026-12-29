## Changed files

List all edited files (full path), newest first.

- `app/docker-compose.yml` — Ticket #72: pinned host interface `127.0.0.1:` on 9020/9021/9022 so DB/api/web ports are localhost-only (were binding to `0.0.0.0`, exposed on LAN via colima ssh-mux forwarder → CLAUDE.md §3 violation). Deployed + containers recreated on macmini 2026-04-16; `curl http://192.168.1.154:902x/` now refuses, `https://contract.pdhc.se/health` continues 200.
- `app/web/dist/index.html` — full SPA rebuild (dashboard, contract CRUD, user mgmt, routing)
- `app/backend/app/main.py` — added CORS, user update/deactivate/reset-password endpoints
- `app/backend/requirements.txt` — added flask-cors
- `app/docker-compose.yml` — added CORS_ORIGINS env var
- `/Users/martiningvar/T7_sidewinder/Contracts/app/docs/admin-manual.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/web/dist/index.html`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/docs/operator-manual.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/start.sh`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/docs/operator-manual.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/start.sh`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/docs/operator-manual.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/docker-compose.yml`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/docker-compose.yml`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/backend/app/main.py`
- `/Users/martiningvar/T7_sidewinder/Contracts/readme.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/progress.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/docs/architecture.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/docs/api.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/docs/admin-manual.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/docs/operator-manual.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/backend/tests/conftest.py`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/backend/app/__init__.py`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/backend/tests/test_health_and_contracts.py`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/backend/app/main.py`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/backend/app/fhir.py`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/backend/app/security.py`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/backend/app/models.py`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/backend/app/db.py`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/backend/app/config.py`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/backend/Dockerfile`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/backend/requirements.txt`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/docker-compose.yml`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/scripts/test_endpoints.py`
- `/Users/martiningvar/T7_sidewinder/Contracts/app/web/dist/index.html`
- `/Users/martiningvar/T7_sidewinder/Contracts/start.sh`
- `/Users/martiningvar/T7_sidewinder/Contracts/readme.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/progress.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/readme.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/progress.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/readme.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/progress.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/progress.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/changed_files.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/progress.md`
- `/Users/martiningvar/T7_sidewinder/Contracts/readme.md`
- `app/backend/app/config.py` — 2026-04-05 — added REQUEST_BASE_URL for auto-provision
- `app/backend/app/main.py` — 2026-04-05 — added _auto_provision_pat hook on contract create/update

## 2026-04-15 — Health endpoint standardisation (ticket #40)

| File | Change |
|------|--------|
| `app/backend/app/main.py` | `/health` upgraded to CLAUDE.md §10 shape: returns `{status, database, service}` with HTTP 200/503 based on a live `SELECT 1` via `db_session()`. Adds `Access-Control-Allow-Origin: *` and `Cache-Control: no-store`. |
| `miserver:contract-api-1:/srv/app/main.py` | Replaced via `docker cp` + `docker restart contract-api-1`. Pre-change file backed up at `/tmp/contract_main_backup_<stamp>.py` on server. |
| `app/backend/app/main.py` | Ticket #55 — `sso_callback()` now refuses to mint a local JWT when the freshly validated blob has `must_change_password=True`; instead returns `redirect({SSO_BASE_URL}/change-password)`. Once SSO clears the flag, a second SSO login lands here with it off and minting proceeds. Deployed to `/usr/local/www/contract.pdhc/app/backend/app/main.py`; backup `.bak-2026-04-15T18-51-19Z` on server. Rebuilt via `docker-compose up -d --build api` in `/usr/local/www/contract.pdhc/app`; `https://contract.pdhc.se/health` returns 200. |
| `app/web/dist/index.html` | Ticket #55 — central `api()` wrapper's 401 handler previously cleared local auth and navigated to `#/login` (a sign-in button page). Now clears auth, shows a "Session expired — redirecting to sign-in" toast, and `window.location.assign(API + "/api/v1/auth/login")` immediately. So when SSO flushes a user's session (SSO #44), the next /api/ call in the SPA auto-bounces through the SSO handshake instead of stranding the user on a disabled page. Deployed via rebuild of `contract-web` container (nginx image COPIES `dist/` at build time). Verified over the wire: `curl -s https://contract.pdhc.se/ | grep redirecting` hits. |
| `app/backend/app/main.py` | Ticket #70 / CLAUDE.md §10: tightened CORS on `/health` from `Access-Control-Allow-Origin: *` to `https://www.pdhc.se`, added `Access-Control-Allow-Methods: GET` and `Vary: Origin`. Contract runs via docker-compose with a baked image; `start.sh` rebuilds via `docker compose up -d --build` so the change takes effect on restart. Verified: all three headers present, body `{"database":"connected","service":"contract.pdhc","status":"ok"}`, image's `/srv/app/main.py` contains the new code. Server backup at `/tmp/contract_main.py.bak.20260416T185418Z`. Side note, not fixed this session: host-side ports `*:9020/21/22` are LAN-exposed via colima ssh-mux (CLAUDE.md §3 concern — compose port map lacks `127.0.0.1:` prefix). |

## 2026-04-30 — Contract.status enum reduction + governance extensions

| File | Change |
|------|--------|
| `app/web/dist/index.html` | `STATUSES` array trimmed from 14 FHIR R5 codes to a 4-entry `STATUS_OPTIONS` map: `negotiable` (UI: "Under consideration"), `executed` (UI: "Active" — only state that gates request fulfilment), `terminated` ("Expired"), `revoked` ("Revoked"). Status badge map / detail-view tooltip / edit-form `<select>` all updated. Added a "Compliance & provider data" form block: 3 checkboxes (Legally OK / PUB exists / Legal Provider) + 1 radio (Provider data status: ok/deficient/unclear). Persisted as FHIR `Contract.extension[]` with canonical URLs `https://contract.pdhc.se/StructureDefinition/{legally-ok,pub-exists,legal-provider,provider-data-status}` so the JSON travels portably across FHIR servers. Deployed via `docker cp` to `contract-web-1:/usr/share/nginx/html/index.html`. |
| `app/docs/admin-manual.md` | New §3.1.1 Status (FHIR-code-to-UI-label mapping), §3.1.2 Compliance + provider-data extensions table. |
| `app/docs/api.md` | Example payloads use `executed` for active or `negotiable` for new contracts. Status table + extensions table added. Status gate paragraph updated: only `executed` accepts submissions. |
| `app/docs/architecture.md` | §4.2 expanded to document the four extension URLs + FHIR-portability rationale + the constrained 4-code status set. |
| miserver bind-mount via `colima ssh -- sudo cp` | All 4 manuals + 3 runbooks copied into `/usr/local/www/contract.pdhc/app/docs/` (VM-side path — host's `/usr/local/www` is not auto-mounted into Colima). All `https://contract.pdhc.se/docs/*.md` URLs now serve the updated content. |

## 2026-05-27T08:20:50Z — fix: contract list not refreshing after delete (web)
- app/web/dist/index.html (deleteContract: force render when hash already #/contracts)

## 2026-06-09T09-XX-XXZ — feat #231: contract emits PatientConsent on patient-signer (Lag 2022:913 §5)

- `app/backend/app/consent_emitter.py` (NEW): pure FHIR parsers
  (_extract_patient_signers / _extract_provider_org_guids /
  _extract_expires_at), idempotent IPS HTTP layer (_list_active_consents,
  _post_grant, _post_revoke), and the lifecycle helpers
  `emit_patient_consents(contract_resource)` and
  `revoke_patient_consents(contract_resource, reason=...)`.
- `app/backend/app/config.py`: new `IPS_BASE_URL` + `IPS_API_KEY` env
  knobs. Empty IPS_BASE_URL → emitter is a noop (local dev safety).
- `app/backend/app/main.py`:
    - Imports the emitter helpers.
    - New `_emit_consents_for_lifecycle(contract_resource)` dispatcher
      that emits grants on active statuses
      (executed/executable/offered/renewed) and revokes on end-of-life
      statuses (cancelled/terminated/revoked).
    - POST /fhir/Contract and PUT /fhir/Contract/<guid> call the
      dispatcher after the DB commit.
    - DELETE /fhir/Contract/<guid> snapshots the resource before
      deletion and calls `revoke_patient_consents` with
      `reason='contract_deleted:<guid>'`.
    - Best-effort: emitter exceptions are logged but never propagate
      to the contract write — a flaky IPS must not break contract CRUD.
- `app/backend/tests/test_consent_emitter.py` (NEW, 20 tests):
    - Parsing (7): patient signers single / list form / dedup /
      ignore-non-patients; provider orgs; expires_at present / missing.
    - Service (8): active contract posts grant + verifies body shape;
      multi-signer x multi-grantee cross-product; idempotent against
      existing consent; 409 from IPS treated as success; inactive
      status noop; no patient signer noop; no provider org noop;
      revoke matching contract_guid (and only that one); no match noop.
    - Route integration (4): POST executed → emits; PUT to cancelled
      → revokes; DELETE → revokes; re-PUT same contract is idempotent.
- ips.pdhc/gateway/app/models/patient_consent.py:
    - Added `'contract'` to `CONSENT_GRANTED_VIA` so the auto-emit
      channel is a distinct enum value (was: portal / in_person /
      paper / phone / other).

Tests: 70/70 contract.pdhc green (was 50/50). 229/229 ips.pdhc still
green after the enum addition.

## 2026-06-09T10-XX-XXZ — docs #232: concept-shaped framing (Contract vs PatientConsent vs PatientBlock)

- `app/docs/architecture.md`: new §1.3 "Where contracts fit in the PDL
  consent + blocking model" — concept matrix (what each is shaped by,
  where it lives, what PDL/legal basis underwrites it), the "shape
  is the giveaway" prose explaining contracts are concept-shaped not
  patient-shaped, and the auto-emit cross-reference to #231 explaining
  why the signer reference and the auto-emitted PatientConsent are
  two distinct artefacts in two distinct services.
- `app/docs/admin-manual.md`: §3 callout above "Creating contracts"
  pointing to the framing section in architecture.md so operators
  using the create-form path see the distinction at the moment of
  decision.

Docs-only. No code change, no deploy. Pairs with #198 + #229 + #231
that landed earlier in the same session — the framing now has live
references to point at, not future tense.

## 2026-06-09T11-XX-XXZ — feat #230: contract signer[] validation

- `app/backend/app/fhir.py`: `ensure_contract_shape` now validates
  `signer[]` via new `_validate_signer(s, i, ref_pattern)` helper.
  Each signer must carry: `type` (CodeableConcept-shaped object),
  `party` (Reference or list of References, each with non-empty
  `reference` matching `ResourceType/id`), and `signature[]` (non-empty
  array; each Signature requires non-empty `data`). No I/O — pure
  shape validation.
- `app/backend/app/signer_resolver.py` (NEW): post-shape catalogue
  resolution called from the route layer. Patient signers verified
  via best-effort GET against IPS (skips when `IPS_BASE_URL` is empty
  to match #231 local-dev posture); User/Practitioner via local users
  table; Organization accepted on shape alone (no SSO client in
  contract.pdhc yet — documented in module docstring).
  `STRICT_SIGNER_VALIDATION` env (default true) controls whether
  resolution failures reject the contract or downgrade to a warning.
  Reads env over Config class to survive pytest's monkeypatch.setenv
  pattern (Config snapshots env at import time).
- `app/backend/app/main.py`: new `_verify_signers` helper called
  AFTER `ensure_contract_shape` + `_validate_scope_concepts` in both
  create_contract and update_contract. Returns
  `{error:'signer_unresolved', failures:[...]}` with 400 when any
  reference doesn't resolve.
- `app/backend/app/config.py`: new `STRICT_SIGNER_VALIDATION` knob.
- `app/backend/tests/test_signer_validation.py` (NEW, 24 tests):
  Layer 1 — structural (13): valid; no signer field; empty array;
  non-array; missing type; type not object; missing party; empty
  reference; bad reference shape; missing signature; empty signature
  array; missing data; empty data.
  Layer 2 — patient resolution (5): IPS unset skips; IPS 404 rejects
  in strict; IPS 200 accepts; lenient downgrades 404; network error in
  strict rejects.
  Layer 2 — user/practitioner (3): unresolvable rejects in strict;
  resolvable accepts; lenient accepts unresolvable.
  Layer 2 — organization (1): accepted on shape alone (no SSO client).
  Route 400 shape (2): shape error returns `error='validation'` with
  field-level message; resolution error returns `error='signer_unresolved'`
  with `failures` list.
- `app/backend/tests/test_consent_emitter.py`: updated `_signed_contract`
  fixture to produce shape-valid signers; added
  `STRICT_SIGNER_VALIDATION=false` env to test setup so the emitter
  tests don't try to reach IPS to verify their fake patient guids.

Tests: full contract.pdhc suite 94/94 green (was 70/70).

## 2026-07-06 — M0 #414: adopt affiliations[] org identity
- app/backend/app/reform_identity.py — NEW config-free helper
  care_unit_guids_from_blob() (Zone-1 care units from affiliations[]).
- app/backend/app/main.py — import it; carry session_phases + care_unit_guids
  into the local JWT + /api/v1/auth/me, dual with legacy effective_phases/
  organization_ids.
- app/backend/tests/test_reform_identity.py — NEW, 3 tests. Suite 112/112.
- contract.pdhc/app/docs/architecture.md (Port Allocation section)
- app/backend/app/main.py — public /fhir/Contract/<guid>/scope now returns `parties` (mirrors /internal); closes gateway fetch_parties gap from gateway 2941f65
- app/backend/tests/test_scope.py — +test_public_scope_endpoint_returns_parties (suite 116)

- app/backend/app/main.py — GET /fhir/Contract now paginates (_count 1..200 + _offset, adds Bundle.total). Deployed 2026-08-15 (contract-api rebuild).
- app/docker-compose.yml — api env passthroughs: REQUEST_BASE_URL/IPS_BASE_URL/IPS_API_KEY/APP_VERSION (were defined in .env but never injected → PAT auto-provision hit localhost:9060). .env APP_VERSION=e2bc4c4.
- app/backend/app/consent_emitter.py — send IPS auth as `Authorization: ApiKey <key>` (ips ignores X-API-Key → 401; same as #558). .env IPS_BASE_URL=host.docker.internal:9040 + IPS_API_KEY (minted ips ApiKey guid 41878bc0 for "contract.pdhc consent emitter"). Deployed 2026-08-15 (contract-api rebuild).

## 2026-09-23 — #599 (onboard.pdhc OB-7 enablers)
/Users/martiningvar/T7_sidewinder/contract.pdhc/app/backend/app/fhir.py
/Users/martiningvar/T7_sidewinder/contract.pdhc/app/backend/app/main.py
/Users/martiningvar/T7_sidewinder/contract.pdhc/app/backend/app/scope_validation.py
/Users/martiningvar/T7_sidewinder/contract.pdhc/app/backend/app/signer_resolver.py
/Users/martiningvar/T7_sidewinder/contract.pdhc/app/backend/tests/test_onboarding_enablers.py   (new)

## #691 deploy 2026-09-23 — files copied to miserver (no local source change)
- app/backend/app/{fhir,main,scope_validation,signer_resolver}.py
- app/backend/tests/test_onboarding_enablers.py

## #706 — service-key write path, 2026-09-29
- /Users/martiningvar/T7_sidewinder/contract.pdhc/app/backend/app/main.py
- /Users/martiningvar/T7_sidewinder/contract.pdhc/app/backend/tests/test_service_key_write.py (new)
- app/backend/app/main.py (#755 — refuse a non-GUID provider reference)
- app/backend/tests/test_provider_ref_guard.py (#755)
/Users/martiningvar/T7_sidewinder/contract.pdhc/app/backend/app/signer_resolver.py
/Users/martiningvar/T7_sidewinder/contract.pdhc/app/backend/tests/test_signer_validation.py
/Users/martiningvar/T7_sidewinder/contract.pdhc/deploy/smoke_siblings.py
/Users/martiningvar/T7_sidewinder/contract.pdhc/deploy/smoke_siblings.sh
/Users/martiningvar/T7_sidewinder/contract.pdhc/app/backend/tests/test_smoke_siblings_paths.py
/Users/martiningvar/T7_sidewinder/contract.pdhc/app/web/dist/index.html
/Users/martiningvar/T7_sidewinder/contract.pdhc/app/backend/app/main.py
/Users/martiningvar/T7_sidewinder/contract.pdhc/app/backend/tests/test_sso_entry.py
/Users/martiningvar/T7_sidewinder/contract.pdhc/app/web/dist/index.html
/Users/martiningvar/T7_sidewinder/contract.pdhc/app/docs/architecture.md
/Users/martiningvar/T7_sidewinder/contract.pdhc/app/docs/operator-manual.md
- 2026-10-13 app/backend/app/config.py — #816: SESSION_COOKIE_SECURE/HTTPONLY/SAMESITE

## #834 / #832 — mask the client id; the 401 check cannot prove a pair (2026-10-19)

- /Users/martiningvar/T7_sidewinder/contract.pdhc/deploy/smoke_siblings.py
- /Users/martiningvar/T7_sidewinder/contract.pdhc/deploy/smoke_siblings.sh

## 2026-11-14 — #998: docs baked into contract-web; trust line out of the repo compose
- app/web/Dockerfile — build context is the app dir; COPY docs/ into /usr/share/nginx/docs
- app/.dockerignore (NEW) — whitelist web/nginx.conf, web/dist/, docs/ (never .env)
- app/docker-compose.yml — web: context . + dockerfile web/Dockerfile, the ./docs bind mount removed (Colima resolved it inside its VM to a stale copy); db: POSTGRES_HOST_AUTH_METHOD: trust removed (production dropped it in #846, the repo never did)

## #931 — contract reads plan.pdhc with its own service key (2026-11-16)
- /Users/martiningvar/T7_sidewinder/contract.pdhc/app/backend/app/scope_validation.py — plan_read_headers(); the concept lookup sends it
- /Users/martiningvar/T7_sidewinder/contract.pdhc/app/docker-compose.yml — api: PLAN_SOURCE_SERVICE / PLAN_SERVICE_KEY substituted from .env
- app/.env.example; /Users/martiningvar/T7_sidewinder/contract.pdhc/app/backend/tests/test_plan_read_key_931.py (NEW)

## 2026-11-21 — #1020 (epic #1015) EPS_* first, IPS_* as deprecated fallback
- app/backend/app/eps_env.py (NEW) — the one helper for every IPS_* environment read
- app/backend/app/config.py — IPS_BASE_URL / IPS_API_KEY config keys filled by eps_env
- app/backend/app/signer_resolver.py — _ips_base / _ips_headers env reads via eps_env (None semantics kept)
- app/docker-compose.yml — api passes EPS_BASE_URL / EPS_API_KEY (explicit env list, no env_file)
- app/.env.example — EPS_BASE_URL=https://eps.pdhc.se, EPS_API_KEY; IPS_* commented, deprecated
- app/docs/operator-manual.md, deploy/smoke_siblings.py, deploy/smoke_siblings.sh — name EPS_*; stale host.docker.internal claims removed
- app/backend/tests/test_eps_env.py (NEW, 11 tests)
2026-11-24 #1011: app/backend/app/main.py, app/web/dist/index.html, deploy/smoke_siblings.py, app/backend/tests/test_plan_picker_1011.py

- 2026-12-03 app/backend/app/main.py, app/web/dist/index.html, app/backend/tests/test_sso_entry.py — logout ends the sso.pdhc session

- 2026-12-04 #1028 (phase 4 of #1015): eps_env reads EPS_* only - the IPS_* fallback is removed; tests flipped to "the old name is never read"; .env.example note

- 2026-12-04 #1028: app/docker-compose.yml - the IPS_BASE_URL / IPS_API_KEY pass-through removed (the app reads EPS_* only); applied on the server by plans/eps_rename/ops/p4_1_env_1028.sh

- 2026-12-29 QC wave 2 (branch fix/qc-wave2-hardening, not deployed): app/backend/app/{main,consent_emitter,consent_reconciler,fhir}.py, app/web/dist/index.html, app/docker-compose.yml, .gitignore, app/docs/{api,architecture,operator-manual}.md, app/backend/tests/{test_qc_wave2 (NEW),test_consent_emitter,test_consent_reconciler}.py, progress.md
