# Remy Hermes migration handoff

## Current phase

Phase 1 is complete: the full Hermes baseline was vendored and smoke-tested. The stripping phase is also complete: clearly removable UI, test, evaluation, contributor, packaging, CI, and desktop-QA groups were removed one candidate at a time with regression checks after each removal. The current phase is Remy-specific identity, authorization, audit, profile, and memory-boundary implementation.

All paths in this handoff are relative to the repository root. Commands should be run from the repository root; no machine-specific checkout path is required.

## Baseline contents

The repository contains the full Hermes Agent tree at commit `1b8780fa5f9c33c4315534287ebe7301d225acf9` under `src/core/`. Its internal root layout is preserved because Hermes imports packages such as `agent`, `gateway`, `tools`, `persistence`, `hermes_cli`, `hermes_agent`, `terminal_backends`, `providers`, `plugins`, and `skills` as top-level modules. The upstream MIT license remains at `src/core/LICENSE`; attribution is also recorded in the root `NOTICE` and `src/core/UPSTREAM.md`.

The full `Remy design` Google Doc, including nested tabs, is exported to `docs/DESIGN.md`. The supplied binding ruleset is in `RULES.md`. The existing Astro landing page and the existing Remy scaffold remain untouched.

## Supported baseline environment

Hermes's current dependency metadata gates most runtime dependencies behind Python 3.14, so the supported baseline uses Python 3.14.10 in `.venv-hermes314/`. The sandbox system Python is 3.12.3 and is not used for the Hermes runtime.

The normal editable dependency resolution at the pinned commit has an upstream conflict: `browser-harness==0.1.13` requires `pillow==12.3.0`, while Hermes pins `pillow==13.0.0`. To avoid changing upstream metadata, the baseline was installed editable with `--no-deps`, followed by a manually selected core/API dependency set. This is recorded as an upstream packaging issue and not as a Remy source modification.

## Checks completed

| Check | Result |
|---|---|
| `python3 -m compileall -q src/core` | Passed for the complete vendored tree. |
| Broad import closure under `PYTHONPATH=src/core` | Passed for `hermes_constants`, `run_agent`, `agent`, `tools`, `gateway`, `persistence`, `hermes_cli`, `hermes_platform`, `hermes_secret_port`, and `pm`. |
| `hermes --help` | Passed in the baseline environment. |
| `hermes gateway --help` and `hermes gateway run --help` | Passed. |
| `hermes serve --help` | Passed; Hermes identifies it as the legacy headless backend command and recommends the gateway. |
| Gateway startup | Passed in an isolated temporary `HERMES_HOME`, using `hermes gateway run --listen 127.0.0.1:18778 --force --external-supervisor`. The API server used separate loopback port `18779`. |
| Authenticated API health | Passed: `GET /health` returned `{"status":"ok","platform":"hermes-agent","version":"unknown"}`. |
| API chat smoke request | The authenticated `POST /v1/chat/completions` route returned HTTP 200 and an explicit failed completion. With no usable provider configuration, Hermes reported `Codex Responses stream did not emit a terminal response` and marked the response `hermes.completed=false`, `hermes.failed=true`, and `error_code=agent_error`. This is the expected honest baseline failure, not a successful model response. |

The API smoke used a temporary strong local `API_SERVER_KEY`; no credential was written to the repository. The separate ports matter because the gateway listener and API server cannot bind the same address.

## Stripping log

### Candidate 1: `src/core/apps/`

Removed the upstream desktop, bootstrap-installer, shared frontend, and documentation workspace. The backend import scan found no runtime `from apps` or `import apps` dependency; remaining references were build scripts and documentation tooling owned by the removed workspace.

The post-removal checks all passed. `python3 -m compileall -q src/core` passed, the broad import closure passed for the ten baseline modules, the gateway started in a fresh temporary home, authenticated `GET /health` returned `{"status":"ok","platform":"hermes-agent","version":"unknown"}`, and authenticated `POST /v1/chat/completions` returned HTTP 200 with the expected unconfigured-provider error `Codex Responses stream did not emit a terminal response` and `hermes.failed=true`.

### Candidate 2: `src/core/web/`

Inspected Hermes's typed API helpers and gateway client under `web/src/lib/` before removal. They are frontend-specific clients for Hermes's dashboard and do not belong in Remy's separate root `src/web` shell, so no files were copied. The backend import scan found no runtime import of the vendored frontend workspace.

