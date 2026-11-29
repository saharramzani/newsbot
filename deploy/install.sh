#!/usr/bin/env bash
# One-time setup on a fresh Ubuntu/Debian server. Run as root from inside the cloned repo:
#   bash deploy/install.sh
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
DEST=/opt/newsbot

# system packages: only when something is missing, and a mirror outage must not stop an update of the bot
need=""
for pkg in python3 python3-venv ffmpeg git; do
  dpkg -s "$pkg" >/dev/null 2>&1 || need="$need $pkg"
done
if [ -n "$need" ]; then
  apt-get update || echo "WARNING: apt-get update failed (Ubuntu mirrors unreachable?); trying to install anyway"
  apt-get install -y $need
else
  echo "System packages already installed (python3, python3-venv, ffmpeg, git)."
fi

id newsbot >/dev/null 2>&1 || useradd --system --home "$DEST" --shell /usr/sbin/nologin newsbot
if [ "$SRC" != "$DEST" ]; then
  mkdir -p "$DEST"
  cp -a "$SRC"/. "$DEST"/
fi
cd "$DEST"
python3 -m venv .venv
.venv/bin/pip install --upgrade pip || echo "WARNING: could not upgrade pip (no network?); continuing"
# downloaders follow Instagram/YouTube changes: always take their newest version
.venv/bin/pip install --upgrade yt-dlp gallery-dl || echo "WARNING: could not update yt-dlp / gallery-dl; continuing"
.venv/bin/pip install -r requirements.txt || {
  echo "WARNING: installing Python packages failed (PyPI unreachable?). The bot keeps the packages it already has;"
  echo "         run this script again later if this update added new ones."
}
[ -f .env ] || cp .env.example .env
chown -R newsbot:newsbot "$DEST"
chmod 600 .env

cp deploy/newsbot.service /etc/systemd/system/newsbot.service
cp deploy/newsbot@.service /etc/systemd/system/newsbot@.service   # extra bots: python3 deploy/bots.py
mkdir -p "$DEST/bots" && chown newsbot:newsbot "$DEST/bots" && chmod 700 "$DEST/bots"
systemctl daemon-reload
systemctl enable newsbot

echo
echo "Done. Now fill in the keys:   nano $DEST/.env"
echo "Then start the bot:           systemctl restart newsbot"
