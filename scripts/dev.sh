#!/usr/bin/env bash
# Starts the clinic API, the voice agent and the web app together. Ctrl+C stops all three.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .env ] || { echo "No .env found. Run ./scripts/setup.sh first."; exit 1; }
# shellcheck disable=SC1091
. .venv/bin/activate

pids=()
cleanup() { echo; echo "Stopping..."; kill "${pids[@]}" 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT INT TERM

# The API port comes from API_BASE_URL in .env (default http://localhost:8000),
# and the web app is pointed at the same URL.
API_URL=$(python -c "from shared.config import get_settings; print(get_settings().api_base_url)" | tail -n 1)
API_PORT=$(python -c "import sys; from urllib.parse import urlparse; u = urlparse(sys.argv[1]); print(u.port or (443 if u.scheme == 'https' else 80))" "$API_URL")

echo "==> Clinic API     $API_URL  (docs at /docs)"
uvicorn clinic_api.main:app --port "$API_PORT" --log-level warning &
pids+=($!)

for _ in $(seq 1 40); do
  curl -fs "$API_URL/health" >/dev/null 2>&1 && break
  sleep 0.5
done

echo "==> Voice agent    (LiveKit worker)"
python -m voice_agent dev &
pids+=($!)

echo "==> Web app        http://localhost:3000"
(cd frontend && NEXT_PUBLIC_API_URL="$API_URL" npm run dev --silent) &
pids+=($!)

wait
