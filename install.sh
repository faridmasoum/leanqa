#!/bin/sh
# LeanQA installer for macOS and Linux.
#
#   curl -fsSL https://raw.githubusercontent.com/faridmasoum/leanqa/main/install.sh | sh
#
# What it does:
#   1. installs uv (a Python package manager) if it is missing, using its official installer;
#   2. installs or upgrades the `leanqa` command with `uv tool install` (in its own environment;
#      uv downloads a suitable Python if you do not have one);
#   3. downloads the Chromium build LeanQA drives (`leanqa install-browser`);
#   4. offers to start the panel.
#
# Running it again upgrades LeanQA to the latest version.
#
# Environment variables:
#   LEANQA_SOURCE    what to install (default: git+https://github.com/faridmasoum/leanqa).
#                    A local folder or any other pip-style requirement works too.
#   LEANQA_NO_START  set to 1 to skip the "start now?" question.

set -eu

SOURCE="${LEANQA_SOURCE:-git+https://github.com/faridmasoum/leanqa}"

say() { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
fail() { printf '\nError: %s\n' "$*" >&2; exit 1; }

case "$(uname -s)" in
  Darwin | Linux) ;;
  *) fail "this installer supports macOS and Linux. On Windows use install.ps1, WSL or Docker." ;;
esac

# --- 1. uv ------------------------------------------------------------------------
if command -v uv >/dev/null 2>&1; then
  UV=$(command -v uv)
else
  step "Installing uv (https://docs.astral.sh/uv/)"
  if command -v curl >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
  elif command -v wget >/dev/null 2>&1; then
    wget -qO- https://astral.sh/uv/install.sh | sh
  else
    fail "please install curl or wget first."
  fi
  UV=""
  for candidate in "${XDG_BIN_HOME:-}/uv" "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv"; do
    if [ -x "$candidate" ]; then UV="$candidate"; break; fi
  done
  [ -n "$UV" ] || fail "uv was installed but cannot be found. Open a new terminal and run this installer again."
fi

# --- 2. LeanQA ----------------------------------------------------------------------
step "Installing LeanQA from $SOURCE"
"$UV" tool install --force --reinstall --python 3.12 "$SOURCE"

BIN_DIR=$("$UV" tool dir --bin)
LEANQA="$BIN_DIR/leanqa"
[ -x "$LEANQA" ] || fail "the leanqa command was not found in $BIN_DIR."

# --- 3. Browser ---------------------------------------------------------------------
step "Downloading Chromium for LeanQA (a few hundred MB on disk; the first time takes a while)"
"$LEANQA" install-browser || fail "the browser download failed. Run 'leanqa install-browser' to try again.
On Linux the system libraries may be missing; see docs/troubleshooting.md."

VERSION=$("$LEANQA" version)
say ""
say "LeanQA $VERSION is installed."

case ":$PATH:" in
  *":$BIN_DIR:"*) RUN="leanqa" ;;
  *)
    RUN="$LEANQA"
    say ""
    say "Note: $BIN_DIR is not on your PATH yet, so the short command 'leanqa' will not work"
    say "in new terminals. Fix it with:  $UV tool update-shell   (then open a new terminal)"
    ;;
esac

say ""
say "Start the panel:     $RUN up          (then open http://localhost:7878)"
say "Test a running app:  $RUN run http://localhost:3000"
say "Check the setup:     $RUN doctor"
say "Connect your agent:  $RUN install-mcp   (Claude Code; --client cursor, vscode, codex, gemini, windsurf)"

# --- 4. Start -------------------------------------------------------------------------
if [ "${LEANQA_NO_START:-0}" = "1" ]; then
  exit 0
fi
if [ -t 1 ] && { : </dev/tty; } 2>/dev/null; then
  printf '\nStart LeanQA now? [Y/n] '
  read -r answer </dev/tty || answer="n"
  case "$answer" in
    "" | y | Y | yes | YES) exec "$LEANQA" up ;;
  esac
fi
