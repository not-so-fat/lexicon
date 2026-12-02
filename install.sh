#!/bin/sh
# Lexicon one-line installer: installs uv (if missing), installs the pinned
# lexicon-kb release as a uv tool, then execs `lexicon setup`.
#
#   curl -fsSL https://raw.githubusercontent.com/not-so-fat/lexicon/main/install.sh | sh -s -- --vault <git url> --path <dir>
#
# All arguments are forwarded verbatim to `lexicon setup`. Re-running the
# one-liner is the upgrade path (a no-op when the pinned spec is satisfied).
set -eu

LEXICON_VERSION="0.1.0"

REPO="https://github.com/not-so-fat/lexicon"
UV_INSTALL_URL="https://astral.sh/uv/install.sh"
ONELINER="curl -fsSL https://raw.githubusercontent.com/not-so-fat/lexicon/main/install.sh | sh -s -- --vault <git url> --path <dir>"

usage() {
  cat <<USAGE
Usage: install.sh [LEXICON SETUP OPTIONS]

Installs Lexicon (uv plus the pinned lexicon-kb tool) and runs
'lexicon setup'. All arguments are forwarded verbatim to 'lexicon setup'.

One-liner:
  $ONELINER

Options:
  -h, --help   Print this help and exit.

Environment overrides (checked in this order):
  LEXICON_SOURCE  Local directory or any pip-style spec to install instead
                  of the pinned PyPI release (e.g. a PR checkout for CI).
  LEXICON_REF     Git ref to install ('lexicon-kb @ git+$REPO@<ref>')
                  instead of the pinned PyPI release.
USAGE
}

# The only options install.sh parses itself; everything else goes to setup.
# ($# guard: macOS /bin/sh is bash 3.2, where "$@" under set -u fails with
# no positional parameters.)
if [ "$#" -gt 0 ]; then
  for _arg in "$@"; do
    case "$_arg" in
      -h|--help)
        usage
        exit 0
        ;;
    esac
  done
fi

_os="$(uname -s)"
case "$_os" in
  Darwin|Linux) ;;
  *)
    echo "error: Lexicon install.sh supports macOS and Linux only (uname -s: $_os)" >&2
    exit 1
    ;;
esac

resolve_uv() {
  if command -v uv >/dev/null 2>&1; then
    command -v uv
  elif [ -x "$HOME/.local/bin/uv" ]; then
    printf '%s\n' "$HOME/.local/bin/uv"
  else
    return 1
  fi
}

UV="$(resolve_uv || true)"
if [ -z "$UV" ]; then
  echo "uv not found; installing uv from $UV_INSTALL_URL ..."
  _installer="${TMPDIR:-/tmp}/lexicon-uv-install-$$.sh"
  if command -v curl >/dev/null 2>&1; then
    curl -LsSf -o "$_installer" "$UV_INSTALL_URL"
  elif command -v wget >/dev/null 2>&1; then
    wget -qO "$_installer" "$UV_INSTALL_URL"
  else
    echo "error: cannot install uv: need curl or wget (or install uv manually from https://docs.astral.sh/uv/ and re-run)" >&2
    exit 1
  fi
  if sh "$_installer"; then
    rm -f "$_installer"
  else
    _rc=$?
    rm -f "$_installer"
    echo "error: uv installer failed (exit $_rc)" >&2
    exit 1
  fi
  UV="$(resolve_uv || true)"
  if [ -z "$UV" ]; then
    echo "error: uv installer ran but uv is still missing; install uv manually from https://docs.astral.sh/uv/ and re-run" >&2
    exit 1
  fi
fi
echo "using uv: $UV"

# Drop the pre-rename 'lexicon' distribution: it owns the same 'lexicon'
# launcher, so the renamed 'lexicon-kb' tool cannot install alongside it.
if "$UV" tool list 2>/dev/null | grep -E -q '^lexicon([[:space:]]|$)'; then
  echo "Removing legacy 'lexicon' uv tool (pre-rename distribution)..."
  "$UV" tool uninstall lexicon
fi

if [ -n "${LEXICON_SOURCE:-}" ]; then
  if [ -d "$LEXICON_SOURCE" ]; then
    case "$LEXICON_SOURCE" in
      /*) _src_abs="$LEXICON_SOURCE" ;;
      *) _src_abs="$PWD/$LEXICON_SOURCE" ;;
    esac
    echo "Installing lexicon-kb from local directory $LEXICON_SOURCE ..."
    "$UV" tool install --force --python 3.12 "lexicon-kb @ file://$_src_abs"
  else
    echo "Installing lexicon-kb from LEXICON_SOURCE ..."
    "$UV" tool install --force --python 3.12 "$LEXICON_SOURCE"
  fi
elif [ -n "${LEXICON_REF:-}" ]; then
  echo "Installing lexicon-kb from git ref $LEXICON_REF ..."
  "$UV" tool install --force --python 3.12 "lexicon-kb @ git+${REPO}@${LEXICON_REF}"
else
  echo "Installing lexicon-kb==$LEXICON_VERSION from PyPI ..."
  if ! "$UV" tool install --python 3.12 "lexicon-kb==$LEXICON_VERSION"; then
    echo "PyPI install failed; lexicon-kb $LEXICON_VERSION may not be released yet, trying git tag v$LEXICON_VERSION ..."
    if ! "$UV" tool install --python 3.12 "lexicon-kb @ git+${REPO}@v${LEXICON_VERSION}"; then
      echo "error: cannot install lexicon-kb $LEXICON_VERSION from PyPI or git tag v$LEXICON_VERSION (the tag may not exist yet); retry with LEXICON_REF=main to install from the main branch" >&2
      exit 1
    fi
  fi
fi

BIN_DIR="$("$UV" tool dir --bin)"
LAUNCHER="$BIN_DIR/lexicon"
if [ ! -x "$LAUNCHER" ]; then
  echo "error: install seemed to succeed but the launcher is missing: $LAUNCHER" >&2
  exit 1
fi
if [ "$#" -gt 0 ]; then
  exec "$LAUNCHER" setup "$@"
else
  exec "$LAUNCHER" setup
fi
