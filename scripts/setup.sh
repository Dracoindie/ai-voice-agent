#!/usr/bin/env bash
# One-time setup for macOS / Linux: Python venv, dependencies, model files, frontend packages, .env.
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PYTHON:-python3}"
"$PY" -c 'import sys; v=sys.version_info; assert (3,10)<=v[:2]<=(3,13), f"Python 3.10-3.13 required, found {v.major}.{v.minor}"'
command -v node >/dev/null || { echo "Node.js 20+ is required: https://nodejs.org"; exit 1; }

echo "==> Python virtual environment (.venv)"
[ -d .venv ] || "$PY" -m venv .venv
# shellcheck disable=SC1091
. .venv/bin/activate
python -m pip install --upgrade pip >/dev/null
pip install -r requirements-dev.txt

echo "==> Downloading voice models (VAD, turn detector)"
python -m livekit.agents download-files || echo "   (model download failed; they will download on first call)"

echo "==> Frontend packages"
(cd frontend && npm install --no-audit --no-fund)

if [ ! -f .env ]; then
  echo "==> Creating .env with fresh random secrets"
  python - <<'PY'
import secrets, pathlib
text = pathlib.Path(".env.example").read_text()
text = text.replace("AGENT_API_KEY=dev-agent-key-change-me", "AGENT_API_KEY=" + secrets.token_urlsafe(32))
text = text.replace("DATA_ENCRYPTION_SECRET=dev-data-secret-change-me", "DATA_ENCRYPTION_SECRET=" + secrets.token_urlsafe(32))
pathlib.Path(".env").write_text(text)
PY
fi

echo
echo "Setup done. Next:"
echo "  1. Put your keys in .env (see README, 'Get your free keys')"
echo "  2. .venv/bin/python scripts/check_keys.py"
echo "  3. ./scripts/dev.sh   then open http://localhost:3000"
