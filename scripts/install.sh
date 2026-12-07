#!/usr/bin/env sh
# Bootstrap installer for ai-wrap on macOS and Linux.
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/sharathchandrak/ai-wrap/main/scripts/install.sh | sh
# Flags:
#   --with-proxy   Install ai-wrap[proxy] (FastAPI + uvicorn failover gateway)
#   --from-git     Install from GitHub main instead of PyPI
set -eu

WITH_PROXY=0
FROM_GIT=0
SETUP_ARGS=""

for arg in "$@"; do
  case "$arg" in
    --with-proxy) WITH_PROXY=1 ;;
    --from-git) FROM_GIT=1 ;;
    *) SETUP_ARGS="$SETUP_ARGS $arg" ;;
  esac
done

if ! command -v git >/dev/null 2>&1; then
  echo "Error: git is required. Install Git first (e.g. 'brew install git' or 'apt install git')." >&2
  exit 1
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "Installing uv (Python package & tool runner)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
  export PATH
fi

PKG="ai-wrap"
if [ "$WITH_PROXY" -eq 1 ]; then
  PKG="ai-wrap[proxy]"
fi
if [ "$FROM_GIT" -eq 1 ]; then
  if [ "$WITH_PROXY" -eq 1 ]; then
    PKG="ai-wrap[proxy] @ git+https://github.com/sharathchandrak/ai-wrap.git"
  else
    PKG="git+https://github.com/sharathchandrak/ai-wrap.git"
  fi
fi

echo "Installing $PKG via uv..."
uv tool install --upgrade "$PKG"

echo "Running ai-wrap setup..."
# shellcheck disable=SC2086
exec ai-wrap setup $SETUP_ARGS
