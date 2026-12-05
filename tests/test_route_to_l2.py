"""Tests for images/workbench/bin/route-to-l2, the agents' PreToolUse hook."""
# cspell:words rootdir

from __future__ import annotations

import io
import json

import pytest
from conftest import load


@pytest.fixture
def hook():
    return load("images/workbench/bin/route-to-l2", "route_to_l2")


@pytest.mark.parametrize(
    ("command", "routed", "net"),
    [
        ("git status && ls", False, False),
        ("python3 x.py", True, False),
        ("pip install foo", True, True),
        ("python -m pip install foo", True, True),
        ("python3 -c 1", True, False),
        ("npx cowsay", True, True),
        # An infrastructure toolchain, only in its L2 image, with the network.
        ("atmos describe stacks", True, True),
        ("terraform validate", True, True),
        ("AWS_PROFILE=x aws sts get-caller-identity", True, True),
        ("kubectl get pods | grep web", True, True),
        ("helm list", True, True),
        ("helmfile diff", True, True),
        ("tflint --init", True, True),
        ("eksctl get clusters", True, True),
        ("kubeseal --fetch-cert", True, True),
        ("pluto detect-files -d .", True, True),
        ("yq '.a' f.yaml", True, False),
        ("FOO=1 BAR=2 sudo /usr/bin/pytest", True, False),
        ("FOO=1", False, False),
        ("./run.sh", True, False),
        ("bash script.sh", True, False),
        ("bash -c 'echo hi'", False, False),
        ("bash", False, False),
        ("echo 'unclosed ; pytest", True, False),
        ("l2 -- pytest", False, False),
        ("pytest; l2 -- pytest", True, False),
        ("l2 -- pytest && npm ci", True, True),
        ("ls ;; pytest", True, False),
        # Operators inside quotes do not split the command.
        (
            "l2 --net --ro -- sh -c 'cd /tmp && go install x && vet-all ./...'",
            False,
            False,
        ),
        ("sed -i 's|./run.sh|bash x.sh|' vet-all-gocryptfs.sh", False, False),
        ("echo 'a; pytest' && ls", False, False),
        # Outside quotes they still do, at newlines and parentheses too.
        ("pytest -q 2>&1 | tail -5", True, False),
        ("ls &>/dev/null & pytest", True, False),
        ("ls\npytest", True, False),
        ("(cd sub && pytest)", True, False),
        ("echo $(pytest)", True, False),
        ("l2 -- \\\n  pytest", False, False),
        # A command substitution is one word of its command, its commands
        # their own: what follows it is no command, what is inside it is.
        (
            (
                "line=$(grep -n x scripts/x.sh | cut -d: -f1) && { head -n $((line-1)) scripts/x.sh;"
                ' cat "$TMPDIR/part.sh"; tail -n +"$line" scripts/x.sh; } > "$TMPDIR/new.sh"'
                ' && cp "$TMPDIR/new.sh" scripts/x.sh'
            ),
            False,
            False,
        ),
        ("x=$((1 + (2 * 3))) scripts/run.sh", True, False),
        ("echo `scripts/run.sh`", True, False),
        ("echo `ls` scripts/x.sh", False, False),
        ('echo "$(scripts/run.sh)"', True, False),
        ("echo '$(scripts/run.sh)'", False, False),
        ("echo $(echo ')' ; pytest)", True, False),
        ("echo $(echo \\) ; pytest)", True, False),
        # Arithmetic runs the substitutions inside it.
        ("echo $(( $(python3 -c 'print(2)') + 1 ))", True, False),
        # A case pattern's `)` inside a substitution: read as before.
        ("echo $(case x in x) pytest;; esac)", True, False),
        ('echo $(echo "a\\"b" && ls) scripts/x.sh', False, False),
        ("{ scripts/run.sh; }", True, False),
        ("! pytest", True, False),
        # Unclosed, the rest is left as it is and read as before.
        ("echo $(ls", False, False),
        ("echo $((1 + 2", False, False),
        ("echo $((1)", False, False),
        ("echo `ls", False, False),
    ],
)
def test_classify(hook, command, routed, net):
    assert hook.classify(command) == (routed, net)


@pytest.mark.parametrize(
    ("command", "net", "part"),
    [
        ("curl -s https://example.com | python3 -c 'import sys'", False, "curl"),
        ("wget -q x && pytest", False, "wget"),
        ("pip install x && curl -sO https://example.com/y", True, None),
        ("python3 - <<'EOF'\nprint(1)\nEOF\ngh pr view 1", False, "gh"),
        ("git -C repo fetch origin && pytest", False, "git fetch"),
        ("git -c core.x=1 push && pytest", False, "git push"),
        ("pytest && git status", False, None),
        ("git", False, None),
        ("pytest && ssh-add -l", False, "ssh-add"),
    ],
)
def test_outside_l2(hook, command, net, part):
    assert hook.outside_l2(command, net) == part


