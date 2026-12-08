#!/usr/bin/env bash
# Put your GitHub username into every file that needs it (run once after forking/creating the repo).
#   scripts/set_owner.sh <github-username>
set -euo pipefail
cd "$(dirname "$0")/.."
OWNER=${1:?usage: scripts/set_owner.sh <github-username>}
LOWER=${OWNER,,}
FILES=$(grep -rlE 'YOUR_GITHUB_USERNAME|your_github_username' --exclude-dir=.git --exclude=set_owner.sh .)
for f in $FILES; do
    sed -i -e "s/YOUR_GITHUB_USERNAME/$OWNER/g" -e "s/your_github_username/$LOWER/g" "$f"
    echo "updated $f"
done
