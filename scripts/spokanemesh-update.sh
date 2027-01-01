#!/usr/bin/env bash
# Update this RemoteTerm to the newest SpokaneMesh release (git branch "release").
#
#   scripts/spokanemesh-update.sh            install the newest release
#   scripts/spokanemesh-update.sh --check    only say whether there is one
#   scripts/spokanemesh-update.sh --back     go back to the version before the last update
#
# Keeps data/ (the database) and .venv/. Copies the database to data/backups/
# before each update (newest 3 kept); runs "uv sync" when the Python
# dependencies change. Env: REMOTE (default spokanemesh), SERVICE (default remoteterm).
set -euo pipefail
cd "$(dirname "$0")/.."
REMOTE="${REMOTE:-spokanemesh}"
SERVICE="${SERVICE:-remoteterm}"
PREV_FILE=data/.previous-release

git fetch -q "$REMOTE" release
cur=$(git rev-parse HEAD)
new=$(git rev-parse FETCH_HEAD)

if [ "${1:-}" = "--back" ]; then
    [ -s "$PREV_FILE" ] || { echo "No earlier version recorded."; exit 1; }
    new=$(cat "$PREV_FILE")
elif [ "$new" = "$cur" ]; then
    echo "Up to date: $(git log -1 --format='%s' HEAD)"
    exit 0
fi

echo "Installed: $(git log -1 --format='%s' HEAD 2>/dev/null)"
echo "New:       $(git log -1 --format='%s' "$new")"
[ "${1:-}" = "--check" ] && exit 0

deps=$(git diff --name-only "$cur" "$new" -- pyproject.toml uv.lock 2>/dev/null || echo changed)

sudo systemctl stop "$SERVICE"
mkdir -p data/backups
if [ -f data/meshcore.db ]; then
    cp -p data/meshcore.db "data/backups/meshcore-$(date +%Y%m%d-%H%M%S).db"
    ls -1t data/backups/meshcore-*.db | tail -n +4 | xargs -r rm -f
fi
echo "$cur" > "$PREV_FILE"
git reset -q --hard "$new"
if [ -n "$deps" ]; then
    echo "Python dependencies changed; updating .venv ..."
    UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
    "$UV" sync --frozen --no-dev -q
fi
sudo systemctl start "$SERVICE"
sleep 5
systemctl is-active --quiet "$SERVICE" && echo "Done: $(git log -1 --format='%s')" || {
    echo "RemoteTerm did not start. See: journalctl -u $SERVICE -n 50"
    echo "To go back: scripts/spokanemesh-update.sh --back"
    exit 1
}
