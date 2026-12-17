#!/usr/bin/env bash
# One-time setup on the live Linux server (Ubuntu/Debian). Safe to run again after "git pull".
#   cd /path/to/strapi-folder && bash setup-server.sh
# Before running: put my-strapi/.env on the server (not in git) with the Strapi AND AI writer keys.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

echo "== Checking tools"
command -v node >/dev/null || { echo "Node.js 20+ is required (https://nodejs.org or: curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash - && sudo apt-get install -y nodejs)"; exit 1; }
command -v python3 >/dev/null || { echo "Python 3.10+ is required: sudo apt-get install -y python3 python3-venv"; exit 1; }
python3 -c 'import venv' 2>/dev/null || { echo "Python venv is missing: sudo apt-get install -y python3-venv"; exit 1; }
[ -f .env ] || { echo ".env is missing - copy it to the server first (see DEPLOY.md)"; exit 1; }
grep -qs "^OPENAI_API_KEY=" .env ai-writer/.env || { echo "OPENAI_API_KEY missing: add the AI writer keys to .env (see DEPLOY.md)"; exit 1; }
echo "node $(node -v), $(python3 --version)"

echo "== Python AI writer packages"
cd "$ROOT/ai-writer"
[ -d venv ] || python3 -m venv venv
venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt
cp requirements.txt venv/.requirements-installed

echo "== Strapi packages + admin build"
cd "$ROOT"
npm ci --no-audit --no-fund
NODE_ENV=production npm run build

echo "== Start with pm2 (auto-restart + start on reboot)"
cd "$ROOT"
command -v pm2 >/dev/null || sudo npm install -g pm2
pm2 startOrReload ecosystem.config.js
pm2 save
echo
echo "Done. Check:  pm2 logs eindia-strapi   (look for '[ai-writer] Python AI writer started')"
echo "To start on server reboot, run ONCE the command that this prints:  pm2 startup"
