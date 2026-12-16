# Remy platform source

This directory contains the Remy application code. It is separate from `website/`, which remains the preserved Astro landing page.

## Shape

- `api/`: FastAPI application, authenticated chat and artifact SSE routes, identity and trust-policy enforcement, owner administration routes, persistent approvals with exact action/resource/parameter binding, expiry, audited decisions and atomic single-use consumption, a narrow action registry at `POST /v1/actions/authorize`, settings, database session, migration runner, validated chart schemas, scoped artifacts, and persistence models.
- `gateway/`: OpenAI-compatible chat provider boundary and server-side image provider boundary. Provider status never exposes credentials.
- `memory/`: conversation/message persistence, message lifecycle, explicit conversation sharing with optional expiry, durable SQL memory records and the memory agent, and bounded memory pruning.
- `worker/`: Celery application shell with a health-check task. No autonomous task scheduler is wired.
- `runtime/`: `VmBridge` protocol and placeholder VM adapter. No host or VM execution is wired.
- `connectors/`: Discord and Telegram connector stubs. No delivery, identity ingestion, or event loop is wired. Connector metadata is never identity proof.
- `web/`: Next.js App Router web application with isolated conversation sessions, streaming, cancellation/retry, safe Markdown and code copy, approvals, memory, artifact panels, controlled SVG charts with table fallback, settings, theme switching, and responsive navigation.
- `core/`: deliberately stripped vendored Hermes runtime. Preserve `src/core/LICENSE`, `src/core/UPSTREAM.md`, and `NOTICE`; see `docs/HANDOFF.md` for its status.

## Local setup

```bash
cp .env.example .env
docker compose up -d
python -m venv .venv
.venv/bin/pip install -e '.[dev]'
PYTHONPATH=. .venv/bin/python -m src.api.migrations
uvicorn src.api.main:app --reload --port 8000
```

`src.api.migrations` applies the versioned SQL files in `migrations/` in order and installs the append-only audit trigger as reserved version `0002_audit_append_only`. It does not use SQLAlchemy `create_all`. Current migrations are `0001_initial` through `0013_conversation_lifecycle` (`0002_audit_append_only` is installed in code).

Set separate strong values for `REMY_OWNER_TOKEN`, `REMY_PUBLIC_TOKEN`, and any entries in `REMY_TRUSTED_TOKENS_JSON` in `.env`. The owner token maps to `REMY_OWNER_SUBJECT_ID`; trusted tokens map only to a subject ID. Rank-1 capabilities are granted separately through the owner administration API as scoped, revocable trust grants. Rank-2 public users receive public chat only.

For the web app, install dependencies and start the Next.js development server:

```bash
npm install
npm run dev:web
```

Web checks:

```bash
npm test
npm run check
npm run build
```

The visible assistant is called "the agent" by default. Provider status is shown honestly, and failures are never replaced with fabricated assistant replies, charts, or images.

## Providers and artifacts

- Chat requires `PROVIDER_API_KEY` and `PROVIDER_MODEL` (with `OMNIROUTE_BASE_URL` or `DIRECT_BASE_URL`). Without them, chat streams return an explicit `provider_not_configured` failure and no assistant output.
- Image generation requires server-side `IMAGE_PROVIDER_API_KEY` and `IMAGE_PROVIDER_MODEL`. Optional settings are `IMAGE_PROVIDER_BASE_URL` and `IMAGE_PROVIDER_TIMEOUT_SECONDS`. Keys stay on the server and are never returned to the browser.
- Ready images are written under `ARTIFACT_STORAGE_DIR` (default `.remy-artifacts`) in person/conversation scopes. If the image provider is not configured, the artifact is stored as failed with `provider_not_configured` and no image file or content URL.

## Local tests

Tests use a temporary SQLite database and apply the same versioned SQL migrations as production. Live PostgreSQL validation is not covered by these tests; SQL dialect-shape tests exist, but run the migrations against an isolated PostgreSQL instance before production use.

```bash
PYTHONPATH=. .venv/bin/python -m pytest -q
.venv/bin/ruff check src tests
```

The backend suite covers approvals and exact actions, memory records and lifecycle, bounded pruning, conversation sharing, artifacts and charts, image provider failure honesty, typed SSE, authorization, migrations, and API error redaction.

## Hermes runtime checks

Hermes uses top-level packages under `src/core/`, so its checks require `PYTHONPATH=src/core` and an environment with Hermes imports installed (for example an ignored `.venv-hermes314`). From the repository root:

```bash
python3 -m compileall -q src/core
PYTHONPATH=src/core .venv-hermes314/bin/python - <<'PY'
modules = [
    "hermes_constants", "run_agent", "agent", "tools", "gateway",
    "persistence", "hermes_cli", "hermes_platform", "hermes_secret_port",
    "pm", "tui_gateway", "terminal_backends.docker",
]
for module in modules:
    __import__(module)
print("import closure: passed")
PY
PYTHONPATH=src/core .venv-hermes314/bin/hermes --help
```

The Hermes gateway smoke test uses a temporary `HERMES_HOME`/`HOME`, a temporary strong `API_SERVER_KEY`, gateway listener `127.0.0.1:18778`, API server `127.0.0.1:18779`, and `gateway run --force --no-supervise`. Verify authenticated health and the honest no-provider chat failure, then clean up processes and ports.

See `docs/HANDOFF.md` for the full requirement classification, validation results, and known limitations.
