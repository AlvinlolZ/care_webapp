#!/usr/bin/env bash
# Deploys the code in this folder (committed or not) to the EC2 server.
# Keeps the database, the server's .env and the HTTPS certificate.
# Changes to sql/part2_app.sql are NOT applied: it only runs on a new database.
set -euo pipefail
cd "$(dirname "$0")"
# CARE_EC2_IP comes from the environment, or else from .env
IP="${CARE_EC2_IP:-$(sed -n 's/^CARE_EC2_IP=//p' .env 2>/dev/null | tail -1 | tr -d "\"' \r")}"
[ -n "$IP" ] || { echo "Set CARE_EC2_IP in .env (the EC2 server's public IP)" >&2; exit 1; }
SSH=(ssh -i "$HOME/.ssh/care-webapp-ec2" -o ConnectTimeout=10 "ec2-user@$IP")

echo "1/3 Copying code"
COPYFILE_DISABLE=1 tar --no-xattrs --exclude __pycache__ --exclude .DS_Store -czf - \
  Dockerfile .dockerignore docker-compose.yml docker-compose.ec2.yml requirements.txt app sql deploy |
  "${SSH[@]}" 'tar -xzf - -C care_webapp && cd care_webapp && chmod -R a+rX app sql deploy'

echo "2/3 Building and restarting"
"${SSH[@]}" 'set -e; cd care_webapp
  docker build -q -t care-webapp .
  docker compose up -d --no-build
  docker compose restart nginx   # picks up deploy/nginx.conf changes
  docker image prune -f >/dev/null'

echo "3/3 Checking the site"
for _ in $(seq 30); do
  if curl -fsS -m 5 -o /dev/null "https://$IP/login" 2>/dev/null; then
    echo "Live: https://$IP"
    exit 0
  fi
  sleep 2
done
echo "The site is not responding. Recent app logs:" >&2
"${SSH[@]}" 'cd care_webapp && docker compose logs app --tail 30' >&2
exit 1
