# Remy platform source

This directory is the first application slice described in the `Remy design` document. It is separate from `website/`, which remains the static landing page.

## Shape

- `api/`: FastAPI application, authenticated SSE chat route, identity and trust-policy enforcement, owner administration routes, persistent approvals with exact action/resource/parameter binding, expiry, audited decisions and atomic single-use consumption, `POST /v1/actions/authorize`, settings, database session, migration runner, and persistence models.
- `gateway/`: OpenAI-compatible provider boundary for OmniRoute or a direct endpoint.
- `memory/`: authorized persistence and retrieval boundary for conversations and messages, including scoped grants, provenance, correction/deletion/archive/restore, and explicit owner-bound conversation sharing. Archived messages are hidden by default on list, search, summary, and export; `include_archived=true` is available on list, search, and export after normal authorization. Shares are created by the conversation owner for the active owner, do not expire automatically, and end immediately on share revocation, creator demotion, or creator revocation.
- `worker/`: Celery application for bounded background tasks.
- `runtime/`: explicit interface for an authorized VM bridge. No host execution is hidden here, and no executor is wired yet.
- `connectors/`: connector interfaces for Discord and Telegram. Credentials, authorization wiring, and event loops are not wired yet.
- `web/`: Next.js App Router chat shell with multiple local sessions and SSE consumption.

## Local start

```bash
cp .env.example .env
docker compose up -d
python -m venv .venv
.venv/bin/pip install -e '.[dev]'
PYTHONPATH=. .venv/bin/python -m src.api.migrations
uvicorn src.api.main:app --reload --port 8000
```

`src.api.migrations` applies the versioned SQL files in `migrations/` and creates
the configured owner and public `Person` rows when they do not exist. It does not
use SQLAlchemy `create_all`.

Set separate strong values for `REMY_OWNER_TOKEN`, `REMY_PUBLIC_TOKEN`, and any
entries in `REMY_TRUSTED_TOKENS_JSON` in `.env`. The owner token maps to
`REMY_OWNER_SUBJECT_ID`; trusted tokens map only to a subject ID. Rank-1
capabilities are granted separately through the owner administration API as
scoped, revocable trust grants.

In another shell, install the web dependencies and start the chat shell:

```bash
npm install
npm run dev:web
```

The API deliberately reports a provider configuration error until `PROVIDER_API_KEY` and `PROVIDER_MODEL` are set. That is an honest empty state, not a fake assistant response.

## Local tests

Tests use a temporary SQLite database and apply the same versioned SQL migrations
as production.

```bash
PYTHONPATH=. .venv/bin/python -m pytest -q
.venv/bin/ruff check src tests
```
