"""Copy the keys from your .env into GitHub Actions secrets, so the Deploy workflow
can pass them to the server. Needs the GitHub CLI, signed in (`gh auth login`).

    python scripts/github_secrets.py

Only the names below are copied; values are sent to GitHub over stdin and never
printed. If DASHBOARD_TOKEN is empty a new one is generated and shown once, so you
can give it to the judges for the dashboard.
"""

from __future__ import annotations

import secrets
import shutil
import subprocess
import sys
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
NAMES = [
    "LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "DEEPGRAM_API_KEY", "GROQ_API_KEY",
    "CARTESIA_API_KEY", "CARTESIA_VOICE_ID", "CARTESIA_VOICE_ID_HI", "ELEVEN_API_KEY",
    "AGENT_API_KEY", "DATA_ENCRYPTION_SECRET", "DASHBOARD_TOKEN",
]
DEV_DEFAULTS = {"dev-agent-key-change-me", "dev-data-secret-change-me"}


def main() -> int:
    if not shutil.which("gh"):
        print("Install the GitHub CLI first: https://cli.github.com, then run: gh auth login")
        return 1
    env = dotenv_values(ROOT / ".env")
    new_token = None
    for name in NAMES:
        value = (env.get(name) or "").strip()
        if name == "DASHBOARD_TOKEN" and not value:
            value = new_token = secrets.token_urlsafe(24)
        if name in {"AGENT_API_KEY", "DATA_ENCRYPTION_SECRET"} and (not value or value in DEV_DEFAULTS):
            value = secrets.token_urlsafe(32)  # the deployed server gets its own strong secret
        if not value:
            print(f"  skip  {name} (empty in .env)")
            continue
        r = subprocess.run(["gh", "secret", "set", name], input=value, text=True, capture_output=True, cwd=ROOT)
        print(f"  {'ok  ' if r.returncode == 0 else 'FAIL'}  {name}" + ("" if r.returncode == 0 else f": {r.stderr.strip()}"))
        if r.returncode != 0:
            return 1
    if new_token:
        print(f"\nDashboard token for the deployed site (share it with the judges): {new_token}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
