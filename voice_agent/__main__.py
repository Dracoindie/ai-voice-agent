"""Run the voice agent.

    python -m voice_agent dev        # development mode, auto-reload
    python -m voice_agent start      # production mode
    python -m voice_agent console    # talk to it in your terminal (mic + speakers)
"""

from livekit.agents import cli

from shared.pii import install_log_redaction
from voice_agent.worker import server


def main() -> None:
    install_log_redaction()
    cli.run_app(server)


if __name__ == "__main__":
    main()
