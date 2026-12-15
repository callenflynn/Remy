# Remy platform source

This directory is the first application slice described in the `Remy design` document. It is separate from `website/`, which remains the static landing page.

## Shape

- `api/`: FastAPI application, async SSE chat route, settings, database session, and persistence models.
- `gateway/`: OpenAI-compatible provider boundary for OmniRoute or a direct endpoint.
- `memory/`: persistence boundary for conversations and messages. Retrieval and pruning are intentionally not implemented yet.
- `worker/`: Celery application for bounded background tasks.
- `runtime/`: explicit interface for an authorized VM bridge. No host execution is hidden here.
- `connectors/`: connector interfaces for Discord and Telegram. Credentials and event loops are not wired yet.
- `web/`: Next.js App Router chat shell with multiple local sessions and SSE consumption.

## Local start

```bash
cp .env.example .env
docker compose up -d
python -m venv .venv
.venv/bin/pip install -e '.[dev]'
uvicorn src.api.main:app --reload --port 8000
```

In another shell, install the web dependencies and start the chat shell:

```bash
npm install
npm run dev:web
```

The API deliberately reports a provider configuration error until `PROVIDER_API_KEY` and `PROVIDER_MODEL` are set. That is an honest empty state, not a fake assistant response.
