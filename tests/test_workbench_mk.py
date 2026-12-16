"""Which Claude Code make targets in host/workbench.mk have voice.

Every claude target passes VOICE through as WORKBENCH_VOICE (VOICE=0 turns
it off for one run), the unattended ones included: a run is often started
with someone still at the keyboard. Only the plain ones force it off. The
recipes are read as text rather than run, because neither container `make
coverage` runs the tests in has make, and a recipe is one line to check.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

WORKBENCH_MK = Path(__file__).resolve().parents[1] / "host/workbench.mk"

# `name:` opening a rule (not `name :=` or `name ?=`), and the account
# targets' `claude-$(1)-...` spelled as they are inside the define.
RULE = re.compile(r"^(?P<target>[\w$().-]+):(?!=)")

# What starts a session with voice when VOICE says so: `$(VOICE)`, or
# `$$(VOICE)` inside the account define, which eval turns into `$(VOICE)`.
VOICE_FROM_VOICE = re.compile(r"^@WORKBENCH_VOICE=\$\$?\(VOICE\) ")


def recipes() -> dict[str, str]:
    """Each rule's first recipe line, by target."""
    found: dict[str, str] = {}
    target = None
    for line in WORKBENCH_MK.read_text().splitlines():
        if match := RULE.match(line):
            target = match["target"]
        elif line.startswith("\t") and target is not None:
            found.setdefault(target, line.strip())
    return found


@pytest.mark.parametrize(
    "target",
    [
        "claude",
        "claude-remote",
        "claude-supervised",
        "claude-unattended",
        "claude-$(1)",
        "claude-$(1)-remote",
        "claude-$(1)-supervised",
        "claude-$(1)-unattended",
    ],
)
def test_voice_follows_voice(target: str) -> None:
    recipe = recipes()[target]
    assert VOICE_FROM_VOICE.match(recipe), recipe


@pytest.mark.parametrize("target", ["claude-plain", "claude-$(1)-plain"])
def test_plain_has_no_voice(target: str) -> None:
    assert recipes()[target].startswith("@WORKBENCH_VOICE=0 ")


def test_unattended_is_still_unattended() -> None:
    """The voice change kept the level, the hours and the cap's arguments."""
    for target in ("claude-unattended", "claude-$(1)-unattended"):
        recipe = recipes()[target]
        assert "--level unattended" in recipe
        assert "HOURS_ARG)" in recipe


def test_scrub_list_flags_take_exactly_1() -> None:
    """ALL and FILES give their flag only for the value 1, so a repository's
    own variable of that name (a list of files, say, or "1 2") does not.
    Checked with make itself in the PR that added it; neither container
    `make coverage` runs has make, so here the text stands in."""
    assert recipes()["scrub-list"] == (
        "@$(WORKBENCH) scrub list $(call scrub_flag,$(ALL),--all) $(call scrub_flag,$(FILES),--files)"
    )
    text = WORKBENCH_MK.read_text()
    assert "scrub_flag = $(if $(filter 1,$(1)),$(if $(word 2,$(1)),,$(2)))\n" in text


@pytest.mark.parametrize("target, check", [("scrub", ""), ("scrub-check", " --check")])
def test_scrub_dir_gives_dir_only_when_set(target: str, check: str) -> None:
    """SCRUB_DIR adds --dir with the folder quoted from the environment,
    and nothing when it is unset or empty (make's $(if) is false for an
    empty value). Text stands in for make, as above."""
    assert recipes()[target] == (
        f'@$(WORKBENCH) scrub{check} $(if $(ENTROPY),--entropy) $(if $(SCRUB_DIR),--dir "$$SCRUB_DIR")'
    )
    text = WORKBENCH_MK.read_text()
    assert "\nSCRUB_DIR ?=\n" in text and "\nexport ID SCRUB_DIR\n" in text


def test_scrub_show_takes_the_ids_from_the_environment() -> None:
    """ID reaches show as the exported variable, so several ids split into
    arguments, and no ID stops make with how to give one. Text stands in for
    make, as above."""
    assert recipes()["scrub-show"] == (
        '@$(WORKBENCH) scrub show $(if $(ID),$$ID,$(error which secret? ID=<n>, several as ID="3 5"))'
    )
    assert " scrub-show " in WORKBENCH_MK.read_text().splitlines()[19]


