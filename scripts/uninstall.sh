#!/bin/bash
# Removes the Threskor program and launcher. Your local data folder is kept unless you ask to remove it.

set -eu

PREFIX="${THRESKOR_PREFIX:-$HOME/.local/share/threskor}"
BIN_DIR="${THRESKOR_BIN_DIR:-$HOME/.local/bin}"
DATA="${THRESKOR_HOME:-$HOME/.threskor}"

rm -f "$BIN_DIR/threskor"
rm -rf "$PREFIX"
printf '%s\n' "Threskor program files removed."

if [ "${1:-}" = "--purge" ]; then
  rm -rf "$DATA"
  printf '%s\n' "Local data folder removed: $DATA"
else
  printf '%s\n' "Local data folder kept: $DATA"
  printf '%s\n' "To remove it too, run: scripts/uninstall.sh --purge"
fi
