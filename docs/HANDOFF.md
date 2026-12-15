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

The existing Astro landing page under `website/` was not changed. The existing Remy scaffold under `src/api`, `src/connectors`, `src/memory`, `src/runtime`, `src/worker`, and `src/web` was not changed. Remy-specific implementation remains separate from the vendored Hermes source.
