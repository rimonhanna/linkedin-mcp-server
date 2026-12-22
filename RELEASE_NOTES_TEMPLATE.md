For an installation guide, refer to the [README](https://github.com/rimonhanna/linkedin-mcp-server/blob/main/README.md).

## 📦 Update MCP Bundle Installation
**For Claude Desktop users:**

→ [Download linkedin-mcp-server-v${VERSION}.mcpb](https://github.com/rimonhanna/linkedin-mcp-server/releases/download/v${VERSION}/linkedin-mcp-server-v${VERSION}.mcpb)

Then click the downloaded file to install in Claude Desktop.

> **Note:** Bundles from v4.38.0 on update themselves: quit and reopen Claude. Only an older bundle has to be replaced with this file, once.

## 🐍 Update PyPI Installation
**For users who installed the `linkedin-mcp-server-suite` package:**
```bash
uv tool upgrade linkedin-mcp-server-suite
# or
pipx upgrade linkedin-mcp-server-suite
```
uvx keeps using its cached copy; run `uvx linkedin-mcp-server-suite@latest` once to move to this version.

## 🍺 Update Homebrew Installation
```bash
brew upgrade linkedin-mcp-server-suite
```

## 🐳 Update Docker Installation
**For users with Docker-based MCP client configurations:**
```bash
docker pull rimonhanna/linkedin-mcp-server:latest
```
The `latest` tag will always point to the most recent release.
To pull this specific version, run:
```bash
docker pull rimonhanna/linkedin-mcp-server:${VERSION}
```
