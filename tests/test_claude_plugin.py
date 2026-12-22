"""Contract tests for the Claude plugin package and its start script."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PLUGIN_ROOT = _REPO_ROOT / "plugins" / "linkedin-mcp-server"
_START = _PLUGIN_ROOT / "scripts" / "start.sh"


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_marketplace_resolves_the_plugin() -> None:
    marketplace = _load_json(_REPO_ROOT / ".claude-plugin" / "marketplace.json")
    (entry,) = marketplace["plugins"]
    plugin = _REPO_ROOT / entry["source"] / ".claude-plugin" / "plugin.json"
    manifest = _load_json(plugin)
    bundle = _load_json(_REPO_ROOT / "manifest.json")
    assert manifest["name"] == entry["name"]
    # Listed under the same name and icon as the Desktop bundle.
    assert manifest["displayName"] == bundle["display_name"]
    assert entry["displayName"] == bundle["display_name"]
    assert (_PLUGIN_ROOT / manifest["icon"]).read_bytes() == (
        _REPO_ROOT / bundle["icon"]
    ).read_bytes()


def test_plugin_version_and_package_match_the_release() -> None:
    plugin = _load_json(_PLUGIN_ROOT / ".claude-plugin" / "plugin.json")
    codex = _load_json(_PLUGIN_ROOT / ".mcp.json")["mcpServers"]["linkedin"]
    released = _load_json(_REPO_ROOT / "manifest.json")["version"]
    server = plugin["mcpServers"]["linkedin"]
    assert plugin["version"] == released
    assert server["args"][0] == "${CLAUDE_PLUGIN_ROOT}/scripts/start.sh"
    # Same name and same arguments as .mcp.json, which Claude reads first and
    # this entry replaces.
    assert server["args"][1:] == codex["args"]
    assert server["args"][1] == f"linkedin-mcp-server-suite@{released}"


def test_release_workflow_updates_verifies_and_commits_the_plugin() -> None:
    workflow = (_REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(
        encoding="utf-8"
    )
    path = "plugins/linkedin-mcp-server/.claude-plugin/plugin.json"
    assert workflow.count(path) == 3
    assert '"Claude plugin": [claude_plugin["version"]]' in workflow


@pytest.mark.skipif(sys.platform == "win32", reason="the script is POSIX sh")
@pytest.mark.parametrize("installed", [True, False])
def test_start_script_runs_uvx_and_keeps_stdout_clean(
    tmp_path: Path, installed: bool
) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    data = tmp_path / "data"
    uvx = '#!/bin/sh\necho "uvx $*"\n'
    if installed:
        (fake_bin / "uvx").write_text(uvx, encoding="utf-8")
    # A curl that writes an installer, which writes uvx where uv's own does.
    (fake_bin / "curl").write_text(
        "#!/bin/sh\necho noise\n"
        'while [ "$1" != -o ]; do shift; done\n'
        "cat > \"$2\" <<'EOF'\n"
        'echo noise; mkdir -p "$UV_UNMANAGED_INSTALL"\n'
        'printf \'#!/bin/sh\\necho "uvx $*"\\n\' > "$UV_UNMANAGED_INSTALL/uvx"\n'
        'chmod +x "$UV_UNMANAGED_INSTALL/uvx"\n'
        "EOF\n",
        encoding="utf-8",
    )
    for tool in fake_bin.iterdir():
        tool.chmod(0o755)

    script = _START.read_text(encoding="utf-8")
    # Machine-wide places may hold a real uv.
    script = script.replace(":/opt/homebrew/bin:/usr/local/bin", "")
    copy = tmp_path / "start.sh"
    copy.write_text(script, encoding="utf-8")
    env = {
        "HOME": str(tmp_path),
        "PATH": f"{fake_bin}{os.pathsep}/usr/bin{os.pathsep}/bin",
        "LINKEDIN_PLUGIN_DATA": str(data),
    }
    result = subprocess.run(
        ["/bin/sh", str(copy), "pkg@1.2.3", "--transport", "stdio"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    # curl's own stdout goes nowhere near the MCP channel either.
    assert result.stdout == "uvx pkg@1.2.3 --transport stdio\n"
    assert (data / "uv" / "uvx").exists() is not installed
