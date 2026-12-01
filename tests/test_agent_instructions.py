"""The instructions the workbench gives each agent about a session's clones.

In a session the workspace's clones are read only, and an agent that reaches
for `git worktree add` (or Claude Code's own worktrees, which run it) fails
with "Read-only file system" before it finds airlock-worktree. Both agents'
instructions have to say so up front (docs/SESSIONS.md).
"""

from __future__ import annotations

import tomllib

import pytest
from conftest import REPO_ROOT

CLAUDE_MD = REPO_ROOT / "images/workbench/claude/CLAUDE.md"
CODEX_TOML = REPO_ROOT / "images/workbench/codex/managed_config.toml"


def claude_text():
    return CLAUDE_MD.read_text(encoding="utf-8")


def codex_text():
    with open(CODEX_TOML, "rb") as handle:
        return tomllib.load(handle)["developer_instructions"]


@pytest.mark.parametrize("text", [claude_text, codex_text], ids=["claude", "codex"])
def test_a_session_is_sent_to_airlock_worktree(text):
    body = " ".join(text().split())
    assert "clones are read only" in body
    assert "`airlock-worktree <repo> [<branch>]`" in body
    assert "`<repo>/.claude/worktrees/$AIRLOCK_SESSION`" in body
    assert "`git worktree add`" in body


def test_claude_is_told_its_own_worktrees_go_through_the_hook():
    body = " ".join(claude_text().split())
    assert "EnterWorktree" in body
    assert '`isolation: "worktree"`' in body
    assert "a managed hook makes them inside the session's clone" in body
