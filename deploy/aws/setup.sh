#!/usr/bin/env bash
# One-command server setup for the clinic API + voice agent on an Ubuntu EC2 instance
# (or any Ubuntu VM). Safe to run again: it updates the code, rebuilds and restarts.
#
#   scp -i key.pem .env ubuntu@<ip>:~/asha.env
#   ssh -i key.pem ubuntu@<ip> 'bash -s' < deploy/aws/setup.sh
#
# Result: the container on 127.0.0.1:7860 (restart always), Caddy in front with a free
# Let's Encrypt certificate for <public-ip>.sslip.io (or $DOMAIN), 2 GB swap.
set -euo pipefail

REPO="${REPO:-https://github.com/Dracoindie/ai-voice-agent.git}"
APP_DIR="$HOME/ai-voice-agent"
ENV_FILE="$HOME/asha.env"
IMAGE=asha-clinic
NAME=asha

[ -f "$ENV_FILE" ] || { echo "Copy your .env to $ENV_FILE first (scp)."; exit 1; }
chmod 600 "$ENV_FILE"

if [ -z "${DOMAIN:-}" ]; then
  TOKEN=$(curl -fsS -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 60" || true)
  IP=$(curl -fsS -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/public-ipv4 || curl -fsS https://checkip.amazonaws.com)
  DOMAIN="$IP.sslip.io"
fi
echo "==> domain: $DOMAIN"

echo "==> swap (2 GB)"
if ! swapon --show | grep -q /swapfile; then
  sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
  sudo mkswap /swapfile >/dev/null && sudo swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

echo "==> Docker"
if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sudo sh
fi

echo "==> code"
if [ -d "$APP_DIR/.git" ]; then git -C "$APP_DIR" pull --ff-only; else git clone "$REPO" "$APP_DIR"; fi

echo "==> build"
sudo docker build -t "$IMAGE" "$APP_DIR"

echo "==> run"
sudo docker rm -f "$NAME" >/dev/null 2>&1 || true
# -e after --env-file wins: public-demo limits, and the agent talks to the API inside the container
sudo docker run -d --name "$NAME" --restart always \
  -p 127.0.0.1:7860:7860 \
  -v asha-data:/home/user/app/data \
  --env-file "$ENV_FILE" \
  -e API_BASE_URL=http://127.0.0.1:7860 \
  -e DATABASE_PATH=/home/user/app/data/clinic.db \
  -e SEED_DEMO_DATA=true -e USE_MCP=true \
  -e MAX_CALL_MINUTES=5 -e SESSION_RATE_LIMIT_PER_MIN=6 \
  -e 'FRONTEND_ORIGIN_REGEX=https://[a-z0-9-]+\.vercel\.app' \
  ${FRONTEND_URL:+-e FRONTEND_ORIGINS=$FRONTEND_URL} \
  "$IMAGE"

echo "==> Caddy (HTTPS)"
if ! command -v caddy >/dev/null; then
  sudo apt-get install -y -q debian-keyring debian-archive-keyring apt-transport-https curl gpg
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | sudo gpg --batch --yes --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt | sudo tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
  sudo apt-get update -q && sudo apt-get install -y -q caddy
fi
sudo tee /etc/caddy/Caddyfile >/dev/null <<EOF
$DOMAIN {
	encode gzip
	reverse_proxy 127.0.0.1:7860
}
EOF
sudo systemctl reload caddy || sudo systemctl restart caddy

echo "==> waiting for https://$DOMAIN/health"
for _ in $(seq 1 60); do
  curl -fsS "https://$DOMAIN/health" && { echo; echo "OK: https://$DOMAIN"; exit 0; }
  sleep 5
done
echo "Not answering yet: check the security group allows ports 80 and 443, and 'sudo docker logs $NAME'."
exit 1
