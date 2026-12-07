#!/usr/bin/env bash
# Sync vendored handoff procedure from STRML/cc-clear-handoff (no git submodules).
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
DEST="$ROOT/vendor/cc-clear-handoff"
SRC=${1:-"$ROOT/../cc-clear-handoff"}

if [ -d "$SRC/.git" ] && [ -f "$SRC/commands/clear-handoff.md" ]; then
  SHA=$(git -C "$SRC" rev-parse HEAD)
  mkdir -p "$DEST/commands"
  cp "$SRC/commands/clear-handoff.md" "$DEST/commands/clear-handoff.md"
else
  SHA=$(git ls-remote https://github.com/STRML/cc-clear-handoff.git refs/heads/main | awk '{print $1}')
  [ -n "$SHA" ] || { echo "error: could not resolve STRML/cc-clear-handoff HEAD" >&2; exit 1; }
  mkdir -p "$DEST/commands"
  curl -fsSL "https://raw.githubusercontent.com/STRML/cc-clear-handoff/$SHA/commands/clear-handoff.md" \
    -o "$DEST/commands/clear-handoff.md"
fi

cat >"$DEST/UPSTREAM" <<EOF
repo: https://github.com/STRML/cc-clear-handoff
commit: $SHA
files:
  - commands/clear-handoff.md
sync: ./scripts/sync-handoff.sh [path-to-cc-clear-handoff]
EOF

echo "synced cc-clear-handoff @ $SHA"