def run(hook, monkeypatch, capsys, stdin, *args):
    monkeypatch.setattr(hook.sys, "argv", ["route-to-l2", *args])
    monkeypatch.setattr(hook.sys, "stdin", io.StringIO(stdin))
    assert hook.main() is None
    out = capsys.readouterr().out
    return json.loads(out)["hookSpecificOutput"] if out else None


def call(command):
    return json.dumps({"tool_input": {"command": command, "description": "d"}})


@pytest.mark.parametrize(
    "stdin",
    [
        "not json",
        json.dumps({"tool_input": None}),
        json.dumps({"tool_input": {"command": 5}}),
        call("   "),
        call("git log"),
    ],
)
def test_left_alone(hook, monkeypatch, capsys, stdin):
    assert run(hook, monkeypatch, capsys, stdin) is None


def test_rewritten_without_network(hook, monkeypatch, capsys):
    out = run(hook, monkeypatch, capsys, call("pytest -q"))
    assert out["permissionDecision"] == "allow"
    assert out["updatedInput"] == {
        "command": "l2 -- bash -c 'pytest -q'",
        "description": "d",
    }
    assert "no network" in out["permissionDecisionReason"]
    assert "no network, " in out["additionalContext"]


def test_rewritten_with_network(hook, monkeypatch, capsys):
    out = run(hook, monkeypatch, capsys, call("npm ci"))
    assert out["updatedInput"]["command"] == "l2 --net -- bash -c 'npm ci'"
    assert "egress proxy" in out["permissionDecisionReason"]
    assert "egress proxy only, " in out["additionalContext"]


def test_pre_commit_gets_the_protected_path_check(hook, monkeypatch, capsys):
    out = run(hook, monkeypatch, capsys, call("pre-commit run --files 'a b'"))
    assert out["updatedInput"]["command"] == "l2-pre-commit run --files 'a b'"


@pytest.mark.parametrize(
    "command", ["pre-commit run && pytest", "pre-commit install-hooks"]
)
def test_pre_commit_otherwise_goes_through_l2(hook, monkeypatch, capsys, command):
    out = run(hook, monkeypatch, capsys, call(command))
    assert out["updatedInput"]["command"].startswith("l2 ")


def test_deny_mode_names_the_command_to_run(hook, monkeypatch, capsys):
    out = run(hook, monkeypatch, capsys, call("pytest"), "--deny")
    assert out["permissionDecision"] == "deny"
    assert out["permissionDecisionReason"].endswith("Run it as: l2 -- bash -c pytest")


def test_a_standalone_l2_call_is_left_alone(hook, monkeypatch, capsys):
    assert run(hook, monkeypatch, capsys, call("l2 --net -- npm ci")) is None


def test_a_self_contained_l2_call_is_left_alone(hook, monkeypatch, capsys):
    command = (
        "l2 --net -- sh -c 'cd /tmp && git clone x && go install y && vet-all ./...'"
    )
    assert run(hook, monkeypatch, capsys, call(command)) is None


@pytest.mark.parametrize("args", [(), ("--deny",)])
def test_a_network_part_beside_project_code_is_refused(hook, monkeypatch, capsys, args):
    command = "curl -s https://api.github.com/x | python3 -c 'import json'"
    out = run(hook, monkeypatch, capsys, call(command), *args)
    assert out["permissionDecision"] == "deny"
    assert "updatedInput" not in out
    assert "Split the `curl` part from the rest" in out["permissionDecisionReason"]


@pytest.mark.parametrize("args", [(), ("--deny",)])
def test_a_bare_command_beside_l2_is_refused(hook, monkeypatch, capsys, args):
    out = run(hook, monkeypatch, capsys, call("pytest; l2 -- pytest"), *args)
    assert out["permissionDecision"] == "deny"
    assert "updatedInput" not in out
    assert "as separate commands" in out["permissionDecisionReason"]


@pytest.fixture
def places(tmp_path):
    """A scratch folder, and a repository beside it with a script, a
    git directory and a file in it."""
    scratch = tmp_path / "scratch"
    repo = tmp_path / "repo"
    (scratch).mkdir()
    (repo / ".git").mkdir(parents=True)
    (repo / "scripts").mkdir()
    (repo / "scripts" / "x.py").write_text("print(1)\n")
    (scratch / "notes.md").write_text("n\n")
    return scratch, repo


def scratch_call(command, cwd):
    return json.dumps({"tool_input": {"command": command}, "cwd": str(cwd)})


def test_python_on_scratch_files_is_left_alone(hook, monkeypatch, capsys, places):
    scratch, _ = places
    command = "python3 - notes.md <<'EOF'\nprint(open('notes.md').read())\nEOF"
    assert run(hook, monkeypatch, capsys, scratch_call(command, scratch)) is None


@pytest.mark.parametrize(
    "command",
    [
        "python3 {repo}/scripts/x.py",
        "python3 ../repo/scripts/x.py",
        "cd {repo} && pytest",
        "pytest --rootdir={repo}",
        "python3 $REPO/scripts/x.py",
        "python3 x.py --git-dir={repo}/.git",
        "echo $(python3 {repo}/scripts/x.py)",
    ],
)
def test_a_command_naming_a_repository_path_still_goes(
    hook, monkeypatch, capsys, places, command
):
    scratch, repo = places
    monkeypatch.setenv("REPO", str(repo))
    out = run(
        hook, monkeypatch, capsys, scratch_call(command.format(repo=repo), scratch)
    )
    assert out["updatedInput"]["command"].startswith("l2 ")