The post-removal checks all passed. `python3 -m compileall -q src/core` passed, the broad import closure passed for the ten baseline modules, the gateway started in a fresh temporary home, authenticated `GET /health` returned `{"status":"ok","platform":"hermes-agent","version":"unknown"}`, and authenticated `POST /v1/chat/completions` returned HTTP 200 with the expected unconfigured-provider error `Codex Responses stream did not emit a terminal response` and `hermes.failed=true`.

### Candidate 3: `src/core/ui-tui/`

Removed Hermes's TypeScript/Ink terminal client. Its references are lazy launch, build, and test paths; the Python `tui_gateway/` package was retained because it is a backend transport boundary. The backend import closure does not require the TypeScript workspace.

The post-removal checks all passed. `python3 -m compileall -q src/core` passed, the broad import closure plus `tui_gateway` passed, the gateway started in a fresh temporary home, authenticated `GET /health` returned `{"status":"ok","platform":"hermes-agent","version":"unknown"}`, and authenticated `POST /v1/chat/completions` returned HTTP 200 with the expected unconfigured-provider error `Codex Responses stream did not emit a terminal response` and `hermes.failed=true`.

### Candidate 4: `src/core/website/`

Removed Hermes's small upstream legacy static-site artifact, including its model-catalog copy. This path is distinct from Remy's root `website/` landing page; the root site was verified unchanged. No backend runtime import required the vendored upstream site directory.

The post-removal checks all passed. `python3 -m compileall -q src/core` passed, the broad import closure plus `tui_gateway` passed, the gateway started in a fresh temporary home, authenticated `GET /health` returned `{"status":"ok","platform":"hermes-agent","version":"unknown"}`, and authenticated `POST /v1/chat/completions` returned HTTP 200 with the expected unconfigured-provider error `Codex Responses stream did not emit a terminal response` and `hermes.failed=true`.

### Candidate 5: `src/core/tests/`

Removed Hermes's Python test suite. It is development-only and is not imported by the runtime packages. The backend regression suite is kept outside the vendored tree: compileall, import closure, gateway startup, authenticated health, and API chat smoke.

The post-removal checks all passed. `python3 -m compileall -q src/core` passed, the broad import closure plus `tui_gateway` passed, the gateway started in a fresh temporary home, authenticated `GET /health` returned `{"status":"ok","platform":"hermes-agent","version":"unknown"}`, and authenticated `POST /v1/chat/completions` returned HTTP 200 with the expected unconfigured-provider error `Codex Responses stream did not emit a terminal response` and `hermes.failed=true`.

### Candidate 6: `src/core/tests-js/`

Removed Hermes's JavaScript/TypeScript test workspace. It contains frontend, desktop, installer, and build test fixtures and is development-only. References outside the directory are CI, package-workspace, lint, and evaluation references; no Python backend runtime import depends on it. The Python backend does not retain a JavaScript test runner as part of the stripped runtime.

The post-removal checks all passed. `python3 -m compileall -q src/core` passed, the broad import closure plus `tui_gateway` passed, the Hermes CLI help checks passed, the gateway started in a fresh temporary home, authenticated `GET /health` returned `{"status":"ok","platform":"hermes-agent","version":"unknown"}`, and authenticated `POST /v1/chat/completions` returned HTTP 200 with the expected unconfigured-provider error `Codex Responses stream did not emit a terminal response` and `hermes.failed=true`.

### Candidate 7: `src/core/evals/`

Removed Hermes's evaluation harness and probe fixtures. It is development-only; references outside it are CI exclusions, code-health configuration, evaluation manifests, and tooling. It is not imported by the backend runtime. Some evaluation probes referenced the separately removed JavaScript test mock helpers, further confirming that this directory is not part of the serving path.

The post-removal checks all passed. `python3 -m compileall -q src/core` passed, the broad import closure plus `tui_gateway` passed, the Hermes CLI help checks passed, the gateway started in a fresh temporary home, authenticated `GET /health` returned `{"status":"ok","platform":"hermes-agent","version":"unknown"}`, and authenticated `POST /v1/chat/completions` returned HTTP 200 with the expected unconfigured-provider error `Codex Responses stream did not emit a terminal response` and `hermes.failed=true`.

### Candidate 8: `src/core/contributors/`

