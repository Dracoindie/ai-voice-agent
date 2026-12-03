"""Deploy the clinic API + voice agent to a Hugging Face Space (Docker).

Run by .github/workflows/deploy.yml on every push to main. It can also be run by
hand with the same environment variables (HF_TOKEN, HF_SPACE and the keys).

1. creates the Space if it doesn't exist (Docker, public)
2. copies the keys to the Space's secrets, and the deploy settings to its variables
3. uploads the code (the Space then builds the Dockerfile and restarts)
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

from huggingface_hub import HfApi

ROOT = Path(__file__).resolve().parent.parent
SECRETS = [
    "LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "DEEPGRAM_API_KEY", "GROQ_API_KEY",
    "CARTESIA_API_KEY", "CARTESIA_VOICE_ID", "CARTESIA_VOICE_ID_HI", "ELEVEN_API_KEY",
    "AGENT_API_KEY", "DATA_ENCRYPTION_SECRET", "DASHBOARD_TOKEN",
]
REQUIRED = ["LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "DEEPGRAM_API_KEY", "GROQ_API_KEY",
            "CARTESIA_API_KEY", "AGENT_API_KEY", "DATA_ENCRYPTION_SECRET"]
# not needed on the server (the web app is on Vercel; docs and tests stay on GitHub)
IGNORE_DIRS = [".git", ".github", ".env", ".env.*", ".venv", "venv", "__pycache__", "*.pyc", "data", "*.db", "*.db-*",
               "frontend", "docs", "simulator", ".pytest_cache", "node_modules"]


def main() -> int:
    token, space = os.environ.get("HF_TOKEN", ""), os.environ.get("HF_SPACE", "")
    if not token or not space:
        print("HF_TOKEN and HF_SPACE are required")
        return 1
    missing = [k for k in REQUIRED if not os.environ.get(k)]
    if missing:
        print(f"warning: these keys are not set as GitHub secrets yet: {', '.join(missing)}")

    api = HfApi(token=token)
    api.create_repo(space, repo_type="space", space_sdk="docker", exist_ok=True, private=False)

    for key in SECRETS:
        value = os.environ.get(key, "")
        if value:
            api.add_space_secret(space, key, value)
    frontend = os.environ.get("FRONTEND_URL", "").rstrip("/")
    variables = {
        "SEED_DEMO_DATA": "true",
        "MAX_CALL_MINUTES": "5",
        "SESSION_RATE_LIMIT_PER_MIN": "6",
        "USE_MCP": "true",
        # the web app on Vercel (production and preview URLs) may call this API
        "FRONTEND_ORIGIN_REGEX": r"https://[a-z0-9-]+\.vercel\.app",
    }
    if frontend:
        variables["FRONTEND_ORIGINS"] = frontend
    for key, value in variables.items():
        api.add_space_variable(space, key, value)

    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "space"
        shutil.copytree(ROOT, stage, ignore=shutil.ignore_patterns(*IGNORE_DIRS))
        # the Space needs its own README (front matter: Docker SDK, port 7860)
        shutil.copy(ROOT / "deploy" / "huggingface" / "README.md", stage / "README.md")
        for sub in ("tests",):  # keep only the regression files the improvement loop reads
            for f in (stage / sub).glob("*.py"):
                f.unlink()
        # one commit: stale files are removed and the new ones added, so the Space builds once
        api.upload_folder(
            repo_id=space, repo_type="space", folder_path=str(stage),
            delete_patterns=["*.py", "**/*.py", "*.md", "**/*.md", "*.json", "**/*.json", "*.sh", "**/*.sh"],
            commit_message=f"Deploy {os.environ.get('GITHUB_SHA', 'local')[:7]} from GitHub",
        )
    host = space.replace("/", "-").replace("_", "-").lower()
    print(f"deployed: https://huggingface.co/spaces/{space}  API: https://{host}.hf.space")
    return 0


if __name__ == "__main__":
    sys.exit(main())
