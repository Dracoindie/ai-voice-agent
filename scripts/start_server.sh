#!/usr/bin/env bash
# Production entry point for the container: the clinic API on $PORT and the
# LiveKit voice agent next to it. If the agent stops (bad key, network blip) it is
# restarted, and the API keeps serving the dashboard meanwhile.
set -uo pipefail
cd "$(dirname "$0")/.."
PORT="${PORT:-7860}"
export API_BASE_URL="${API_BASE_URL:-http://127.0.0.1:${PORT}}"
export DATABASE_PATH="${DATABASE_PATH:-$PWD/data/clinic.db}"
mkdir -p "$(dirname "$DATABASE_PATH")"

uvicorn clinic_api.main:app --host 0.0.0.0 --port "$PORT" --log-level warning --proxy-headers --forwarded-allow-ips '*' &
API_PID=$!

for _ in $(seq 1 60); do
  curl -fs "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1 && break
  sleep 0.5
done
echo "clinic API up on port ${PORT}"

(
  delay=5
  while kill -0 "$API_PID" 2>/dev/null; do
    if [ -z "${LIVEKIT_URL:-}" ]; then
      echo "LIVEKIT_URL is not set: voice agent not started (add the keys as secrets)"; sleep 300; continue
    fi
    echo "starting voice agent"
    python -m voice_agent start
    echo "voice agent exited; restarting in ${delay}s"
    sleep "$delay"
    delay=$(( delay < 60 ? delay * 2 : 60 ))
  done
) &

wait "$API_PID"
