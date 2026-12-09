"""Tests for images/workbench/bin/route-to-l2, the agents' PreToolUse hook."""
# cspell:words rootdir backquoted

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
        ("pytest && adb devices", False, "adb"),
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


@pytest.mark.parametrize(
    ("command", "routed"),
    [
        # A substitution may expand to nothing, so what follows can be the command.
        ("$(printf '') pytest", True),
        # Or be joined to the start of the command name.
        ("$(printf ./)scripts/run.sh", True),
        # A comment's text is still read, as before.
        ("ls # $(pytest)", True),
        # A case anywhere in a substitution: the rest is read as commands.
        ('echo "$(printf %s case; pytest)"', True),
        # A wrapper before the substitution, and what follows them both.
        ("env $(printf '') pytest", True),
        ("sudo env FOO=1 pytest", True),
        # A redirection before the command, its target a substitution or not.
        (">$(printf /tmp/result) pytest", True),
        ("> /tmp/result pytest", True),
        ("2>/dev/null pytest", True),
        ("2 >&1 pytest", True),
        ("exec >log", False),
        # Substitutions nested in double quotes keep their own quotes.
        ('echo $(echo "$(echo "$(pytest; echo ")")")")', True),
        # An escaped backquote does not end a backquoted substitution.
        (r"""echo $(echo `printf '\`'`; echo "$(pytest)")""", True),
        # And one nested in another is read once the escapes are dropped.
        (r"echo `echo \`pytest\``", True),
        # Inside double quotes the backslash before a " is dropped too.
        (
            r"""printf '%s\n' "`printf %s \"hello"; pytest; printf %s "world\"`" """,
            True,
        ),
        # Outside them it stays, and the " it escapes is no quote.
        (r"""echo `printf %s \"; echo "a; pytest; b"`""", False),
        # The target of a redirection after the command is no command.
        ("cat > scripts/x.sh", False),
    ],
)
def test_substitution_edges(hook, command, routed):
    assert hook.classify(command)[0] is routed


@pytest.mark.parametrize(
    ("command", "wrapped"),
    [
        ('"pre-commit" run --all-files', "l2-pre-commit run --all-files"),
        ("! pre-commit run", "! l2-pre-commit run"),
        (
            "L2_SKIP_HOOKS='lychee x' pre-commit run -a",
            "L2_SKIP_HOOKS='lychee x' l2-pre-commit run -a",
        ),
        # What the shell expands or redirects stays as written.
        (
            'L2_SKIP_HOOKS="$L2_SKIP_HOOKS" pre-commit run -a',
            'L2_SKIP_HOOKS="$L2_SKIP_HOOKS" l2-pre-commit run -a',
        ),
        (
            '! pre-commit run --files "$PWD/a.py"',
            '! l2-pre-commit run --files "$PWD/a.py"',
        ),
        ("! pre-commit run > out.txt", "! l2-pre-commit run > out.txt"),
        ("pre-commit run;", "l2-pre-commit run;"),
        ("pre-commit run --files build-$((1+2)).py", None),
        ('pre-commit run --files "${x@P}"', None),
        ("FOO=1 ./pre-commit run", None),
        ("env pre-commit run", None),
    ],
)
def test_pre_commit_rewrite_edges(hook, monkeypatch, capsys, command, wrapped):
    out = run(hook, monkeypatch, capsys, call(command))
    expected = wrapped or f"l2 -- bash -c {hook.shlex.quote(command)}"
    assert out["updatedInput"]["command"] == expected


@pytest.mark.parametrize(
    "command",
    [
        "pre-commit run 'open",
        # The word after an assignment glued to an operator is no command name.
        "MODE=1;pytest> pre-commit",
        "MODE=1;pytest",
        "MODE=1> pre-commit pytest",
    ],
)
def test_no_pre_commit_rewrite(hook, command):
    assert hook.pre_commit_rewrite(command) is None


@pytest.mark.parametrize(
    ("text", "end"),
    [
        # A substitution nested in double quotes has quotes of its own.
        ('echo "$(echo ")")") x', 18),
        ("a `)` b)", 7),
        (r"a `\`)` b)", 9),
        ("a $((1)) b)", 10),
        ("a $(b", None),
        ("a `b", None),
    ],
)
def test_closing(hook, text, end):
    assert hook._closing(text, 0) == end


def test_word_spans_keep_quotes_and_escapes(hook):
    command = 'a \'b c\'\t"d\\" e" f\\ g\n'
    assert [command[s:e] for s, e in hook.word_spans(command)] == [
        "a",
        "'b c'",
        '"d\\" e"',
        "f\\ g",
    ]
