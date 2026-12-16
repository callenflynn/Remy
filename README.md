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

Prerequisites: Python 3.11+ (3.12 recommended), Node.js 22, and a network connection for the first dependency install. Docker, PostgreSQL, and Redis are not required for the local web application.

```bash
./run.sh
```

Open <http://localhost:3000>. On the first run, Remy shows onboarding where you choose the agent name, owner username, password, provider credentials, and an optional custom OpenAI-compatible endpoint. The setup is stored in the local `.env` file with restrictive permissions, and application data is stored in `remy.db`.

The launcher creates `.venv`, installs the backend extras, applies migrations, installs the web dependencies, waits for the API health endpoint, and starts the API and web UI. Press Ctrl-C to stop both processes. Redis and Celery remain optional for scheduled background jobs; they are not started by the standalone launcher.

To configure an existing installation manually, edit `.env` and set `PROVIDER_API_KEY`, `PROVIDER_MODEL`, and either `DIRECT_BASE_URL` or `OMNIROUTE_BASE_URL`.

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
