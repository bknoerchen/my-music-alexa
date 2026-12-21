#!/usr/bin/env bash
set -euo pipefail

# Sync the skill code from this repository to your Raspberry Pi and restart the service.
# Usage: PI_HOST=user@raspberrypi.local ./deploy/deploy.sh
PI_HOST="${PI_HOST:?Set PI_HOST (e.g. PI_HOST=pi@raspberrypi.local)}"
REMOTE_DIR="${REMOTE_DIR:-/opt/my-music-alexa/skill}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

echo "Syncing skill/ to ${PI_HOST}:${REMOTE_DIR} ..."
rsync -av --delete \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='tests' \
  -e "ssh -a -o BatchMode=yes" \
  "${REPO_ROOT}/skill/" "${PI_HOST}:${REMOTE_DIR}/"

echo "Installing Python dependencies and restarting my-music-alexa.service ..."
ssh -a -o BatchMode=yes "${PI_HOST}" '
  /opt/my-music-alexa/venv/bin/pip install -q -r /opt/my-music-alexa/skill/requirements.txt &&
  sudo -n systemctl restart my-music-alexa.service &&
  sudo -n systemctl status my-music-alexa.service --no-pager -l | head -n 20
'