Removed Hermes's contributor-only metadata and catalog contact material. It is not part of the backend runtime; remaining references are repository CI, catalog classification, and documentation tooling.

The post-removal checks all passed. `python3 -m compileall -q src/core` passed, the broad import closure plus `tui_gateway` passed, the Hermes CLI help checks passed, the gateway started in a fresh temporary home, authenticated `GET /health` returned `{"status":"ok","platform":"hermes-agent","version":"unknown"}`, and authenticated `POST /v1/chat/completions` returned HTTP 200 with the expected unconfigured-provider error `Codex Responses stream did not emit a terminal response` and `hermes.failed=true`.

### Candidate 9: `src/core/nix/`

Removed the Nix packaging and flake-check inputs. They are development/release packaging material and are not imported by the Python backend or required by the gateway runtime.

The post-removal checks all passed. `python3 -m compileall -q src/core` passed, the broad import closure plus `tui_gateway` passed, the Hermes CLI help checks passed, the gateway started in a fresh temporary home, authenticated `GET /health` returned `{"status":"ok","platform":"hermes-agent","version":"unknown"}`, and authenticated `POST /v1/chat/completions` returned HTTP 200 with the expected unconfigured-provider error `Codex Responses stream did not emit a terminal response` and `hermes.failed=true`.

### Candidate 10: `src/core/docker/`

Removed Hermes's Docker image, supervisor, entrypoint, and sandbox packaging files. The runtime implementation for Docker terminal sessions remains in `src/core/terminal_backends/docker.py`; only the upstream container packaging directory was removed. No backend runtime package imports files from this directory.

The post-removal checks all passed. `python3 -m compileall -q src/core` passed, the broad import closure plus `tui_gateway` and `terminal_backends.docker` passed, the Hermes CLI help checks passed, the gateway started in a fresh temporary home, authenticated `GET /health` returned `{"status":"ok","platform":"hermes-agent","version":"unknown"}`, and authenticated `POST /v1/chat/completions` returned HTTP 200 with the expected unconfigured-provider error `Codex Responses stream did not emit a terminal response` and `hermes.failed=true`.

### Candidate 11: `src/core/scripts/ci/`

Removed Hermes's CI-only scripts subtree. It contains workflow classifiers, lint/guard programs, CI reporters, and test-environment helpers. No serving-path package imports it; runtime-adjacent packaging modules under `scripts/bundles/` and `scripts/releases/` were retained because `pm/cli.py` and `hermes_cli/release_channels.py` lazily import them.

The post-removal checks all passed. `python3 -m compileall -q src/core` passed, the broad import closure plus `tui_gateway` and `terminal_backends.docker` passed, the Hermes CLI help checks passed, the gateway started in a fresh temporary home, authenticated `GET /health` returned `{"status":"ok","platform":"hermes-agent","version":"unknown"}`, and authenticated `POST /v1/chat/completions` returned HTTP 200 with the expected unconfigured-provider error `Codex Responses stream did not emit a terminal response` and `hermes.failed=true`.

### Candidate 12: `src/core/scripts/code_health/`

Removed the development-only code health framework and its AST/lint/reporting helpers. No serving-path package imports it; it is used by repository maintainers and CI only.

The post-removal checks all passed. `python3 -m compileall -q src/core` passed, the broad import closure plus `tui_gateway` and `terminal_backends.docker` passed, the Hermes CLI help checks passed, the gateway started in a fresh temporary home, authenticated `GET /health` returned `{"status":"ok","platform":"hermes-agent","version":"unknown"}`, and authenticated `POST /v1/chat/completions` returned HTTP 200 with the expected unconfigured-provider error `Codex Responses stream did not emit a terminal response` and `hermes.failed=true`.

### Candidate 13: `src/core/scripts/desktop_rig/`

Removed the desktop QA/probing rig. It is development-only and has no serving-path import. Runtime-adjacent packaging and release scripts remain where Hermes imports them lazily; this removal does not change the backend terminal implementations.

The post-removal checks all passed. `python3 -m compileall -q src/core` passed, the broad import closure plus `tui_gateway` and `terminal_backends.docker` passed, the Hermes CLI help checks passed, the gateway started in a fresh temporary home, authenticated `GET /health` returned `{"status":"ok","platform":"hermes-agent","version":"unknown"}`, and authenticated `POST /v1/chat/completions` returned HTTP 200 with the expected unconfigured-provider error `Codex Responses stream did not emit a terminal response` and `hermes.failed=true`.

