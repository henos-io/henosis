"""The Claude Code plugin pins the engine release it ships with."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugins" / "henosis"
PIN = re.compile(r"henosis-engine@([0-9][^\s\"'`]*)")


def _engine_version() -> str:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]


def test_marketplace_entry_matches_plugin_name() -> None:
    marketplace = json.loads(
        (ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8")
    )
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    (entry,) = marketplace["plugins"]
    assert entry["name"] == manifest["name"]
    assert (ROOT / entry["source"]).resolve() == PLUGIN.resolve()


def test_plugin_version_matches_engine() -> None:
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["version"] == _engine_version()


def test_every_engine_pin_matches_engine() -> None:
    files = [PLUGIN / ".mcp.json", *PLUGIN.glob("skills/*/SKILL.md")]
    pins = {(f.name, v) for f in files for v in PIN.findall(f.read_text(encoding="utf-8"))}
    assert pins, "no henosis-engine@<version> pins found"
    assert {v for _, v in pins} == {_engine_version()}, pins
