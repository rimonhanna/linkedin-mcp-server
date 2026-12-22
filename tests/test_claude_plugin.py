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
    entry = marketplace["plugins"][0]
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


def test_plugin_and_bundle_start_through_the_shared_script() -> None:
    plugin = _load_json(_PLUGIN_ROOT / ".claude-plugin" / "plugin.json")
    codex = _load_json(_PLUGIN_ROOT / ".mcp.json")["mcpServers"]["linkedin"]
    bundle = _load_json(_REPO_ROOT / "manifest.json")
    server = plugin["mcpServers"]["linkedin"]
    script = bundle["server"]["entry_point"]
    assert plugin["version"] == bundle["version"]
    assert server["args"][0] == "${CLAUDE_PLUGIN_ROOT}/scripts/start.sh"
    # Same name and server arguments as .mcp.json, which Claude reads first and
    # this entry replaces.
    assert server["args"][1:] == codex["args"][1:]
    assert _REPO_ROOT / script == _START
    assert bundle["server"]["mcp_config"]["args"] == ["${__dirname}/" + script]


def test_release_workflow_updates_verifies_and_commits_the_plugin() -> None:
    workflow = (_REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(
        encoding="utf-8"
    )
    path = "plugins/linkedin-mcp-server/.claude-plugin/plugin.json"
    assert workflow.count(path) == 3
    assert '"Claude plugin": [claude_plugin["version"]]' in workflow


# Prints what it was asked to run; "python" is the fetch of the newest release.
_FAKE_UVX = """#!/bin/sh
case "$*" in
  *" python "*) echo noise; exit ${FETCH_EXIT:-0} ;;
  *) echo "uvx $* [${UV_PYTHON_PREFERENCE:-default}]" ;;
esac
"""
# Writes an installer that puts uvx where uv's own does.
_FAKE_CURL = """#!/bin/sh
echo noise
while [ "$1" != -o ]; do shift; done
cat > "$2" <<'EOF'
echo noise
cp "$HOME/uvx" "$UV_UNMANAGED_INSTALL/uvx"
EOF
"""


@pytest.mark.skipif(sys.platform == "win32", reason="the script is POSIX sh")
@pytest.mark.parametrize(
    ("installed", "fetch_exit", "python"),
    [(True, "0", "default"), (False, "0", "only-managed"), (True, "2", "default")],
    ids=["own-uv", "no-uv", "offline"],
)
def test_start_script_starts_the_newest_release(
    tmp_path: Path, installed: bool, fetch_exit: str, python: str
) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (tmp_path / "uvx").write_text(_FAKE_UVX, encoding="utf-8")
    (tmp_path / "uvx").chmod(0o755)
    (fake_bin / "curl").write_text(_FAKE_CURL, encoding="utf-8")
    (fake_bin / "curl").chmod(0o755)
    if installed:
        (tmp_path / "uvx").rename(fake_bin / "uvx")
    # Machine-wide places may hold a real uv.
    script = _START.read_text(encoding="utf-8")
    script = script.replace(":/opt/homebrew/bin:/usr/local/bin", "")
    copy = tmp_path / "start.sh"
    copy.write_text(script, encoding="utf-8")

    result = subprocess.run(
        ["/bin/sh", str(copy), "--transport", "stdio"],
        env={
            "HOME": str(tmp_path),
            "PATH": f"{fake_bin}{os.pathsep}/usr/bin{os.pathsep}/bin",
            "FETCH_EXIT": fetch_exit,
        },
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    # Nothing but the server may write to stdout, the MCP channel.
    assert result.stdout == (
        f"uvx --offline linkedin-mcp-server-suite@latest --transport stdio [{python}]\n"
    )
    assert ("could not check" in result.stderr) is (fetch_exit != "0")