## Stripping phase exit

The clearly removable UI, test, evaluation, contributor, packaging, CI, and desktop-QA groups have been removed one candidate at a time and committed separately. The remaining Hermes tree is intentionally runtime-sensitive or needed by lazy runtime commands, including `agent`, `gateway`, `tools`, `persistence`, `plugins`, `skills`, `cron`, `providers`, `terminal_backends`, `speech`, `pm`, `hermes_platform`, `hermes_secret_port`, `tui_gateway`, `bots`, and selected `scripts/bundles`, `scripts/releases`, and installer/update modules. The next phase may begin Remy-specific branding and trust-rank enforcement in the separate root `src/` structure.

## Historical stripping procedure

Before removing any group, inspect its imports and tests. Remove only one candidate group at a time, beginning with clearly removable UI or documentation groups such as `apps/`, `web/`, `ui-tui/`, or an upstream `website/` directory, while preserving Remy's separate `website/` landing page. Keep `pm/`, `hermes_platform/`, `hermes_secret_port/`, `speech/`, `tui_gateway/`, and `bots/` until import and startup evidence proves they are unnecessary.

After every candidate removal, the compile/import checks, gateway startup, authenticated `/health`, and authenticated `/v1/chat/completions` request were rerun. Each removed path, test result, and honest provider failure is recorded above. Remy-specific implementation is now permitted because the stripping phase is complete.

## User-owned files intentionally left alone

During the Hermes baseline and stripping phases, the existing Astro landing page under `website/` and the Remy scaffold under `src/api`, `src/connectors`, `src/memory`, `src/runtime`, `src/worker`, and `src/web` were left unchanged. The Astro landing page remains unchanged from `main`.

## Remy authorization foundation

The initial trust-ranked chat implementation was audited before further work. Findings: authentication relied only on static bearer configuration with no stored Person or AgentProfile records; rank-1 capabilities came from token JSON instead of scoped, revocable grants with provenance; there were no identity or grant revocation checks; memory had no ownership, scope, summary, export, search, or provenance enforcement; the audit table was mutable and had no database append-only guard; schema setup depended on `create_all`; chat-route tests covered only a few token unit cases; and DB/audit outages were not tested.

Implemented in the separate Remy tree:

- `migrations/0001_initial.sql` and `src/api/migrations.py`: versioned SQL migrations for `people`, `person_external_identities`, `agent_profiles`, `trust_grants`, `audit_events`, `conversations`, and `messages` with memory provenance fields. Migration `0002_audit_append_only` installs dialect-specific database triggers that reject audit updates and deletes. `src.api.migrations` applies migrations and bootstraps the configured owner/public Person rows; production no longer relies on `create_all`.
- `src/api/models.py`, `src/api/security.py`: Person, explicit external identity links, AgentProfile, TrustGrant, append-only AuditEvent, and authenticated token-to-subject resolution that requires an active provisioned Person. Rank and revocation come from policy storage; claimed names, headers, and message content are never trusted. Owner-only capabilities cannot be placed in trusted-token configuration or rank-1 grants. Missing, malformed, unknown, and revoked-identity authentication failures are recorded as denied audit events without storing bearer token values.
- `src/api/policy.py`: reusable fail-closed authorization for public chat, memory read/write, tools, terminal, files, calendar, code, external messages, delegation, profile administration, grants, rank changes, and identity management. Missing identity, policy storage, grant/revocation lookup, audit, or required approval denies the action. Delegation cannot elevate rank or grant capabilities the caller lacks. Every decision is audited, with allowed and denied records.
- `src/api/administration.py`, `src/api/routes/admin.py`: owner-only Person provision/list, profile create/list/update, grant create/revoke, rank change, identity revocation, and explicit external-identifier linking, each with audit records. Rank demotion revokes active grants and records both events. Authorization decisions and domain mutation events use distinct audit action names.
- `src/memory/service.py`, `src/api/routes/memory.py`: conversation ownership and scoped grants enforced for list, read, search, summary, export, and write. Rank 2 is denied all memory access; rank 1 sees only explicitly scoped conversations; search results and summaries are restricted to authorized source conversations; writes preserve actor, provenance, source, and observation time; storage failures fail closed.
- `tests/`: integration tests use a temporary SQLite database with the real versioned migrations, covering token failures, owner/trusted/public access, missing/invalid configuration, DB and audit outages, revoked identities and grants, direct and indirect memory access, delegation, administration, rank changes, and append-only audit enforcement.

