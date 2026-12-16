"""Keep .github/pin-only.yml in step with the pins it is meant to grade.

`Pin Only` (ivan-pinatti-labs/gh-actions) is what lets a dependency bot's
pull request merge with nobody reading it, and it grades only what
.github/pin-only.yml names. A script that gains an image pin Renovate moves,
a rule dropped from the file, or a pin rewritten into a shape its grammar
does not read would each send every bump of that pin back to a person
without anything saying so. These tests say so.

What the grammars accept and refuse is tested where they live, in
gh-actions (tests/test_pin_only_shell_image.py and
tests/test_pin_only_tag_commit.py there). This file checks only that this
repository's configuration points them at the right lines.
"""

from __future__ import annotations

import re
from itertools import pairwise
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG = yaml.safe_load((REPO_ROOT / ".github/pin-only.yml").read_text())

ANNOTATION = re.compile(r"^#\s*renovate:")
# The shape gh-actions' shell_image_pin reads: an assignment alone on its
# line, of an image pinned by tag and digest, bare or in double quotes.
SHELL_IMAGE_PIN = re.compile(
    r'^(?P<name>[A-Z][A-Z0-9_]*)=(?P<quote>"?)[A-Za-z0-9._/-]+:'
    r"[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}(?P=quote)[ \t]*$"
)
# Any annotated assignment, whatever its value: in a script, a `# renovate:`
# annotation only ever sits above an image pin, so one that lost its digest
# or its tag is still found here and then fails the shape check below.
LOOSE_IMAGE_ASSIGNMENT = re.compile(r'^[A-Z][A-Z0-9_]*="?[^\s"]+')
# agent-policy's `ARG AGENT_POLICY_REF=<tag>@<commit>`, for arg_tag_commit.
ARG_TAG_COMMIT = re.compile(
    r"^ARG [A-Z][A-Z0-9_]*=v?[0-9][0-9A-Za-z.+_-]*@[0-9a-f]{40}$"
)

SCRIPT_DIRS = ("scripts", "host")


def annotated_lines(path: Path) -> list[str]:
    """The lines that directly follow a `# renovate:` annotation."""
    lines = path.read_text().splitlines()
    return [
        line for before, line in pairwise(lines) if ANNOTATION.match(before.strip())
    ]


def scripts_with_image_pins() -> set[str]:
    """Every script under scripts/ and host/ with an annotated image pin."""
    found = set()
    for directory in SCRIPT_DIRS:
        for path in sorted((REPO_ROOT / directory).iterdir()):
            if not path.is_file():
                continue
            try:
                lines = annotated_lines(path)
            except UnicodeDecodeError:
                continue
            if any(LOOSE_IMAGE_ASSIGNMENT.match(line) for line in lines):
                found.add(str(path.relative_to(REPO_ROOT)))
    return found


def rule_grammars(path: str) -> list[str]:
    """The grammar names of the first rule matching path, as Pin Only picks it."""
    for rule in CONFIG["rules"]:
        match = rule["path"]
        if (
            (match.endswith("/") and path.startswith(match))
            or (match.startswith("*") and path.endswith(match[1:]))
            or path == match
        ):
            return [g if isinstance(g, str) else g["name"] for g in rule["grammars"]]
    return []


def arg_source_annotations(path: str) -> list[str]:
    return [
        annotation
        for source in CONFIG.get("arg_sources", [])
        if source["file"] == path
        for annotation in source["annotations"]
    ]


FROM_DIGEST_PIN = re.compile(r"^FROM\s+(?:--\S+\s+)*(?P<ref>\S+)@sha256:[0-9a-f]{64}\b")


def image_name(ref: str) -> str:
    """An image reference without its tag: `ubuntu:26.04` is `ubuntu`."""
    head, slash, last = ref.rpartition("/")
    return head + slash + last.partition(":")[0]


