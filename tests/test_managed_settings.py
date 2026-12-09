"""The Claude Code managed settings the workbench image ships.

The commands in the sandbox's excludedCommands are the ones that need the gh
broker, the ssh-agent or the L2 engine, whose sockets the sandbox blocks.
Dropping one sends it back inside, where it fails with an error that points
elsewhere (docs/LAYERS.md, "The coding agents").
"""

from __future__ import annotations

import json

import pytest
from conftest import REPO_ROOT

SETTINGS = REPO_ROOT / "images/workbench/claude/managed-settings.json"


def excluded():
    with open(SETTINGS, encoding="utf-8") as handle:
        return json.load(handle)["sandbox"]["excludedCommands"]


@pytest.mark.parametrize(
    "command",
    ["l2 *", "git *", "podman *", "gh *", "ssh-add -l", "airlock-worktree *", "adb *"],
)
def test_the_command_runs_outside_the_sandbox(command):
    assert command in excluded()


def test_session_start_notes_the_conversation():
    """host/workbench resumes the conversation this hook writes down.

    A /resume or /clear inside a session moves it to another conversation;
    without the note, attach would resume the one the session started with
    (docs/SESSIONS.md, "Lifecycle").
    """
    with open(SETTINGS, encoding="utf-8") as handle:
        entries = json.load(handle)["hooks"]["SessionStart"]
    commands = [hook["command"] for entry in entries for hook in entry["hooks"]]
    assert commands == ["/usr/local/libexec/workbench/conversation-note"]
    assert (REPO_ROOT / "images/workbench/bin/conversation-note").is_file()


@pytest.mark.parametrize(
    ("event", "action"), [("WorktreeCreate", "create"), ("WorktreeRemove", "remove")]
)
def test_claude_code_worktrees_go_through_the_hook(event, action):
    """Claude Code's own worktrees run `git worktree add` in the clone the
    agent is in, which a session mounts read only; the hook makes them in the
    session's clone instead (docs/SESSIONS.md)."""
    with open(SETTINGS, encoding="utf-8") as handle:
        entries = json.load(handle)["hooks"][event]
    commands = [hook["command"] for entry in entries for hook in entry["hooks"]]
    assert commands == [f"/usr/local/libexec/workbench/worktree-hook {action}"]
    assert (REPO_ROOT / "images/workbench/bin/worktree-hook").is_file()


def test_permission_checks_cannot_be_bypassed():
    """No level runs with permission checks skipped, unattended included: it
    uses Claude Code's auto mode (docs/MODES.md)."""
    with open(SETTINGS, encoding="utf-8") as handle:
        permissions = json.load(handle)["permissions"]
    assert permissions["disableBypassPermissionsMode"] == "disable"


def test_the_sonarqube_mcp_server_is_denied():
    """SonarQube for IDE's AI Integrations can write a `sonarqube` MCP server,
    with the connection's token, into ~/.claude.json on a click. The managed
    denylist blocks it in every scope (docs/LAYERS.md, "SonarQube for IDE")."""
    with open(SETTINGS, encoding="utf-8") as handle:
        denied = json.load(handle)["deniedMcpServers"]
    assert {"serverName": "sonarqube"} in denied


def test_managed_settings_turn_the_server_classifier_off():
    """The managed settings set CLAUDE_CODE_AUTO_MODE_SERVER to 0.

    This reads the configuration only. Why it is set, and how the image build
    checks the pinned CLI still knows the variable, is in docs/MODES.md.
    """
    with open(SETTINGS, encoding="utf-8") as handle:
        env = json.load(handle)["env"]
    assert env["CLAUDE_CODE_AUTO_MODE_SERVER"] == "0"
