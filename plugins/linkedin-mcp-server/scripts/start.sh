#!/bin/sh
# Starts the LinkedIn server for the Claude plugin on macOS and Linux:
#   start.sh <package>@<version> [server arguments]
# Uses the uv already on the machine, else downloads a private copy into the
# plugin's data directory, which plugin updates keep. stdout is the MCP
# channel, so everything said here goes to stderr.
set -eu

UV_VERSION=0.11.0
data="${LINKEDIN_PLUGIN_DATA:-$HOME/.linkedin-mcp/plugin}"

# An app started from the Dock does not have the shell's PATH.
PATH="$PATH:$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$data/uv"
export PATH

if ! command -v uvx >/dev/null 2>&1; then
  echo "linkedin: first start, downloading uv $UV_VERSION" >&2
  mkdir -p "$data"
  installer="$data/uv-installer.sh"
  curl -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" -o "$installer" >&2
  UV_UNMANAGED_INSTALL="$data/uv" sh "$installer" >&2
  rm -f "$installer"
fi

exec uvx "$@"
