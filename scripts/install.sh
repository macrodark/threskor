#!/bin/bash
# Threskor installer for macOS.
# Copies the program to a folder in the user's home and creates a launcher.
# It needs no administrator rights, installs no packages and makes no network calls.

set -eu

SOURCE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PREFIX="${THRESKOR_PREFIX:-$HOME/.local/share/threskor}"
BIN_DIR="${THRESKOR_BIN_DIR:-$HOME/.local/bin}"

say() { printf '%s\n' "$1"; }
fail() { printf 'Installation stopped: %s\n' "$1" >&2; exit 1; }

if [ "$(uname -s)" != "Darwin" ] && [ "${THRESKOR_ALLOW_OTHER_OS:-0}" != "1" ]; then
  fail "Threskor is made for macOS. Set THRESKOR_ALLOW_OTHER_OS=1 only to test the installer on another system."
fi

PYTHON=""
for candidate in /usr/bin/python3 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
      PYTHON="$(command -v "$candidate")"
      break
    fi
  fi
done
if [ -z "$PYTHON" ]; then
  fail "Python 3.9 or newer was not found. On macOS, install the Apple Command Line Tools with: xcode-select --install"
fi

[ -f "$SOURCE_DIR/bin/threskor" ] || fail "The program files were not found next to this installer."

mkdir -p "$PREFIX" "$BIN_DIR"
rm -rf "$PREFIX/src" "$PREFIX/bin"
mkdir -p "$PREFIX/bin"
cp -R "$SOURCE_DIR/src" "$PREFIX/src"
cp "$SOURCE_DIR/bin/threskor" "$PREFIX/bin/threskor"
find "$PREFIX" -name '__pycache__' -type d -prune -exec rm -rf {} +
chmod +x "$PREFIX/bin/threskor"

{
  printf '%s\n' '#!/bin/bash'
  printf 'exec "%s" "%s" "$@"\n' "$PYTHON" "$PREFIX/bin/threskor"
} > "$BIN_DIR/threskor"
chmod +x "$BIN_DIR/threskor"

if [ "${THRESKOR_SKIP_INIT:-0}" != "1" ]; then
  "$BIN_DIR/threskor" init >/dev/null
fi

say "Threskor is installed."
say "Program folder: $PREFIX"
say "Launcher: $BIN_DIR/threskor"
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *)
    say ""
    say "The launcher folder is not on your PATH yet. Add it with this line, then open a new Terminal window:"
    say "  echo 'export PATH=\"$BIN_DIR:\$PATH\"' >> ~/.zprofile"
    say "Until then, run the program with: $BIN_DIR/threskor"
    ;;
esac
say ""
say "Next: threskor doctor --mock"
