#!/bin/sh
# Starts the newest published LinkedIn server, for the Claude Desktop bundle
# and the Claude plugin on macOS and Linux. Arguments go to the server.
# Uses the uv already on the machine, else downloads a private copy. stdout is
# the MCP channel, so everything said here goes to stderr.
set -eu

PACKAGE=linkedin-mcp-server-suite@latest
UV_VERSION=0.11.0
uv_dir="${XDG_DATA_HOME:-$HOME/.local/share}/linkedin-mcp-server/uv"

# An app started from the Dock does not have the shell's PATH.
PATH="$PATH:$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$uv_dir"
export PATH

if ! command -v uvx >/dev/null 2>&1; then
  echo "linkedin: first start, downloading uv $UV_VERSION" >&2
  mkdir -p "$uv_dir"
  installer="$uv_dir/installer.sh"
  curl -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" -o "$installer" >&2
  UV_UNMANAGED_INSTALL="$uv_dir" sh "$installer" >&2
  rm -f "$installer"
fi

# A Mac without developer tools answers any use of its python3 with an install
# dialog, so our own uv brings its own Python.
if [ "$(command -v uvx)" = "$uv_dir/uvx" ]; then
  export UV_PYTHON_PREFERENCE=only-managed
fi

# Fetch the newest release, then start from what is on disk: without a network
# that is the release fetched last.
uvx --from "$PACKAGE" python -c "" >&2 ||
  echo "linkedin: could not check for a new version, starting the last one" >&2
exec uvx --offline "$PACKAGE" "$@"
