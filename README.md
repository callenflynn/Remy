<p align="center">
  <img
    src="assets/Remy-dark-mode.svg#gh-dark-mode-only"
    alt="Remy"
    width="250"
  />
  <img
    src="assets/Remy-light-mode.svg#gh-light-mode-only"
    alt="Remy"
    width="250"
  />
</p>

a better assistant

## Quick start

Prerequisites: Python 3.11+ (3.12 recommended), Node.js 22, Docker with Compose, and Redis/PostgreSQL from the bundled Compose file.

1. Create your local environment file and set secrets:

   ```bash
   cp .env.example .env
   ```

   Edit `.env` and set at least:

   - `REMY_OWNER_USERNAME` and a strong `REMY_OWNER_PASSWORD` (used to bootstrap the owner login on the first migration run)
   - `PROVIDER_API_KEY` and `PROVIDER_MODEL` (plus `DIRECT_BASE_URL` or `OMNIROUTE_BASE_URL`) for chat
   - Optional: `IMAGE_PROVIDER_API_KEY`/`IMAGE_PROVIDER_MODEL`, `DISCORD_BOT_TOKEN`, `TELEGRAM_BOT_TOKEN`, `INCUS_INSTANCE`
   - Set `REMY_COOKIE_SECURE=true` when serving over HTTPS

2. Start PostgreSQL and Redis:

   ```bash
   docker compose up -d
   ```

   If you reused a local PostgreSQL volume created with an older database user, remove it first with `docker compose down -v` and start again.

3. Install Python dependencies, run migrations, and start the API:

   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -e '.[dev,hermes]'
   PYTHONPATH=. .venv/bin/python -m src.api.migrations
   PYTHONPATH=. .venv/bin/uvicorn src.api.main:app --reload --port 8000
   ```

4. In a second terminal, start the Celery worker with beat for scheduled cron jobs:

   ```bash
   PYTHONPATH=. .venv/bin/celery -A src.worker.celery_app:celery_app worker -B --loglevel=INFO
   ```

5. In a third terminal, install and start the web app:

   ```bash
   npm ci
   npm run dev:web
   ```

Open <http://localhost:3000> and sign in with the owner username and password from `.env`. The owner login is created only when no credential exists yet; change it later through `PUT /v1/people/{person_id}/credentials` as the owner.

## Tests

Backend tests use SQLite by default. To run them against PostgreSQL, set `REMY_TEST_DATABASE_URL` to a disposable database (the suite resets its `public` schema):

```bash
PYTHONPATH=. .venv/bin/python -m pytest -q
REMY_TEST_DATABASE_URL='postgresql+psycopg://app:app_local_dev@localhost:5432/remy' \
  PYTHONPATH=. .venv/bin/python -m pytest -q
.venv/bin/ruff check src tests
```

Web checks:

```bash
npm test
npm run check
npm run build
```

CI runs the backend suite on SQLite and PostgreSQL, lint, Hermes compile/import checks, and the web tests, type-check, and build.

## Architecture notes

- Chat runs through the vendored Hermes agent runtime in `src/core/`, restricted by per-person capabilities and a fail-closed pre-tool policy hook.
- Authentication uses per-person password credentials and opaque HttpOnly session cookies; legacy bearer tokens remain for API clients and tests.
- Scheduled jobs are stored in PostgreSQL and executed by the Celery beat task through Hermes.
- VM execution uses an Incus bridge against a pre-provisioned instance; it never creates or deletes instances.
- Discord and Telegram connectors send messages through server-side REST APIs with server-held tokens.
- Live external provider, connector, and Incus calls are not exercised by the automated tests; configure credentials and verify them in your deployment.

See [src/README.md](src/README.md) for module details and operational constraints.

## Acknowledgments

This project originated as a fork of Hermes Agent by Nous Research.

All original copyright notices and applicable license terms are retained.
