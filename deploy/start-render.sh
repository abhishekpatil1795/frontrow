#!/usr/bin/env bash
set -euo pipefail

: "${DATABASE_URL:?Set DATABASE_URL to the Neon direct TLS connection string}"
: "${JWT_SECRET:?Set JWT_SECRET}"
: "${WEBHOOK_SECRET:?Set WEBHOOK_SECRET}"
: "${PROVIDER_TOKEN:?Set PROVIDER_TOKEN}"
: "${ADMIN_PASSWORD:?Set ADMIN_PASSWORD}"

port=${PORT:-10000}
mock_port=${MOCK_PROVIDER_PORT:-3101}
export PROVIDER_URL="http://127.0.0.1:${mock_port}"
export CALLBACK_URL="http://127.0.0.1:${port}/webhooks/payment"
export PROVIDER_USE_POSTGRES=${PROVIDER_USE_POSTGRES:-true}
export SEED_DEMO_ACCOUNT=${SEED_DEMO_ACCOUNT:-false}

alembic upgrade head
python -m booking.seed

uvicorn booking.mock_provider:app --host 127.0.0.1 --port "$mock_port" &
mock_pid=$!
uvicorn booking.api:app --host 0.0.0.0 --port "$port" --backlog 2048 &
api_pid=$!
python -m booking.worker &
worker_pid=$!

shutdown() {
    kill "$mock_pid" "$api_pid" "$worker_pid" 2>/dev/null || true
    wait || true
}
trap shutdown EXIT
trap 'exit 0' TERM INT

# Let the platform replace the instance if any required process exits.
wait -n "$mock_pid" "$api_pid" "$worker_pid" || true
exit 1
