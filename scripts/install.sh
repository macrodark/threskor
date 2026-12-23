#!/bin/bash
# Threskor installer for macOS.
# Target runtime: Python 3.15 (latest stable release from python.org).
# Copies the program and visual brand assets to a folder in the user's home and creates a launcher.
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

MIN_MAJOR=3
MIN_MINOR=15
if [ "${THRESKOR_ALLOW_OLDER_PYTHON:-0}" = "1" ]; then
  MIN_MINOR=10
fi

PYTHON=""
for candidate in "${THRESKOR_PYTHON:-}" python3.15 python3 /usr/bin/python3; do
  [ -n "$candidate" ] || continue
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c "import sys; sys.exit(0 if sys.version_info >= ($MIN_MAJOR, $MIN_MINOR) else 1)" >/dev/null 2>&1; then
      PYTHON="$(command -v "$candidate")"
      break
    fi
  fi
done
if [ -z "$PYTHON" ]; then
  fail "Python $MIN_MAJOR.$MIN_MINOR or newer was not found. Threskor targets Python 3.15 (latest stable release from python.org)."
fi

[ -f "$SOURCE_DIR/bin/threskor" ] || fail "The program files were not found next to this installer."

mkdir -p "$PREFIX" "$BIN_DIR"
# Update safe for pending work: the new program is copied to a staging folder first, and only
# then swapped in with renames. The previous program files are kept in PREFIX.previous so an
# update can be rolled back. The local data folder is never touched by this step.
STAGE="$PREFIX.staging.$$"
PREVIOUS="$PREFIX.previous"
rm -rf "$STAGE"
mkdir -p "$STAGE/bin"
cp -R "$SOURCE_DIR/src" "$STAGE/src"
cp "$SOURCE_DIR/bin/threskor" "$STAGE/bin/threskor"
if [ -d "$SOURCE_DIR/assets" ]; then
  cp -R "$SOURCE_DIR/assets" "$STAGE/assets"
fi
find "$STAGE" -name '__pycache__' -type d -prune -exec rm -rf {} +
chmod +x "$STAGE/bin/threskor"
rm -rf "$PREVIOUS"
mkdir -p "$PREVIOUS"
for part in src bin assets; do
  if [ -e "$PREFIX/$part" ]; then
    mv "$PREFIX/$part" "$PREVIOUS/$part"
  fi
done
for part in src bin assets; do
  if [ -e "$STAGE/$part" ]; then
    mv "$STAGE/$part" "$PREFIX/$part"
  fi
done
rm -rf "$STAGE"
find "$PREFIX" -name '__pycache__' -type d -prune -exec rm -rf {} +
chmod +x "$PREFIX/bin/threskor"

{
  printf '%s\n' '#!/bin/bash'
  printf 'exec "%s" "%s" "$@"\n' "$PYTHON" "$PREFIX/bin/threskor"
} > "$BIN_DIR/threskor"
chmod +x "$BIN_DIR/threskor"

if [ "${THRESKOR_SKIP_INIT:-0}" != "1" ]; then
  "$BIN_DIR/threskor" init >/dev/null
  # Controlled migration of local data, with a backup. Pending builds, inbox packages and
  # configuration are kept. A migration problem is reported and does not undo the installation.
  "$BIN_DIR/threskor" migrate || say "The local data migration reported a problem. Run: threskor migrate"
fi

say "threskor by macrodark is installed."
say "Python runtime: $PYTHON"
say "Program folder: $PREFIX"
say "Launcher: $BIN_DIR/threskor"
if [ -d "$PREFIX/assets" ]; then
  say "Brand assets: $PREFIX/assets"
fi
if [ -d "$PREVIOUS/src" ]; then
  say "Previous program files kept for rollback: $PREVIOUS"
fi
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *)
    say ""
    say "The launcher folder is not on your PATH yet. Add it with this line, then open a new Terminal window:"
    say "  echo 'export PATH="$BIN_DIR:\$PATH"' >> ~/.zprofile"
    say "Until then, run the program with: $BIN_DIR/threskor"
    ;;
esac
say ""
say "Next: threskor doctor --mock"