def images_pinned_in_dockerfiles() -> set[str]:
    """Every image a Dockerfile under images/ pulls in FROM by digest."""
    return {
        image_name(match["ref"])
        for path in sorted(REPO_ROOT.glob("images/*/Dockerfile"))
        for line in path.read_text().splitlines()
        if (match := FROM_DIGEST_PIN.match(line))
    }


def test_image_age_history_trusts_only_images_pinned_here() -> None:
    # Pin Only dates a listed image by its config history when its `created`
    # is the epoch; that trust is for an image this repository pins, so it
    # does not outlive the pin.
    trusted = CONFIG.get("image_age_history", [])
    assert "docker.io/library/ubuntu" in trusted
    assert set(trusted) <= images_pinned_in_dockerfiles()


def test_image_name_drops_only_the_tag() -> None:
    assert image_name("docker.io/library/ubuntu:26.04") == "docker.io/library/ubuntu"
    assert image_name("localhost:5000/base:1") == "localhost:5000/base"
    assert image_name("ubuntu") == "ubuntu"


def test_there_are_script_pins_to_check() -> None:
    # Guards the discovery below: an empty set would pass every test vacuously.
    assert scripts_with_image_pins() >= {
        "scripts/build-images.sh",
        "host/workbench",
        "host/scrub",
    }


def test_every_script_pin_is_graded_by_shell_image_pin() -> None:
    for path in sorted(scripts_with_image_pins()):
        assert path in CONFIG["allowed_paths"], f"{path} is not in allowed_paths"
        assert rule_grammars(path) == ["shell_image_pin"], (
            f"{path} is not graded by shell_image_pin alone"
        )
        assert r"^#\s*renovate:" in arg_source_annotations(path), (
            f"{path} is not an arg_sources file with the renovate annotation"
        )


def test_every_script_pin_has_the_shape_the_grammar_reads() -> None:
    for path in sorted(scripts_with_image_pins()):
        for line in annotated_lines(REPO_ROOT / path):
            if LOOSE_IMAGE_ASSIGNMENT.match(line):
                assert SHELL_IMAGE_PIN.match(line), (
                    f"{path}: {line!r} is an image pin shell_image_pin cannot read"
                )


def test_shell_image_pin_grades_only_files_that_hold_one() -> None:
    graded = {
        rule["path"]
        for rule in CONFIG["rules"]
        if "shell_image_pin"
        in [g if isinstance(g, str) else g["name"] for g in rule["grammars"]]
    }
    assert graded == scripts_with_image_pins()


def test_agent_policy_is_graded_by_arg_tag_commit() -> None:
    dockerfile = "images/workbench/Dockerfile"
    assert "arg_tag_commit" in rule_grammars(dockerfile)
    assert r"^#\s*renovate:" in arg_source_annotations(dockerfile)
    refs = [
        line
        for line in annotated_lines(REPO_ROOT / dockerfile)
        if line.startswith("ARG AGENT_POLICY_REF=")
    ]
    assert len(refs) == 1
    assert ARG_TAG_COMMIT.match(refs[0])


def package_rules(text: str) -> list[str]:
    """The text of each packageRules entry in a Renovate json5 config.

    Read as text: the test environment has no json5 parser. The entries hold
    only scalars and arrays, so each is one brace pair with none inside it.
    """
    section = text[text.index("\n  packageRules: [") :]
    # Comments out, both forms, so a rule commented away is not read as live.
    body = re.sub(r"/\*.*?\*/|//[^\n]*", "", section, flags=re.DOTALL)
    # json5 keys may be quoted; unquote them so a selector is always seen.
    body = re.sub(r"""(["'])([A-Za-z_$][\w$]*)\1\s*:""", r"\2:", body)
    return re.findall(r"\{[^{}]*\}", body)


def rule_values(rule: str, key: str) -> list[str] | None:
    """The strings a packageRules entry lists under key, or None without it."""
    found = re.search(rf"\b{key}: \[([^\]]*)\]", rule)
    return None if found is None else re.findall(r'"([^"]+)"', found[1])


