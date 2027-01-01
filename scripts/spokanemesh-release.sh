#!/usr/bin/env bash
# Publish the checked-out commit as the next SpokaneMesh release: GitHub
# SpokaneMesh/Remote-Terminal-for-MeshCore, branch "release". Each release is one
# commit on top of the previous one, holding a snapshot of the code plus the built
# frontend. No Forgejo history, no .github workflows. Installs pull it with
# scripts/spokanemesh-update.sh.
#
#   scripts/spokanemesh-release.sh "what's new (one line per change)"
#
# Needs a GitHub token with write access to the repo in
# $GITHUB_TOKEN_FILE (default ~/secrets/github-spokanemesh-token.txt).
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
NOTES="${1:?usage: $0 \"release notes\"}"
URL="https://github.com/SpokaneMesh/Remote-Terminal-for-MeshCore.git"
TOKEN_FILE="${GITHUB_TOKEN_FILE:-$HOME/secrets/github-spokanemesh-token.txt}"

git diff --quiet HEAD -- || { echo "Uncommitted changes: commit first."; exit 1; }
(cd frontend && npm run build >/dev/null)

askpass=$(mktemp); idx=$(mktemp -u)
trap 'rm -f "$askpass" "$idx"' EXIT
printf '#!/bin/sh\ncase "$1" in Username*) echo x-access-token;; *) cat "%s";; esac\n' "$TOKEN_FILE" > "$askpass"
chmod 700 "$askpass"
export GIT_ASKPASS="$askpass" GIT_TERMINAL_PROMPT=0

GIT_INDEX_FILE="$idx" git read-tree HEAD
GIT_INDEX_FILE="$idx" git rm -r -q --cached --ignore-unmatch .github
GIT_INDEX_FILE="$idx" git add -f frontend/dist
tree=$(GIT_INDEX_FILE="$idx" git write-tree)

parent=$(git ls-remote "$URL" refs/heads/release | cut -f1)
if [ -n "$parent" ]; then
    git fetch -q "$URL" release
    if [ "$(git rev-parse "$parent^{tree}")" = "$tree" ]; then
        echo "Nothing new since the last release."; exit 0
    fi
fi
src=$(git rev-parse --short HEAD)
commit=$(git commit-tree "$tree" ${parent:+-p "$parent"} \
    -m "RemoteTerm SpokaneMesh release $(date +%F) ($src)" -m "$NOTES")
git push -q "$URL" "$commit:refs/heads/release"
echo "Published release $(git rev-parse --short "$commit") from $src"
