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

echo "==> Clinic API     http://localhost:8000  (docs at /docs)"
uvicorn clinic_api.main:app --port 8000 --log-level warning &
pids+=($!)

for _ in $(seq 1 40); do
  curl -fs http://localhost:8000/health >/dev/null 2>&1 && break
  sleep 0.5
done

echo "==> Voice agent    (LiveKit worker)"
python -m voice_agent dev &
pids+=($!)

echo "==> Web app        http://localhost:3000"
(cd frontend && npm run dev --silent) &
pids+=($!)

wait