def digest_grants(text: str) -> set[str]:
    """The files whose custom.regex digest bumps a config lets merge unattended.

    A grant narrowed by any other selector (a package name, a dependency
    name, a current value) covers only part of a file, so it does not count.
    Renovate applies the rules in order and a later value wins, so a later
    rule that may match and turns automerge off takes the file back out.
    """
    granted: set[str] = set()
    for rule in package_rules(text):
        selectors = set(re.findall(r"\b(match[A-Za-z]+):", rule))
        files = rule_values(rule, "matchFileNames")
        if (
            selectors == {"matchManagers", "matchFileNames", "matchUpdateTypes"}
            and rule_values(rule, "matchManagers") == ["custom.regex"]
            and rule_values(rule, "matchUpdateTypes") == ["digest"]
            and "automerge: true" in rule
            and 'addLabels: ["automerge"]' in rule
        ):
            granted |= set(files or [])
        elif "automerge: false" in rule and all(
            values is None or wanted in values
            for values, wanted in (
                (rule_values(rule, "matchManagers"), "custom.regex"),
                (rule_values(rule, "matchUpdateTypes"), "digest"),
            )
        ):
            granted -= granted if files is None else set(files)
    return granted


def test_every_script_pin_digest_merges_unattended() -> None:
    # digest is an update type of its own, which the patch and minor grant
    # does not match: a script pin without this grant gets no `automerge`
    # label, bot-auto-merge never approves it, and a rebuild of the same tag
    # waits for a person.
    granted = digest_grants((REPO_ROOT / ".github/renovate.json5").read_text())
    missing = scripts_with_image_pins() - granted
    assert not missing, f"no digest automerge grant for {sorted(missing)}"


GRANT = """
    {
      matchManagers: ["custom.regex"],
      matchFileNames: ["a.sh", "b.sh"],
      matchUpdateTypes: ["digest"],
      automerge: true,
      addLabels: ["automerge"],
    },
"""


def config(*rules: str) -> str:
    return "{\n  packageRules: [" + "".join(rules) + "  ],\n}\n"


def test_digest_grants_reads_a_plain_grant() -> None:
    assert digest_grants(config(GRANT)) == {"a.sh", "b.sh"}


def test_digest_grants_drops_a_file_a_later_rule_turns_off() -> None:
    denial = """
    {
      matchManagers: ["custom.regex"],
      matchFileNames: ["a.sh"],
      matchUpdateTypes: ["digest"],
      automerge: false,
    },
"""
    assert digest_grants(config(GRANT, denial)) == {"b.sh"}
    # Before the grant it is overridden by the grant, so both stay.
    assert digest_grants(config(denial, GRANT)) == {"a.sh", "b.sh"}


def test_digest_grants_drops_every_file_for_an_unscoped_denial() -> None:
    denial = '\n    {\n      matchUpdateTypes: ["digest"],\n      automerge: false,\n    },\n'
    assert digest_grants(config(GRANT, denial)) == set()


def test_digest_grants_keeps_files_a_later_rule_cannot_match() -> None:
    other_manager = """
    {
      matchManagers: ["dockerfile"],
      matchUpdateTypes: ["digest"],
      automerge: false,
    },
"""
    other_type = """
    {
      matchFileNames: ["a.sh"],
      matchUpdateTypes: ["major"],
      automerge: false,
    },
"""
    assert digest_grants(config(GRANT, other_manager, other_type)) == {"a.sh", "b.sh"}


def test_digest_grants_ignores_a_narrowed_or_commented_grant() -> None:
    narrowed = GRANT.replace(
        "automerge: true,", 'automerge: true,\n      "matchPackageNames": ["x"],'
    )
    assert digest_grants(config(narrowed)) == set()
    assert digest_grants(config("\n    /*" + GRANT + "    */\n")) == set()
    assert (
        digest_grants(
            config("".join(f"    // {line}\n" for line in GRANT.splitlines()))
        )
        == set()
    )
