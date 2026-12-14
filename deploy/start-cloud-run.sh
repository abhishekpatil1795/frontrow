#!/usr/bin/env bash
set -euo pipefail

export APP_ENV=${APP_ENV:-production}
export PROVIDER_USE_POSTGRES=true
export PROVIDER_POLL_SECONDS=${PROVIDER_POLL_SECONDS:-1}
export SEED_DEMO_ACCOUNT=false
: "${DATABASE_URL:?Set the Supabase PostgreSQL session pooler URI}"

case "${1:-web}" in
    migrate)
        python -m booking.cloud_bootstrap
        alembic upgrade head
        python -m booking.seed
        python -c 'from booking.catalog import ensure_schedule; ensure_schedule()'
        exit 0
        ;;
    web) target=booking.api:app ;;
    maintenance) target=booking.maintenance:app ;;
    *) echo "Expected web, maintenance, or migrate" >&2; exit 2 ;;
esac

python -c 'from booking.config import validate_secrets; validate_secrets()'
port=${PORT:-8080}
export PROVIDER_URL=http://127.0.0.1:3101
export CALLBACK_URL="${PUBLIC_API_URL:-http://127.0.0.1:${port}}/webhooks/payment"

uvicorn booking.mock_provider:app --host 127.0.0.1 --port 3101 &
provider_pid=$!
uvicorn "$target" --host 0.0.0.0 --port "$port" --no-proxy-headers --no-access-log &
api_pid=$!
shutdown() {
    kill "$provider_pid" "$api_pid" 2>/dev/null || true
    wait || true
}
trap shutdown EXIT
trap 'exit 0' TERM INT
wait -n "$provider_pid" "$api_pid" || true
exit 1