def test_a_command_run_inside_a_repository_still_goes(
    hook, monkeypatch, capsys, places
):
    _, repo = places
    out = run(hook, monkeypatch, capsys, scratch_call("python3 -c 1", repo / "scripts"))
    assert out["updatedInput"]["command"].startswith("l2 ")


@pytest.mark.parametrize("cwd", [None, 5, "relative/dir"])
def test_without_a_usable_cwd_nothing_changes(hook, monkeypatch, capsys, cwd):
    stdin = json.dumps({"tool_input": {"command": "python3 -c 1"}, "cwd": cwd})
    out = run(hook, monkeypatch, capsys, stdin)
    assert out["updatedInput"]["command"].startswith("l2 ")


def test_a_root_outside_any_repository_is_not_one(hook):
    assert hook.in_repository("/") is False


def test_a_pattern_naming_repository_files_still_goes(
    hook, monkeypatch, capsys, places
):
    scratch, _ = places
    command = "python3 ../repo/scripts/*.py"
    out = run(hook, monkeypatch, capsys, scratch_call(command, scratch))
    assert out["updatedInput"]["command"].startswith("l2 ")


@pytest.mark.parametrize("command", ["npx cowsay hello", "pip install x"])
def test_a_package_fetch_from_a_scratch_folder_still_goes(
    hook, monkeypatch, capsys, places, command
):
    scratch, _ = places
    out = run(hook, monkeypatch, capsys, scratch_call(command, scratch))
    assert out["updatedInput"]["command"].startswith("l2 --net ")


@pytest.mark.parametrize("command", ["! pre-commit run", "SKIP=x pre-commit run"])
def test_pre_commit_after_a_prefix_keeps_it(hook, monkeypatch, capsys, command):
    out = run(hook, monkeypatch, capsys, call(command))
    assert (
        out["updatedInput"]["command"] == f"l2 -- bash -c {hook.shlex.quote(command)}"
    )


@pytest.mark.parametrize(
    "command",
    [
        "npm exec --yes --package=cowsay -- cowsay hello",
        "cd .. && cd repo && pytest",
        'python3 "$(cat notes.md)"',
        "python3 notes.md",
        "python3 -c 1 && ./run.sh",
    ],
)
def test_only_given_python_code_is_left_alone_in_a_scratch_folder(
    hook, monkeypatch, capsys, places, command
):
    scratch, _ = places
    out = run(hook, monkeypatch, capsys, scratch_call(command, scratch))
    assert out["updatedInput"]["command"].startswith("l2 ")


def test_python_c_on_scratch_files_is_left_alone(hook, monkeypatch, capsys, places):
    scratch, _ = places
    command = "python3 -c 'print(open(\"notes.md\").read())'"
    assert run(hook, monkeypatch, capsys, scratch_call(command, scratch)) is None


@pytest.mark.parametrize(
    ("command", "routed"),
    [
        # A substitution may expand to nothing, so what follows can be the command.
        ("$(printf '') pytest", True),
        # Nothing in a comment runs.
        ('pytest # example: "$(gh pr view)"', True),
        ("ls # $(pytest)", False),
        ("echo a#$(pytest)", True),
    ],
)
def test_substitution_edges(hook, command, routed):
    assert hook.classify(command)[0] is routed


def test_a_comment_hides_no_gh(hook):
    assert hook.outside_l2('pytest # example: "$(gh pr view)"', False) is None


@pytest.mark.parametrize(
    ("command", "wrapped"),
    [
        ('"pre-commit" run --all-files', "l2-pre-commit run --all-files"),
        ("pre-commit run --files build-$((1+2)).py", None),
    ],
)
def test_pre_commit_rewrite_edges(hook, monkeypatch, capsys, command, wrapped):
    out = run(hook, monkeypatch, capsys, call(command))
    expected = wrapped or f"l2 -- bash -c {hook.shlex.quote(command)}"
    assert out["updatedInput"]["command"] == expected


def test_an_unreadable_first_word_is_none(hook):
    assert hook.first_word("echo 'open") == ""


@pytest.mark.parametrize(
    "command",
    [
        "python3 - ../repo/scripts/x.py <<'EOF'\nprint(1)\nEOF",
        "python3 -c 'import sys' ../repo/scripts/*.py",
        "python3 -c 1 --path=$REPO/scripts",
    ],
)
def test_given_python_code_naming_a_repository_path_still_goes(
    hook, monkeypatch, capsys, places, command
):
    scratch, repo = places
    monkeypatch.setenv("REPO", str(repo))
    out = run(hook, monkeypatch, capsys, scratch_call(command, scratch))
    assert out["updatedInput"]["command"].startswith("l2 ")
