#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

if [[ ! -d .venv ]]; then
  python3 -m venv .venv
fi
# Install the editable backend and local runtime extras when this checkout is new.
if ! .venv/bin/python -c 'import fastapi, aiosqlite' >/dev/null 2>&1; then
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/pip install -e '.[dev,hermes]'
fi

if [[ ! -f .env ]]; then
  cp .env.example .env
  chmod 600 .env
fi

# Older Remy checkouts used the bundled Docker PostgreSQL URL. Switch only
# that exact default; an intentionally customized database URL is preserved.
if grep -qx 'DATABASE_URL=postgresql+psycopg://app:app_local_dev@localhost:5432/remy' .env; then
  sed -i 's#^DATABASE_URL=.*#DATABASE_URL=sqlite+aiosqlite:///./remy.db#' .env
  chmod 600 .env
  echo "Updated the legacy PostgreSQL default to local SQLite."
fi

if grep -qx 'CORS_ORIGINS=http://localhost:3000' .env; then
  sed -i 's#^CORS_ORIGINS=.*#CORS_ORIGINS=http://localhost:3000,http://127.0.0.1:3000#' .env
  chmod 600 .env
  echo "Updated local CORS origins for localhost and 127.0.0.1."
fi

# Older standalone checkouts used the generic name "the agent". Migrate only
# that exact old default; an intentionally customized agent name is preserved.
if grep -Eq '^REMY_AGENT_NAME=("the agent"|the agent)$' .env; then
  sed -i 's#^REMY_AGENT_NAME=.*#REMY_AGENT_NAME="Remy"#' .env
  chmod 600 .env
  echo "Updated the legacy agent name to Remy."
fi

set -a
# shellcheck disable=SC1091
source .env
set +a

.venv/bin/python -m src.api.migrations

if [[ ! -d node_modules ]]; then
  npm ci
fi

cleanup() {
  local code=$?
  trap - EXIT INT TERM
  [[ -n "${WEB_PID:-}" ]] && kill "$WEB_PID" 2>/dev/null || true
  [[ -n "${API_PID:-}" ]] && kill "$API_PID" 2>/dev/null || true
  wait 2>/dev/null || true
  exit "$code"
}
trap cleanup EXIT INT TERM

API_HOST="${REMY_API_HOST:-127.0.0.1}"
API_PORT="${REMY_API_PORT:-8000}"

# Refuse to bind to a network-facing host unless network exposure is explicitly
# enabled and a setup token is configured. This prevents an arbitrary network
# user from claiming the owner account during first-run setup.
if [[ "$API_HOST" != "127.0.0.1" && "$API_HOST" != "localhost" ]]; then
  if [[ "${REMY_NETWORK_EXPOSURE:-false}" != "true" ]]; then
    echo "Refusing to bind API to $API_HOST: REMY_NETWORK_EXPOSURE must be true for network exposure." >&2
    exit 1
  fi
  if [[ -z "${REMY_SETUP_TOKEN:-}" ]]; then
    echo "Refusing to bind API to $API_HOST: REMY_SETUP_TOKEN is required for network exposure." >&2
    exit 1
  fi
fi

.venv/bin/uvicorn src.api.main:app --host "$API_HOST" --port "$API_PORT" &
API_PID=$!

for _ in {1..60}; do
  if curl -fsS "http://127.0.0.1:${API_PORT}/health" >/dev/null 2>&1; then
    break
  fi
  if ! kill -0 "$API_PID" 2>/dev/null; then
    echo "API failed to start" >&2
    exit 1
  fi
  sleep 0.5
done
if ! curl -fsS "http://127.0.0.1:${API_PORT}/health" >/dev/null 2>&1; then
  echo "API did not become healthy at http://127.0.0.1:${API_PORT}/health" >&2
  exit 1
fi

npm run dev:web -- --hostname "${REMY_WEB_HOST:-0.0.0.0}" --port "${REMY_WEB_PORT:-3000}" &
WEB_PID=$!

echo "Remy is running at http://localhost:3000"
echo "Press Ctrl-C to stop the API and web UI."
wait "$WEB_PID"
