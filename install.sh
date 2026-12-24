#!/usr/bin/env sh
# Reelsift installer for macOS and Linux.
#   curl -fsSL https://raw.githubusercontent.com/Virus7976/Reelsift/main/install.sh | sh
# Options:  ... | sh -s -- --no-ai     (smallest install: sorting by name, size and copies only)
#           ... | sh -s -- --cuda      (Linux with an NVIDIA card)
# Installs into its own folder (~/.local/share/reelsift), links `reelsift` into ~/.local/bin, and touches nothing else.
# Run it again any time to update. Remove: rm -rf ~/.local/share/reelsift ~/.local/bin/reelsift
set -eu
REPO="Virus7976/Reelsift"
HOME_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/reelsift"
BIN="$HOME/.local/bin"
EXTRA="[ai]"; REF=""
for a in "$@"; do
  case "$a" in
    --no-ai) EXTRA="" ;;
    --cuda) EXTRA="[ai-cuda]" ;;
    --ref=*) REF="${a#--ref=}" ;;
  esac
done
say() { printf '  \033[90m%s\033[0m\n' "$1"; }
step() { printf '\033[35m> %s\033[0m\n' "$1"; }

printf '\n  \033[1mReelsift\033[0m\n  \033[90mKeep the moments. Lose the rest.\033[0m\n\n'

step "Python"
PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then PY="$(command -v "$c")"; break; fi
done
if [ -z "$PY" ]; then
  echo "Python 3.10 or newer is needed."
  if [ "$(uname)" = "Darwin" ]; then echo "  brew install python"; else echo "  sudo apt install python3 python3-venv   (or your distribution's equivalent)"; fi
  exit 1
fi
say "$PY"

step "ffmpeg"
if command -v ffmpeg >/dev/null 2>&1; then say "found"
elif [ "$(uname)" = "Darwin" ] && command -v brew >/dev/null 2>&1; then say "installing with Homebrew ..."; brew install ffmpeg >/dev/null
else say "not found: previews and compression need it (sudo apt install ffmpeg, or your distribution's equivalent)"; fi

step "Reelsift"
[ -x "$HOME_DIR/bin/python" ] || "$PY" -m venv "$HOME_DIR"
"$HOME_DIR/bin/python" -m pip install -q --upgrade pip >/dev/null 2>&1 || true
if [ -z "$REF" ]; then
  REF="$(curl -fsSL "https://api.github.com/repos/$REPO/releases/latest" 2>/dev/null | sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p' | head -1)"
  [ -n "$REF" ] || REF="main"
fi
if [ "$REF" = "main" ]; then SRC="https://github.com/$REPO/archive/refs/heads/main.zip"; else SRC="https://github.com/$REPO/archive/refs/tags/$REF.zip"; fi
say "reelsift$EXTRA from $REF"
"$HOME_DIR/bin/python" -m pip install -q --upgrade "reelsift$EXTRA @ $SRC"

mkdir -p "$BIN"
ln -sf "$HOME_DIR/bin/reelsift" "$BIN/reelsift"
case ":$PATH:" in *":$BIN:"*) ;; *) say "add $BIN to your PATH (e.g. in ~/.zshrc or ~/.bashrc)";; esac

echo
"$HOME_DIR/bin/reelsift" doctor || true
step "Reelsift's page"
"$HOME_DIR/bin/reelsift" web install || true
"$HOME_DIR/bin/reelsift" web || true
printf '\n  \033[1mReelsift is open in your browser:\033[0m pick your folders there and press Scan.\n  Later: open Reelsift from your applications menu, or http://127.0.0.1:8770\n\n'
