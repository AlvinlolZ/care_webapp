#!/usr/bin/env bash
# Deploys the code in this folder (committed or not) to the EC2 server.
# Keeps the database, the server's .env and the HTTPS certificate.
# Changes to sql/part2_app.sql are NOT applied: it only runs on a new database.
set -euo pipefail
cd "$(dirname "$0")"
# CARE_EC2_IP comes from the environment, or else from .env
IP="${CARE_EC2_IP:-}"
if [[ -z "$IP" && -f .env ]]; then
  IP=$(sed -n 's/^CARE_EC2_IP=//p' .env | tail -1 | tr -d "\"' \r")
fi
[ -n "$IP" ] || { echo "Set CARE_EC2_IP in .env (the EC2 server's public IP)" >&2; exit 1; }
[[ "$IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "Expected an IPv4 address" >&2; exit 1; }
key="${CARE_SSH_KEY_FILE:-$HOME/.ssh/care-webapp-ec2}"
[[ -s "$key" ]] || { echo "Missing EC2 SSH key" >&2; exit 1; }
SSH=(ssh -i "$key" -o IdentitiesOnly=yes -o ConnectTimeout=10)
if [[ -n "${CARE_KNOWN_HOSTS_FILE:-}" || "${CI:-}" == true || "${GITHUB_ACTIONS:-}" == true ]]; then
  [[ -s "${CARE_KNOWN_HOSTS_FILE:-}" ]] || { echo "Missing verified EC2 host key file" >&2; exit 1; }
  SSH+=(-o BatchMode=yes -o StrictHostKeyChecking=yes -o GlobalKnownHostsFile=/dev/null
        -o "UserKnownHostsFile=$CARE_KNOWN_HOSTS_FILE")
fi
SSH+=("ec2-user@$IP")

echo "1/3 Copying code"
COPYFILE_DISABLE=1 tar --no-xattrs --exclude __pycache__ --exclude .DS_Store -czf - \
  Dockerfile .dockerignore docker-compose.yml docker-compose.ec2.yml requirements.txt app sql deploy |
  "${SSH[@]}" 'set -eu
  cd care_webapp
  compose() { docker compose -f docker-compose.yml -f docker-compose.ec2.yml "$@"; }
  if [ ! -s .env ] || [ -z "$(compose ps --status running -q db </dev/null)" ]; then
    echo "Expected an existing CARE deployment with a running database" >&2
    exit 1
  fi

  # Build only the uploaded files. A removed Python module must not survive in the image.
  stage=$(mktemp -d .release.XXXXXXXX)
  trap "rm -rf -- \"$stage\"" EXIT
  tar -xzf - -C "$stage"
  chmod -R a+rX "$stage/app" "$stage/sql" "$stage/deploy"
  echo "2/3 Building and restarting"
  docker build -q -t care-webapp "$stage"
  cp -R "$stage/"* "$stage/.dockerignore" .
  compose up -d --no-deps --no-build app nginx
  compose restart --no-deps nginx'

echo "3/3 Checking the site"
for _ in $(seq 30); do
  if [[ "$(curl -fs -m 5 "https://$IP/health")" == ok ]] &&
     [[ "$(curl -fs -m 5 -o /dev/null -w "%{http_code}" "https://$IP/login")" == 200 ]]; then
    echo "Live: https://$IP"
    exit 0
  fi
  sleep 2
done
echo "HTTPS checks failed. Inspect the app and nginx logs on the server." >&2
exit 1
