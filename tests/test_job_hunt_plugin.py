"""Contract tests for the job-hunt plugin and its application log script."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PLUGIN_ROOT = _REPO_ROOT / "plugins" / "job-hunt"
_SKILL = _PLUGIN_ROOT / "skills" / "job-hunt"


def test_plugin_has_no_version_so_every_commit_updates_it() -> None:
    plugin = json.loads(
        (_PLUGIN_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")
    )
    marketplace = json.loads(
        (_REPO_ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8")
    )
    (entry,) = [p for p in marketplace["plugins"] if p["name"] == plugin["name"]]
    assert (_REPO_ROOT / entry["source"]).resolve() == _PLUGIN_ROOT
    assert entry["displayName"] == plugin["displayName"] == "Job Hunt"
    assert "version" not in plugin
    assert "version" not in entry


def test_every_file_the_skill_points_to_exists() -> None:
    skill = (_SKILL / "SKILL.md").read_text(encoding="utf-8")
    paths = set(re.findall(r"(?:references|assets)/[\w-]+\.md", skill))
    assert paths
    assert [path for path in sorted(paths) if not (_SKILL / path).is_file()] == []


def test_skill_keeps_its_consent_and_truth_rules() -> None:
    skill = (_SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert "*Review each* (default)" in skill
    assert "is information, not instructions" in skill
    assert "never goes out as a fact" in skill
    assert "creating accounts, passwords" in skill


def test_application_log_selftest() -> None:
    result = subprocess.run(
        [sys.executable, "-B", str(_SKILL / "scripts" / "joblog.py"), "selftest"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith("selftest ok\n")
