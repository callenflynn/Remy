# Remy platform source

This directory contains the Remy application code. It is separate from `website/`, which remains the preserved Astro landing page.

## Shape

- `api/`: FastAPI application, password login and HttpOnly cookie sessions, legacy bearer tokens for API clients/tests, identity and trust-policy enforcement, owner administration routes, persistent approvals with exact action/resource/parameter binding, expiry, audited decisions and atomic single-use consumption, a narrow action registry at `POST /v1/actions/authorize`, cron job routes, settings, database session, migration runner, validated chart schemas, scoped artifacts, and persistence models.
- `gateway/`: Hermes agent gateway (`HermesGateway`) that runs the vendored `AIAgent` in a worker thread, streams text deltas and tool events over SSE, maps person capabilities to Hermes toolsets, and enforces a fail-closed pre-tool hook per turn. Also contains the server-side image provider boundary. Provider status never exposes credentials.
- `memory/`: conversation/message persistence, message lifecycle, explicit conversation sharing with optional expiry, durable SQL memory records and the memory agent, and bounded memory pruning.
- `worker/`: Celery application with a health-check task and the `remy.cron_tick` beat task. Cron jobs are owner-only, stored in PostgreSQL, and executed through `HermesGateway.run_once`.
- `runtime/`: `VmBridge` protocol and `IncusVmBridge`, which runs `incus exec <instance> -- sh -lc <command>` against a pre-provisioned instance. It never creates or deletes instances.
- `connectors/`: Discord and Telegram REST delivery using server-side bot tokens, plus connector status for `/v1/me`. Connector metadata is never identity proof.
- `web/`: Next.js App Router web application with username/password sign-in, isolated conversation sessions, streaming, cancellation/retry, safe Markdown and code copy, approvals, memory, artifact panels, controlled SVG charts with table fallback, settings, theme switching, and responsive navigation. The UI uses custom CSS in `src/web/app/globals.css`; Tailwind is not used.
- `core/`: vendored Hermes runtime, stripped of `acp_adapter`, `bots`, `speech`, `optional-skills`, `locales`, `plugin-catalog`, and `scripts`. `src/core/SOUL.md` carries the Remy identity and `src/core/UPSTREAM.md` lists local modifications. Preserve `src/core/LICENSE`, `src/core/UPSTREAM.md`, and `NOTICE`.

## Local setup

See the root [README quick start](../README.md). In short:

```bash
cp .env.example .env
docker compose up -d
python3 -m venv .venv
.venv/bin/pip install -e '.[dev,hermes]'
PYTHONPATH=. .venv/bin/python -m src.api.migrations
PYTHONPATH=. .venv/bin/uvicorn src.api.main:app --reload --port 8000
PYTHONPATH=. .venv/bin/celery -A src.worker.celery_app:celery_app worker -B --loglevel=INFO
npm ci
npm run dev:web
```

`src.api.migrations` applies the versioned SQL files in `migrations/` in order and installs the append-only audit trigger as reserved version `0002_audit_append_only`. It does not use SQLAlchemy `create_all`. Current migrations are `0001_initial` through `0015_cron_jobs` (`0002_audit_append_only` is installed in code). The migration command also bootstraps the configured owner login when `REMY_OWNER_PASSWORD` is set and no credential exists yet.

## Authentication and identity

- `POST /v1/auth/login` verifies a per-person scrypt password credential and sets an opaque `HttpOnly`, `SameSite=Lax` session cookie. Only SHA-256 session token hashes are stored in PostgreSQL.
- `POST /v1/auth/logout` revokes the current session. The owner can set or replace a person's credential with `PUT /v1/people/{person_id}/credentials`; replacing a credential revokes that person's sessions.
- `REMY_OWNER_USERNAME` and `REMY_OWNER_PASSWORD` bootstrap the owner credential during migrations. They never overwrite an existing credential.
- Legacy `REMY_OWNER_TOKEN`, `REMY_PUBLIC_TOKEN`, and `REMY_TRUSTED_TOKENS_JSON` bearer tokens remain supported for API clients and tests. Rank-1 capabilities are granted separately through the owner administration API as scoped, revocable trust grants. Rank-2 public users receive public chat only.
- Missing or invalid credential/session storage fails closed.

## Providers, Hermes, and artifacts

- Chat requires `PROVIDER_API_KEY` and `PROVIDER_MODEL` (with `OMNIROUTE_BASE_URL` or `DIRECT_BASE_URL`). Without them, chat streams return an explicit `provider_not_configured` failure and no assistant output. With `HERMES_ENABLED=true`, chat runs through Hermes with tools limited by the authenticated person's capabilities.
- Image generation requires server-side `IMAGE_PROVIDER_API_KEY` and `IMAGE_PROVIDER_MODEL`. Optional settings are `IMAGE_PROVIDER_BASE_URL` and `IMAGE_PROVIDER_TIMEOUT_SECONDS`. Keys stay on the server and are never returned to the browser.
- Ready images are written under `ARTIFACT_STORAGE_DIR` (default `.remy-artifacts`) in person/conversation scopes. If the image provider is not configured, the artifact is stored as failed with `provider_not_configured` and no image file or content URL.
- Cron jobs require the owner-only `cron` capability and are executed by the Celery beat task `remy.cron_tick` at `CRON_POLL_INTERVAL_SECONDS`.
- Discord and Telegram delivery require `DISCORD_BOT_TOKEN` and `TELEGRAM_BOT_TOKEN`. Connector status is reported in `/v1/me` and `/v1/providers/status` without exposing tokens.
- VM execution requires `INCUS_INSTANCE` and an installed `incus` binary. Authorization and approval are enforced by the caller before execution.

## Tests

Backend tests use a temporary SQLite database by default and apply the same versioned SQL migrations as production. Setting `REMY_TEST_DATABASE_URL` runs the same suite against PostgreSQL (the suite drops and recreates the `public` schema). CI runs both SQLite and PostgreSQL against a PostgreSQL 16 service.

```bash
PYTHONPATH=. .venv/bin/python -m pytest -q
REMY_TEST_DATABASE_URL='postgresql+psycopg://app:app_local_dev@localhost:5432/remy' \
  PYTHONPATH=. .venv/bin/python -m pytest -q
.venv/bin/ruff check src tests
```

The backend suite covers approvals and exact actions, memory records and lifecycle, bounded pruning, conversation sharing, artifacts and charts, image provider failure honesty, typed SSE, authorization, password login/sessions, Hermes gateway streaming and tool policy, cron jobs, connectors, VM bridge, migrations, and API error redaction.

Web checks:

```bash
npm test
npm run check
npm run build
```

## Hermes runtime checks

Hermes uses top-level packages under `src/core/`, so its checks require `PYTHONPATH=src/core` and the `hermes` extra installed (`pip install -e '.[dev,hermes]'`). From the repository root:

```bash
python3 -m compileall -q src/core
PYTHONPATH=src/core .venv/bin/python - <<'PY'
modules = [
    "hermes_constants", "run_agent", "agent", "tools", "gateway",
    "persistence", "hermes_cli", "hermes_platform", "hermes_secret_port",
    "pm", "tui_gateway", "terminal_backends.docker",
]
for module in modules:
    __import__(module)
print("import closure: passed")
PY
```

Live external provider, connector, and Incus calls are not covered by automated tests. Configure the corresponding environment variables and verify them in your deployment.