### Post-implementation checks

| Check | Result |
|---|---|
| `.venv-remy` recreated with `pip install -e '.[dev]'` | Passed. Temporary environment is ignored and not tracked. |
| `PYTHONPATH=. .venv-remy/bin/python -m pytest -q` | 43 passed. |
| `.venv-remy/bin/ruff check src tests` | All checks passed; `src/core` is excluded as vendored upstream code. |
| Hermes compile check | `python3 -m compileall -q src/core` passed. |
| Hermes import closure | Passed for all twelve baseline modules using `.venv-hermes314/bin/python` with `PYTHONPATH=src/core`. |
| Hermes CLI checks | `hermes --help`, `hermes gateway --help`, `hermes gateway run --help`, and `hermes serve --help` passed from the vendored tree. |
| Hermes gateway smoke | Started in a fresh temporary `HERMES_HOME` on gateway port `18778` and API port `18779`. Authenticated `GET /health` returned HTTP 200 with `{"status":"ok","platform":"hermes-agent","version":"unknown"}`. Authenticated `POST /v1/chat/completions` returned HTTP 200 with `hermes.completed=false`, `hermes.failed=true`, and `error_code=agent_error` because no provider was configured. No model completion was fabricated. |
| Repository hygiene | `website/` has no diff from `main`; `src/core` has no working-tree changes; `src/core/LICENSE`, `src/core/UPSTREAM.md`, and root `NOTICE` are present; no credentials or virtual environments are tracked. |

The system-wide `hermes` launcher on this machine resolved a separate runtime that rejected `--listen`; the pinned vendored tree was tested directly instead. No temporary API key or smoke data remains in the repository or temp directories.

Known limitations of this pass: migration and append-only trigger DDL were exercised on SQLite; the Postgres trigger branch is implemented but was not run against a live Postgres server. Approval and delegation exist as reusable fail-closed policy boundaries; no persistent approval store or sub-agent runtime is wired yet.

## Authorization and API boundary audit

A second audit covered API error behavior, trust ranks, append-only auditing, memory isolation, administration boundaries, and real FastAPI integration tests. Fixes are in `src/api/main.py`, `src/api/policy.py`, `src/api/administration.py`, `src/memory/service.py`, `src/api/migrations.py`, and `migrations/0003_single_owner.sql`.

### Fixes made

- API error handling now maps `IdentityUnavailable` to 503, `IdentityRejected` to 403, `MemoryNotFound` to 404, and unexpected exceptions to a generic 500 response without exception text. Domain errors keep stable 400/403/404/503 JSON responses. Unknown policy capabilities and invalid file/calendar access modes now write denied audit events before failing closed; previously they raised without audit. Tests assert these redaction properties on representative 401, 403, 404, 500, and 503 responses: bearer tokens, secrets, SQL statements, database paths, stack traces, and private memory content are absent.
- Trust-rank and administration boundaries now enforce one rank-0 owner at the database level with `migrations/0003_single_owner.sql`. Revoking a person atomically revokes their active grants, writes separate `grant.revoke` events, and records the revoked grant IDs on the `identity.revoke` event; revoking an already-inactive person also cleans up any orphaned active grants. Duplicate-person creation races catch `IntegrityError` and return 400 instead of 503. Owner memory access is restricted to conversations owned by the owner (`conversation.owner_person_id`), including list/search scope filtering; other people's private conversations require a future explicit sharing path. Tests cover token configuration attempts to elevate rank, stale principals after grant revocation/demotion/person revocation, owner-only capability grants inserted directly, exact scope substitution, and non-owner grant revocation attempts.
- Memory conversation creation and message appends now emit distinct domain audit actions (`memory.conversation.create`, `memory.message.append`) in the same transaction as the write, without recording titles or message content. If audit persistence fails, the mutation rolls back and returns 503. `MemoryService` now validates title, role, content, provenance, and source for direct and API callers, rejecting blank values with 400. Rank-1 writers with a scoped `memory:write` grant can append only `user` messages; `system` and `assistant` memory messages are owner-only and denied attempts are audited. Administrative profile create/update, grant create/revoke, rank change, person create/revoke, and external-identity linking are all tested for rollback when domain audit fails. Memory exports retain provenance/source/observation fields, and denied memory responses are tested for content and metadata leakage.
- The migration runner starts an explicit SQLite transaction before running DDL, so SQLite no longer auto-commits partially applied migration statements. Audit-guard installation is now an ordered migration step: a fresh database records `0001_initial`, `0002_audit_append_only`, then `0003_single_owner`, so the guard is installed before later migrations run. A new test verifies a failing multi-statement migration leaves no partial table and no schema_migrations version row. The PostgreSQL audit-guard SQL branch is covered by a connection-spy unit test; live PostgreSQL execution remains a deployment check.