@pytest.mark.parametrize("action", ["start", "restart", "stop"])
def test_adb_broker_targets_call_their_command(action: str) -> None:
    """Each adb-broker-<action> runs host/workbench <action>-adb-broker, is
    phony, and is in the help. Text stands in for make, as above."""
    target = f"adb-broker-{action}"
    assert recipes()[target] == f"@$(WORKBENCH) {action}-adb-broker"
    lines = WORKBENCH_MK.read_text().splitlines()
    assert f" {target}" in lines[19]
    assert any(line.lstrip("\t").startswith(f"'  {target} ") for line in lines)


def update_recipe(target: str) -> tuple[str, list[str]]:
    """A rule's prerequisites and every line of its recipe."""
    lines = WORKBENCH_MK.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"{target}:"))
    steps = []
    for line in lines[start + 1 :]:
        if not line.startswith("\t"):
            break
        steps.append(line.strip())
    return lines[start].split(":", 1)[1].strip(), steps


def test_update_pulls_the_clone_then_the_images_then_restarts() -> None:
    """workbench-update pulls the airlock clone this file is in, fast forward
    only, before anything restarts; the steps are chained with &&, so a
    failed one stops the rest even under an including Makefile's .ONESHELL,
    and the steps after the git pull run the pulled host/workbench. Text
    stands in for make, as above."""
    assert update_recipe("workbench-update") == (
        "",
        [
            '@$(WORKBENCH_GIT) -C "$(dir $(WORKBENCH))" pull --ff-only && \\',
            "$(WORKBENCH) pull && \\",
            "$(WORKBENCH) down && \\",
            "$(WORKBENCH) up",
        ],
    )


def test_update_pulls_with_no_inherited_repository_variables() -> None:
    """The variables host/workbench clears, cleared for the git pull too, so
    a hook's GIT_DIR cannot point it at another repository."""
    workbench = WORKBENCH_MK.with_name("workbench").read_text()
    cleared = re.search(r"^unset (GIT_.*)$", workbench, re.MULTILINE)
    assert cleared, "host/workbench no longer clears git's variables"
    line = next(
        line
        for line in WORKBENCH_MK.read_text().splitlines()
        if line.startswith("WORKBENCH_GIT := ")
    )
    assert line == (
        "WORKBENCH_GIT := env "
        + " ".join(f"-u {name}" for name in cleared[1].split())
        + " git"
    )


def test_update_all_restarts_the_shared_services_after_the_update() -> None:
    """workbench-update-all is workbench-update, then restart-shared, once
    the workspace is back up. Text stands in for make, as above."""
    assert update_recipe("workbench-update-all") == (
        "workbench-update",
        ["@$(WORKBENCH) restart-shared"],
    )


@pytest.mark.parametrize("target", ["workbench-update", "workbench-update-all"])
def test_update_targets_are_phony_and_in_the_help(target: str) -> None:
    lines = WORKBENCH_MK.read_text().splitlines()
    assert f" {target} " in lines[19]
    assert any(line.lstrip("\t").startswith(f"'  {target} ") for line in lines)


def test_account_targets_come_from_the_usable_accounts() -> None:
    """The account targets and their help rows come from `host/workbench
    accounts` (the usable names only), in a variable of their own, never
    WORKBENCH_ACCOUNTS: make would export the filtered list in its place,
    and the launcher would no longer see, and name, the others. Text stands
    in for make, as above."""
    lines = WORKBENCH_MK.read_text().splitlines()
    assert (
        "WORKBENCH_ACCOUNT_TARGETS := $(shell $(WORKBENCH) accounts 2>/dev/null)"
        in lines
    )
    loops = [line for line in lines if "$(foreach a," in line]
    assert len(loops) == 2, loops
    assert any("printf" in line for line in loops)
    assert any("$(eval $(call workbench_account,$(a)))" in line for line in loops)
    assert all("$(foreach a,$(WORKBENCH_ACCOUNT_TARGETS)," in line for line in loops)
    assert not any(
        re.match(r"^\s*(export\s+)?WORKBENCH_ACCOUNTS\s*[:?+]?=", line)
        for line in lines
    )
