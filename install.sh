#!/usr/bin/env bash
# Install or update Handiwork from this checkout.
#
#   ./install.sh              build and install, then run `handiwork setup`
#   ./install.sh --yes        also say yes to installing a missing tool (uv)
#   ./install.sh --no-setup   build and install only
#
# What it does, in order: checks this Mac, builds the menu-bar app into ~/Applications/Handiwork.app,
# installs the `handiwork` command with uv, then hands over to `handiwork setup`. Nothing needs sudo.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
YES=0
SETUP=1

usage() { sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; }
say() { printf '\033[1m==>\033[0m %s\n' "$*"; }
die() { printf '\033[31mError:\033[0m %s\n' "$*" >&2; exit 1; }
ask() {
  [ "$YES" = 1 ] && return 0
  [ -t 0 ] || return 1
  local reply
  read -r -p "$1 [y/N] " reply
  [[ "$reply" =~ ^[Yy] ]]
}

for arg in "$@"; do
  case "$arg" in
    --yes | -y) YES=1 ;;
    --no-setup) SETUP=0 ;;
    -h | --help) usage; exit 0 ;;
    *) die "Unknown option: $arg (see ./install.sh --help)" ;;
  esac
done

# 1. This Mac.
[ "$(uname -s)" = Darwin ] || die "Handiwork runs on macOS only."
if [ "$(uname -m)" != arm64 ]; then
  if [ "$(sysctl -n sysctl.proc_translated 2>/dev/null || echo 0)" = 1 ]; then
    die "This terminal runs under Rosetta. Run: arch -arm64 /bin/bash ./install.sh"
  fi
  die "Handiwork needs a Mac with Apple silicon."
fi
version="$(sw_vers -productVersion)"
[ "${version%%.*}" -ge 15 ] || die "Handiwork needs macOS 15 or later; this Mac has $version."

# 2. Apple's Command Line Tools, for Swift.
if ! xcode-select -p >/dev/null 2>&1 || ! command -v swift >/dev/null 2>&1; then
  say "Handiwork is built from source on your Mac and needs Apple's free Command Line Tools."
  xcode-select --install >/dev/null 2>&1 || true
  die "Finish the Command Line Tools install in the window that opened, then run ./install.sh again."
fi
swift_out="$(swift --version 2>&1 || true)"
if printf '%s' "$swift_out" | grep -qi license; then
  die "Accept Apple's license first (sudo xcodebuild -license accept), then run ./install.sh again."
fi
swift_major="$(printf '%s\n' "$swift_out" | sed -nE 's/.*Swift version ([0-9]+).*/\1/p' | sed -n 1p)"
[ "${swift_major:-0}" -ge 6 ] || die "Handiwork needs Swift 6 or later. Update the Command Line Tools (System Settings > General > Software Update), then run ./install.sh again."

# 3. uv, which runs Handiwork's Python parts.
UV="$(command -v uv || true)"
if [ -z "$UV" ] && [ -x "$HOME/.local/bin/uv" ]; then UV="$HOME/.local/bin/uv"; fi
if [ -z "$UV" ]; then
  say "Handiwork's Python parts run with uv (https://docs.astral.sh/uv/), which is not installed."
  if command -v brew >/dev/null 2>&1 && ask "Install uv with Homebrew (brew install uv)?"; then
    brew install uv || die "Homebrew could not install uv (see above). Fix that, or install uv another way: https://docs.astral.sh/uv/getting-started/installation/"
    UV="$(command -v uv)"
  elif ask "Install uv with its official installer (curl -LsSf https://astral.sh/uv/install.sh | sh)?"; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    for dir in "${XDG_BIN_HOME:-}" "$HOME/.local/bin" "$HOME/.cargo/bin"; do
      if [ -z "$UV" ] && [ -n "$dir" ] && [ -x "$dir/uv" ]; then UV="$dir/uv"; fi
    done
    [ -n "$UV" ] || die "uv installed, but not where expected. Open a new terminal and run ./install.sh again."
  else
    die "Install uv (https://docs.astral.sh/uv/getting-started/installation/), then run ./install.sh again."
  fi
fi

# 4. The menu-bar app.
say "Building the Handiwork app. The first build takes a few minutes."
"$ROOT/scripts/make-app.sh" --release --install "$HOME/Applications"

# 5. The core and the `handiwork` command.
say "Installing the handiwork command (the first time, uv also fetches Python 3.12)"
# The same dependency versions the tests ran with: agent-core/uv.lock, as constraints.
PINS="$(mktemp -t handiwork-pins)"
trap 'rm -f "$PINS"' EXIT
"$UV" export --quiet --project "$ROOT/agent-core" --frozen --no-dev --no-emit-project --no-hashes \
  --format requirements-txt -o "$PINS"
"$UV" tool install --force --python 3.12 --constraints "$PINS" "$ROOT/agent-core"
BIN="$("$UV" tool dir --bin)"
CONFIG="${HANDIWORK_CONFIG_DIR:-$HOME/.config/handiwork}"
(umask 077 && mkdir -p "$CONFIG" && printf '%s\n' "$ROOT" > "$CONFIG/source")

if ! command -v handiwork >/dev/null 2>&1; then
  say "The handiwork command is in $BIN, which is not on your PATH yet."
  if ask "Add it to your shell's PATH (uv tool update-shell)?"; then
    "$UV" tool update-shell
    say "Open a new terminal window to use 'handiwork'."
  else
    say "Run '$BIN/handiwork' with its full path, or add $BIN to your PATH."
  fi
fi

# 6. First-run setup.
if [ "$SETUP" = 1 ]; then
  exec "$BIN/handiwork" setup
fi
# An update without setup: restart a running core so it runs the new code.
PLIST="$HOME/Applications/Handiwork.app/Contents/Info.plist"
APP_ID="$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$PLIST" 2>/dev/null || true)"
if [ -n "$APP_ID" ] && launchctl print "gui/$(id -u)/$APP_ID.core" >/dev/null 2>&1; then
  "$BIN/handiwork" restart core
fi
say "Installed. Run 'handiwork setup' to finish."