### Tests added

The suite grew from 43 to 69 passing tests. New coverage includes `tests/test_api_errors.py` (stable error mapping, redaction, database outage, unexpected-error handling, and approval-outage handling through a temporary FastAPI test route); revoked-person and orphan-grant cleanup, full administrative audit-rollback coverage, and duplicate-person races in `tests/test_administration.py`; owner memory ownership boundaries, rank-1 system/assistant role denial, direct-service input validation, content-free mutation audits, audit-failure rollback, denied-response leakage, and provenance in `tests/test_memory.py`; single-owner indexing, migration version ordering, partial-migration rollback, and PostgreSQL guard SQL in `tests/test_migrations.py`; unknown-capability/mode audits, owner-only grant rejection, and stale-principal checks in `tests/test_policy.py`; and token-configuration rank caps in `tests/test_security.py`.

### Validation run

| Check | Result |
|---|---|
| `PYTHONPATH=. .venv-remy/bin/python -m pytest -q` | 69 passed. Existing aiosqlite/pytest asyncio deprecation warnings remain. |
| `.venv-remy/bin/ruff check src tests` | All checks passed. |
| `git diff --check` | Passed. |
| `python3 -m compileall -q src/core` | Passed. |
| Hermes import closure | Passed for all twelve modules with `PYTHONPATH=src/core .venv-hermes314/bin/python`. |
| Hermes CLI help checks | Passed for `hermes --help`, `hermes gateway --help`, `hermes gateway run --help`, and `hermes serve --help` through the vendored `hermes_cli.main` entrypoint. The ignored `.venv-hermes314/` has no `bin/hermes` console script, so the module entrypoint was used. |
| Migration CLI smoke | Passed on a temporary SQLite database: applied migrations `0001_initial`, `0002_audit_append_only`, and `0003_single_owner` in version order; a second run applied none. Temporary database deleted. |
| Hermes gateway smoke | Passed in a fresh temporary `HERMES_HOME` with a temporary strong `API_SERVER_KEY`; gateway bound `127.0.0.1:18778` and API server bound `127.0.0.1:18779`. Authenticated `/health` returned HTTP 200 with `{"status":"ok","platform":"hermes-agent","version":"unknown"}`. Authenticated `/v1/chat/completions` returned HTTP 200 with `hermes.completed=false`, `hermes.failed=true`, and `hermes.error_code="agent_error"` because no provider was configured. Temporary home/key/log files were deleted. |
| Repository hygiene | `website/` unchanged from `main`; `src/core` unchanged; `src/core/LICENSE`, `src/core/UPSTREAM.md`, and `NOTICE` intact; no credentials, virtual environments, or smoke data tracked; working tree clean after the documentation commit. |

### Remaining limitations

- PostgreSQL was not available as a live server. The SQLite migration/append-only paths and rollback were executed; the PostgreSQL trigger branch and transactional `engine.begin()` path are verified by code review and SQL-shape unit test only. Run the migrations against a real PostgreSQL instance before production use.
- Approval-required actions fail closed at the policy layer when the approval service is missing, raises, or rejects. No production HTTP route currently exposes an approval-required action. Approval-outage HTTP handling is tested with a temporary FastAPI route that reaches the real policy, audit, dependency, and 503 exception-handler path, but a production approval action endpoint remains future work.
- Connectors, sub-agent runtime, persistent approval storage, memory pruning/archiving, correction/deletion routes, and explicit conversation-sharing grants to the owner are not implemented yet. Delegation and indirect memory paths are covered at the reusable policy and memory-service boundaries.
