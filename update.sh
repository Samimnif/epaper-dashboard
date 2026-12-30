#!/usr/bin/env bash
# Pull new commits for the current branch and restart the dashboard.
# Does nothing when there is nothing new. Meant to be run from cron (see README).
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

APP_NAME="${APP_NAME:-epaper-dashboard}"
PYTHON="${PYTHON:-python3}"
export PIP_BREAK_SYSTEM_PACKAGES=1  # needed for system-wide installs on newer Pi OS

exec 9>.update.lock
flock -n 9 || exit 0

command -v pm2 >/dev/null || { echo "update: pm2 not found on PATH"; exit 1; }

git fetch --quiet
old=$(git rev-parse HEAD)
new=$(git rev-parse '@{upstream}')
if git merge-base --is-ancestor "$new" "$old"; then
    exit 0  # already up to date
fi

# Install dependencies before switching code, so a failure here leaves the
# working version in place and the next run tries again.
if ! git diff --quiet "$old" "$new" -- requirements.txt; then
    reqs=$(mktemp)
    trap 'rm -f "$reqs"' EXIT
    git show "$new:requirements.txt" > "$reqs"
    "$PYTHON" -m pip install -r "$reqs"
fi

# --ff-only never overwrites local edits or creates merge commits; it just fails.
git merge --ff-only "$new"
pm2 restart "$APP_NAME"
echo "update: $(date '+%F %T') now at $(git log -1 --format='%h %s')"
