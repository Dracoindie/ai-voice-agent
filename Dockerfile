# Clinic API + voice agent in one container (the web app runs on Vercel).
# Built and run by Hugging Face Spaces from .github/workflows/deploy.yml; the same
# image runs on Render, Railway or any Docker host. Keys come from the host's
# secret settings as environment variables, never from the image.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    PORT=7860 HOME=/home/user

RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 1000 user

WORKDIR /home/user/app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY --chown=user . .
# WORKDIR is created by root: let the app user write the database and learned KB entries
RUN mkdir -p data && chown user:user . data
USER user
# VAD and turn-detector model files, so calls don't download them at start
RUN python -m voice_agent download-files || echo "model download skipped"

EXPOSE 7860
CMD ["bash", "scripts/start_server.sh"]
