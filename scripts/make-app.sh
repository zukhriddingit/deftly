#!/bin/bash
# Build Handiwork's menu-bar app bundle.
#
#   scripts/make-app.sh                          debug build, to build/Handiwork.app
#   scripts/make-app.sh --release                release build, to build/Handiwork.app
#   scripts/make-app.sh --release --install DIR  then copy it to DIR/Handiwork.app
#
# Why a bundle: macOS grants Accessibility and Screen Recording per app. A bare binary started from
# a shell is filed under whatever launched the shell. As its own app, started with `open`, Handiwork
# gets its own entry in System Settings > Privacy & Security.
#
# Signing is ad hoc (no paid Apple Developer ID). macOS ties the permission to the exact binary,
# so a rebuild that changes the binary needs the permissions granted again. An unchanged binary
# leaves the bundle, and so the permissions, untouched.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# The one place the bundle ID is set. The CLI reads it back from the installed app's Info.plist.
BUNDLE_ID="${HANDIWORK_BUNDLE_ID:-io.github.zukhriddingit.handiwork}"
NAME="Handiwork"
EXECUTABLE="HandiworkDaemon"
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
CONFIG="debug"
INSTALL_DIR=""

while [ $# -gt 0 ]; do
  case "$1" in
    --release) CONFIG="release" ;;
    --install) INSTALL_DIR="${2:?--install needs a folder}"; shift ;;
    -h | --help) sed -n '2,6p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

mkdir -p "$ROOT/build"
LOG="$ROOT/build/swift-$CONFIG.log"
if ! (cd "$ROOT/macos-daemon" && swift build -c "$CONFIG" --product "$EXECUTABLE") >"$LOG" 2>&1; then
  tail -n 30 "$LOG" >&2
  echo "The Swift build failed. Full log: $LOG" >&2
  exit 1
fi
BIN="$ROOT/macos-daemon/.build/$CONFIG/$EXECUTABLE"
[ -x "$BIN" ] || { echo "The build did not produce $BIN." >&2; exit 1; }

APP="$ROOT/build/$NAME.app"
DEST="$APP/Contents/MacOS/$EXECUTABLE"
# A stable signing identity (see CONTRIBUTING.md) keeps macOS permissions across rebuilds;
# the default ad hoc signature changes with every build.
SIGN_IDENTITY="${HANDIWORK_SIGN_IDENTITY:--}"
PLIST_TEXT="$(cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key><string>${BUNDLE_ID}</string>
  <key>CFBundleName</key><string>${NAME}</string>
  <key>CFBundleDisplayName</key><string>${NAME}</string>
  <key>CFBundleExecutable</key><string>${EXECUTABLE}</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>${VERSION}</string>
  <key>CFBundleVersion</key><string>${VERSION}</string>
  <key>LSMinimumSystemVersion</key><string>15.0</string>
  <key>LSUIElement</key><true/>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSPrincipalClass</key><string>NSApplication</string>
</dict>
</plist>
EOF
)"
# codesign rewrites the binary, so compare a stamp of what went in rather than the bundle itself.
# It lives outside the bundle: the signature seals everything in Contents.
STAMP_FILE="$ROOT/build/.$NAME.stamp"
STAMP="$( { shasum -a 256 < "$BIN"; printf '%s\n%s\n' "$PLIST_TEXT" "$SIGN_IDENTITY"; } | shasum -a 256 | cut -c1-64)"
if [[ -x "$DEST" ]] && [[ "$(cat "$STAMP_FILE" 2>/dev/null)" == "$STAMP" ]] && codesign --verify "$APP" 2>/dev/null; then
  echo "build/$NAME.app is up to date."
else
  rm -rf "$APP"
  mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
  cp "$BIN" "$DEST"
  printf '%s\n' "$PLIST_TEXT" > "$APP/Contents/Info.plist"
  if ! codesign --force --sign "$SIGN_IDENTITY" --identifier "$BUNDLE_ID" "$APP" >/dev/null 2>&1; then
    echo "codesign failed with identity '$SIGN_IDENTITY'." >&2
    exit 1
  fi
  codesign --verify "$APP"
  printf '%s\n' "$STAMP" > "$STAMP_FILE"
  echo "Built build/$NAME.app ($CONFIG)."
fi

[ -n "$INSTALL_DIR" ] || exit 0

TARGET="$INSTALL_DIR/$NAME.app"
if [[ -x "$TARGET/Contents/MacOS/$EXECUTABLE" ]] && cmp -s "$DEST" "$TARGET/Contents/MacOS/$EXECUTABLE" \
  && cmp -s "$APP/Contents/Info.plist" "$TARGET/Contents/Info.plist"; then
  echo "$TARGET is up to date; its permissions stay as they are."
  exit 0
fi

# PIDs whose executable is exactly the installed app's (no pattern matching on the path).
app_pids() {
  ps -axww -o pid=,comm= | sed -E 's/^ *([0-9]+) /\1\t/' | awk -F '\t' -v t="$TARGET/Contents/MacOS/$EXECUTABLE" '$2 == t { print $1 }'
}
RUNNING=0
if [ -n "$(app_pids)" ]; then
  RUNNING=1
  app_pids | xargs kill 2>/dev/null || true
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
    [ -n "$(app_pids)" ] || break
    sleep 0.3
  done
fi
UPDATED=0
[ -d "$TARGET" ] && UPDATED=1
mkdir -p "$INSTALL_DIR"
rm -rf "$TARGET"
ditto "$APP" "$TARGET"
echo "Installed $TARGET."
if [ "$UPDATED" = 1 ] && [ "$SIGN_IDENTITY" = "-" ]; then
  echo "The app changed, so macOS will ask for Accessibility and Screen Recording again."
  echo "If Handiwork is already listed in System Settings > Privacy & Security, remove it there (select it,"
  echo "press the minus button) and turn it on again when asked."
fi
if [ "$RUNNING" = 1 ]; then
  LOGS="${HANDIWORK_LOGS_DIR:-$HOME/Library/Logs/Handiwork}"
  (umask 077 && mkdir -p "$LOGS")
  [ -f "$LOGS/app.log" ] && mv -f "$LOGS/app.log" "$LOGS/app.previous.log"
  open -g -a "$TARGET" --stdout /dev/null --stderr "$LOGS/app.log"
fi
