#!/bin/bash
# Fail if any version string differs from the VERSION file.
set -euo pipefail
cd "$(dirname "$0")/.."
want="$(tr -d '[:space:]' < VERSION)"
status=0
check() {  # file, found
  if [ "$2" != "$want" ]; then echo "$1 says ${2:-nothing}, VERSION says $want"; status=1; fi
}
for f in agent-core/pyproject.toml plugins/handiwork/server/pyproject.toml eval-bench/pyproject.toml; do
  check "$f" "$(sed -nE 's/^version = "([^"]+)"/\1/p' "$f" | head -1)"
done
for f in agent-core/src/handiwork_core/__init__.py plugins/handiwork/server/src/handiwork_mcp/__init__.py; do
  check "$f" "$(sed -nE 's/^__version__ = "([^"]+)"/\1/p' "$f")"
done
check macos-daemon/Sources/HandiworkKit/Core/DaemonCore.swift \
  "$(sed -nE 's/.*static let version = "([^"]+)".*/\1/p' macos-daemon/Sources/HandiworkKit/Core/DaemonCore.swift | head -1)"
for f in plugins/handiwork/plugin.json plugins/handiwork/.claude-plugin/plugin.json; do
  check "$f" "$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("version",""))' "$f")"
done
[ "$status" = 0 ] && echo "All versions are $want."
exit "$status"
