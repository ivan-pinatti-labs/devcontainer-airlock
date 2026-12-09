"""Tests for images/workbench/agent-policy/90-airlock.toml, the airlock's
overlay on agent-policy: the rules only the workbench needs, as written,
since agent-policy's render (not in this repository) turns them into
settings."""

from __future__ import annotations

import tomllib

import pytest
from conftest import REPO_ROOT

OVERLAY = REPO_ROOT / "images/workbench/agent-policy/90-airlock.toml"


def rule_for(command):
    """The overlay rule whose prefix starts `command`."""
    with open(OVERLAY, "rb") as f:
        rules = tomllib.load(f)["rule"]
    words = command.split()
    found = [r for r in rules if any(words[: len(p)] == p for p in r.get("prefix", []))]
    assert len(found) == 1, f"{command}: {len(found)} rules"
    return found[0]


@pytest.mark.parametrize(
    "command",
    ["adb devices", "adb logcat PKG", "adb screencap PKG x.png", "adb ui PKG"],
)
def test_looking_at_the_device_is_a_read(command):
    assert rule_for(command)["severity"] == "read"


@pytest.mark.parametrize(
    "command",
    [
        "adb install app.apk",
        "adb start PKG",
        "adb stop PKG",
        "adb input PKG tap 1 2",
        "adb uninstall PKG",
        "adb clear PKG",
    ],
)
def test_changing_the_device_asks_unless_unattended(command):
    rule = rule_for(command)
    assert rule["severity"] == "moderate"
    assert rule["modes"] == {"unattended": "low"}
