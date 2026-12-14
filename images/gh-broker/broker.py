"""gh broker: run allowlisted gh commands for the workbench, holding the token.

Listens on a unix socket per session level (see below). Each connection
carries one JSON line: {"argv": [...], "cwd": "...", "stdin": "..."}. The
reply is one JSON object: {"rc": int, "out": str, "err": str}. Every request
is logged to stdout with its level, so `podman logs gh-broker` is the record
of what the workbench did on GitHub.

The token comes from the GH_TOKEN environment variable, which the host
passes as a podman secret and which never leaves this container. Owners can
have tokens of their own (GH_BROKER_TOKENS, see read_tokens), and then each
request runs with the token of the owner it names, or of the repository gh
picks in the folder it came from. Refused:
anything not in /etc/gh-broker/allowlist.json, any repository or owner
outside the allowed owners (-R, --owner, a URL, a search qualifier), flags
that read a file (a release's assets and a workflow input read from @path
too), an argument grouping short flags (`-dF`, see grouped below), `pr
merge --admin`, `pr close --delete-branch`, and every `gh api` write
except replying to a review comment and the GraphQL mutations the
allowlist names (resolving a review thread). The exception: the read only commands under public_reads,
and `gh api` GETs under repos/, may name a repository outside the owners
when GitHub says it is public.

One command is the broker's own rather than gh's: `wait pr`, a bounded wait
on a pull request's state (see wait_pr below). And `pr review`, at a level
that lists it, is only ever an approval of a dependency bot's pull request,
which the broker checks and sends itself (see bot_approval below).

One broker serves every session level (docs/MODES.md), each on a socket of
its own: GH_BROKER_DIR/<level>/gh.sock. The host mounts into a session only
its own level's folder, so the level a request is held to is the socket it
came in on, never anything the request says. allowlist.json is the hardened
list; allowlist.<level>.json adds to the level before it, so each level
allows everything the one before it does. The refusals written in the code
below (owners, files, --admin, --delete-branch, api writes) hold at every
level.
"""
import ipaddress
import json
import os
import re
import selectors
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse

ALLOW = json.load(open("/etc/gh-broker/allowlist.json"))
# The session levels, each allowing everything the one before it does.
LEVELS = ("hardened", "supervised", "unattended")
# The lists a level's override may add to, and the broker's own commands,
# the only ones broker_commands may name.
LIST_KEYS = ("commands", "public_reads", "broker_commands", "graphql_mutations", "upstream_issues")
OWN_COMMANDS = frozenset({"wait pr"})
# The commands that may post to a repository outside the owners (see
# upstream_args below).
UPSTREAM_COMMANDS = frozenset({"issue create", "issue comment", "issue edit"})
COMMAND_NAME = re.compile(r"^[a-z][a-z-]*( [a-z][a-z-]*)?$")
# The gh commands that print, set or plant a credential (`gh auth token`
# prints the broker's own), refused here at every level, whatever a list
# says: a list naming one stops the broker.
NEVER = frozenset({"auth", "secret", "ssh-key", "gpg-key"})
# The verbs a public read may have: the commands that only read. Every
# `gh search` command only reads, whatever its second word.
READ_VERBS = frozenset({"list", "view"})
READ_GROUPS = frozenset({"search"})


def is_read(command):
    """Whether a command (its one or two words) only reads."""
    words = command.split()
    return words[-1] in READ_VERBS or words[0] in READ_GROUPS


def read_override(level):
    """What allowlist.<level>.json adds to the level before it, by list, or
    nothing when there is no such file. Anything else in it (a key no list
    has, a value that is not a list of names) stops the broker, so a mistake
    there cannot pass for an empty override."""
    try:
        f = open(f"/etc/gh-broker/allowlist.{level}.json")
    except FileNotFoundError:
        return {}
    with f:
        override = json.load(f)
    if not isinstance(override, dict) or set(override) - {"comment", "add"}:
        raise ValueError(f"allowlist.{level}.json: only comment and add")
    add = override.get("add", {})
    if not isinstance(add, dict) or set(add) - set(LIST_KEYS):
        raise ValueError(f"allowlist.{level}.json: add holds only {', '.join(LIST_KEYS)}")
    for key, names in add.items():
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ValueError(f"allowlist.{level}.json: {key} is a list of names")
    return add


def level_policies():
    """Each level's lists: the hardened ones from allowlist.json, and every
    other level's, the level before it plus its override."""
    lists = {
        "commands": ALLOW["commands"],
        "public_reads": ALLOW.get("public_reads", []),
        "broker_commands": ALLOW.get("broker_commands", []),
        "graphql_mutations": ALLOW["api"].get("graphql_mutations", []),
        "upstream_issues": ALLOW.get("upstream_issues", []),
    }
    policies, current = {}, {key: frozenset(lists[key]) for key in LIST_KEYS}
    for level in LEVELS:
        add = {} if level == "hardened" else read_override(level)
        current = {key: current[key] | frozenset(add.get(key, [])) for key in LIST_KEYS}
        if not all(COMMAND_NAME.match(c) for c in current["commands"] | current["public_reads"]):
            raise ValueError(f"{level}: a command is its name, one or two words")
        if any(c.split()[0] in NEVER for c in current["commands"] | current["public_reads"]):
            raise ValueError(f"{level}: no list names {', '.join(sorted(NEVER))}: they handle credentials")
        # A public read reaches a repository outside the owners, so it has to
        # be one that writes nothing there.
        if not all(is_read(c) for c in current["public_reads"]):
            raise ValueError(f"{level}: a public read is a {' or '.join(sorted(READ_VERBS))} or search command")
        if not current["broker_commands"] <= OWN_COMMANDS:
            raise ValueError(f"{level}: broker_commands names only {', '.join(sorted(OWN_COMMANDS))}")
        # An issue post upstream is one of the commands the level takes at all.
        if not current["upstream_issues"] <= UPSTREAM_COMMANDS & current["commands"]:
            names = ", ".join(sorted(UPSTREAM_COMMANDS))
            raise ValueError(f"{level}: upstream_issues names only {names}, each among its commands")
        policies[level] = current
    return policies


POLICIES = level_policies()
# The GitHub owners (users or organizations) whose repositories the broker
# acts on: GH_BROKER_OWNERS from the host, comma separated, else the
# allowlist's own. None built in, so each installation names its own.
_OWNER_NAMES = [o.strip() for o in os.environ.get("GH_BROKER_OWNERS", "").split(",") if o.strip()] or ALLOW["owners"]
OWNER_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
OWNERS = tuple(o.lower() + "/" for o in _OWNER_NAMES if OWNER_NAME.match(o))

# The tokens. A fine grained token reaches the repositories of one owner, so
# an installation that works for several owners can give each its own:
# GH_BROKER_TOKENS lists them, comma separated, as OWNER=VARIABLE, the
# environment variable holding that owner's token (the host passes each as a
# podman secret). GH_TOKEN is the default, for every owner without a token
# of its own and for a request that names no owner the broker can tell.
TOKEN_VAR = re.compile(r"^GH_TOKEN_[A-Z0-9_]{1,64}$")


def read_tokens(environ):
    """(the default token or None, {owner/: token}) from `environ`, or
    ValueError saying what is wrong with GH_BROKER_TOKENS."""
    by_owner = {}
    for pair in environ.get("GH_BROKER_TOKENS", "").split(","):
        pair = pair.strip()
        if not pair:
            continue
        owner, sep, var = (part.strip() for part in pair.partition("="))
        key = owner.lower() + "/"
        if not sep or key not in OWNERS:
            raise ValueError(f"'{pair}' is not OWNER=VARIABLE for an owner in GH_BROKER_OWNERS")
        if not TOKEN_VAR.match(var) or not environ.get(var):
            raise ValueError(f"'{pair}' names no GH_TOKEN_<NAME> variable holding a token")
        if key in by_owner:
            raise ValueError(f"{owner} is given two tokens")
        by_owner[key] = environ[var]
    return environ.get("GH_TOKEN") or None, by_owner


def without_tokens(environ):
    """`environ` less every token, what gh runs with: each run is handed
    the one token it needs."""
    return {
        k: v for k, v in environ.items()
        if k not in ("GH_TOKEN", "GITHUB_TOKEN", "GH_BROKER_TOKENS", "GH_UPSTREAM_TOKEN")
        and not k.startswith("GH_TOKEN_")
    }


# Read by main() as the broker starts.
DEFAULT_TOKEN, OWNER_TOKENS = None, {}
BASE_ENV = without_tokens(os.environ)


def token_for(owner):
    """The token for `owner` (lower cased, with its trailing /). An owner
    outside the allowed ones is reached only by a public read, which any
    fine grained token can make: the default, else the own token of the
    first owner in GH_BROKER_OWNERS that has one."""
    if owner in OWNER_TOKENS:
        return OWNER_TOKENS[owner]
    return DEFAULT_TOKEN or next((OWNER_TOKENS[o] for o in OWNERS if o in OWNER_TOKENS), None)


def gh(args, owner=None, token=None, **kwargs):
    """subprocess.run of gh with `token`, else the token for `owner` (see
    token_for), and no other."""
    env = dict(BASE_ENV, GH_TOKEN=token or token_for(owner) or "")
    return subprocess.run(["gh", *args], env=env, **kwargs)


def repo_owner(repo):
    """The owner of owner/name, lower cased, with its trailing /."""
    return repo.split("/", 1)[0].lower() + "/"
# The folder holding a folder per level, each with that level's socket.
SOCK_DIR = os.environ.get("GH_BROKER_DIR", "/run/gh-broker")
REPO_FLAGS = ("-R", "--repo")
# gh search scopes to a user or organization with --owner, and to a
# repository with --repo, each repeatable and comma separated.
OWNER_FLAGS = ("--owner",)


URL = re.compile(r"(?:https?://)?(?:www\.)?github\.com/([^/\s]+)/", re.I)
# The same scopes written into a search query itself (`repo:x/y`, `org:x`,
# `user:x`), which gh passes through to GitHub unchanged.
QUALIFIER = re.compile(r"(?:^|[\s(])-?(repo|org|user|owner):([^\s()]+)", re.I)


def flag_values(argv, flags):
    """Every value given to one of these flags, as `--flag v`, `--flag=v` or,
    for a short flag, `-Rv` or `-R=v`, split at commas."""
    values = []
    for i, a in enumerate(argv):
        if a in flags:
            values.append(argv[i + 1] if i + 1 < len(argv) else "")
            continue
        for f in flags:
            if f.startswith("--") and a.startswith(f + "="):
                values.append(a.split("=", 1)[1])
            elif not f.startswith("--") and a.startswith(f) and len(a) > len(f):
                # pflag reads `-S=v` as `-S v`, dropping one `=`.
                value = a[len(f):]
                values.append(value[1:] if value.startswith("=") else value)
    return [v.strip() for value in values for v in value.split(",")]


def repos_ok(argv):
    # gh takes full URLs for pull requests, issues and repositories too
    # (`gh pr comment https://github.com/<owner>/<repo>/pull/1`), which name
    # a repository without -R.
    for a in argv:
        for owner in URL.findall(a):
            if not (owner.lower() + "/").startswith(OWNERS):
                return False
    if not all(v.lower().startswith(OWNERS) for v in flag_values(argv, REPO_FLAGS)):
        return False
    if not all(v.lower() + "/" in OWNERS for v in flag_values(argv, OWNER_FLAGS)):
        return False
    for kind, value in qualifiers(argv):
        if kind == "repo":
            if not value.startswith(OWNERS):
                return False
        elif value + "/" not in OWNERS:
            return False
    return True


# `gh issue list` and `gh pr list` take a search query too, and a `repo:`
# qualifier in it widens the read past the -R they name: repeated `repo:`
# qualifiers are OR'ed.
SEARCH_FLAGS = ("--search", "-S")


def qualifiers(argv):
    """Every scope qualifier in a search query of argv, as (kind, value)
    lower cased: in a gh search's own terms, and in a --search/-S value."""
    texts = argv[2:] if argv[:1] == ["search"] else []
    texts = texts + flag_values(argv, SEARCH_FLAGS)
    return [
        (kind.lower(), value.strip("\"'").lower())
        for text in texts
        for kind, value in QUALIFIER.findall(text)
    ]


# Read only commands that may also name a public repository outside the
# owners: following an upstream issue means reading someone else's
# repository. Writes stay held to the owners.
REPO_NAME = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")
URL_REPO = re.compile(r"(?:https?://)?(?:www\.)?github\.com/([^/\s]+)/([^/\s#?]+)", re.I)
# How long an answer to "is it public" is kept. A repository made private
# meanwhile stays readable for at most this long, with a token that could
# read it anyway.
PUBLIC_TTL = 600
_public = {}
_public_lock = threading.Lock()


def is_public(repo):
    """Whether GitHub says `repo` (owner/name) is public, asked with the
    token. Only an answer is kept; a failed lookup is asked again."""
    key = repo.lower()
    now = time.monotonic()
    with _public_lock:
        hit = _public.get(key)
    if hit and now - hit[1] < PUBLIC_TTL:
        return hit[0]
    try:
        p = gh(
            ["api", f"repos/{key}", "--jq", ".visibility"],
            repo_owner(key), capture_output=True, text=True, timeout=30,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    if p.returncode != 0:
        return False
    public = p.stdout.strip() == "public"
    with _public_lock:
        _public[key] = (public, now)
    return public


def plain_repo(repo):
    """`repo` is owner/name and nothing else: no host, no `.` or `..`."""
    return bool(REPO_NAME.match(repo)) and repo.split("/")[1] not in (".", "..")


def public_read_ok(argv, policy):
    """A read only command whose repositories outside the owners (named by
    -R, a URL or a repo: qualifier in its search) are all public. An org:,
    user: or owner: qualifier outside the owners names no one repository to
    check, so it is refused, as is an --owner flag naming one."""
    if " ".join(argv[:2]) not in policy["public_reads"]:
        return False
    owners = [o.strip().lower() for v in flag_values(argv, OWNER_FLAGS) for o in v.split(",")]
    if any(o + "/" not in OWNERS for o in owners):
        return False
    scopes = qualifiers(argv)
    if any(kind != "repo" and value + "/" not in OWNERS for kind, value in scopes):
        return False
    named = flag_values(argv, REPO_FLAGS) + ["/".join(m) for a in argv for m in URL_REPO.findall(a)]
    named += [value for kind, value in scopes if kind == "repo"]
    outside = [r for r in named if not r.lower().startswith(OWNERS)]
    return all(plain_repo(r) and is_public(r) for r in outside)


# cspell:words XDELETE Rowner Squery
# gh parses its flags with pflag, which reads `-abc` as `-a -b -c`, a flag
# that takes a value taking the rest of the argument: `-dF path` is
# --draft --body-file path, and `-iXDELETE` is --include --method DELETE.
# The checks here read a short flag only from an argument's first two
# characters, so an argument holding more than one flag is refused. The
# attached values they do read stay: -Rowner/repo, -Fpath, -Squery, and
# api's -XPOST and -fkey=value. Arguments after a bare `--` are checked
# too: pflag takes a `--` given after a flag needing a value as that value,
# and reads the arguments after it as flags again.
ATTACHED = ("-R", "-F", "-S")
API_ATTACHED = ATTACHED + ("-X", "-f")


def grouped(argv):
    """The first argument that groups short flags (`-dF`), or None."""
    attached = API_ATTACHED if argv[:1] == ["api"] else ATTACHED
    for a in argv:
        if len(a) > 2 and a[0] == "-" and a[1].isalpha() and a[:2] not in attached:
            return a
    return None


# The gh api flags that take a value, given as the argument after them: that
# argument is the flag's, never the endpoint (`--jq .x path`).
API_VALUE_FLAGS = ("-q", "--jq", "-t", "--template", "--cache", "-p", "--preview")
REPLY = re.compile(r"^repos/([^/]+)/[^/]+/pulls/\d+/comments/\d+/replies$", re.I)


def mutation_fields(query):
    """The top level fields of a GraphQL mutation, the operations it runs.
    Aliases (`x: deleteRepository(...)`) are resolved to the real field, and
    string literals and argument lists are skipped. None when a fragment
    spread appears, which could hide an operation.

    The scan below only has to be right for the plain subset of GraphQL an
    allowed operation needs, so anything outside it is refused (None) rather
    than parsed: a `#` comment, which the server skips to the end of the line
    while a scan would still see its quotes; block strings and escapes; non
    ASCII; and string literals holding anything but identifier characters."""
    if not re.fullmatch(r"[\x20-\x7e\t\r\n]*", query):
        return None
    if "#" in query or "\\" in query or '"""' in query or query.count('"') % 2:
        return None
    if not all(re.fullmatch(r"[A-Za-z0-9_=+/.:-]*", s) for s in re.findall(r'"([^"]*)"', query)):
        return None
    m = re.search(r"\bmutation\b[^{]*\{", query)
    if m is None:
        return None
    names, depth, i, in_string = [], 1, m.end(), False
    token, alias_pending = "", False
    while i < len(query) and depth > 0:
        c = query[i]
        if in_string:
            # No escapes to skip: a query holding a backslash is refused above.
            if c == '"':
                in_string = False
        elif c == '"':
            in_string = True
        elif c in "{(":
            if depth == 1 and token:
                names.append(token)
            token, alias_pending = "", False
            depth += 1
        elif c in "})":
            if depth == 1 and token:
                names.append(token)
            token = ""
            depth -= 1
        elif depth == 1:
            if c.isalnum() or c == "_":
                token += c
            elif c == ":":
                token, alias_pending = "", True
            elif c == ".":
                return None
            elif token and not alias_pending:
                names.append(token)
                token = ""
            elif token and alias_pending:
                alias_pending = False
        i += 1
    return names


def parse_api(argv):
    """A gh api call's (method, path, fields), or None when it uses a flag
    the broker never takes: another host, custom headers, or a request body
    read from a file."""
    rest = argv[1:]
    method = None
    path = None
    fields = []
    i = 0
    while i < len(rest):
        a = rest[i]
        if a in ("--hostname", "-H", "--header", "--input") or a.startswith(
            ("--hostname=", "--header=", "--input=", "-H")
        ):
            return None
        # Combined short forms, -XPOST and -fbody=..., split into flag and
        # value, which pflag reads without one leading `=` (-X=GET).
        if len(a) > 2 and a[:2] in ("-X", "-f", "-F") and not a.startswith("--"):
            value = a[3:] if a[2] == "=" else a[2:]
            rest = rest[:i] + [a[:2], value] + rest[i + 1:]
            a = rest[i]
        if a in ("-X", "--method"):
            method = rest[i + 1].upper() if i + 1 < len(rest) else ""
            i += 2
            continue
        if a.startswith("--method="):
            method = a.split("=", 1)[1].upper()
        elif a in ("-f", "-F", "--field", "--raw-field"):
            fields.append(rest[i + 1] if i + 1 < len(rest) else "")
            i += 2
            continue
        elif a.startswith(("--field=", "--raw-field=")):
            fields.append(a.split("=", 1)[1])
        elif a in API_VALUE_FLAGS:
            i += 2
            continue
        elif path is None and not a.startswith("-"):
            path = a.lstrip("/")
        i += 1
    return method, path, fields


def api_parts(argv):
    """(method, path, fields) of a `gh api` command line, or None when it
    asks for another host, custom headers or a body read from a file, or
    names no path."""
    parsed = parse_api(argv)
    return None if parsed is None or parsed[1] is None else parsed


def api_ok(argv, policy):
    parts = api_parts(argv)
    if parts is None:
        return False
    method, path, fields = parts
    # A field value of @file reads it from a file here, in the broker.
    if any("=@" in f or f.startswith("@") for f in fields):
        return False
    if path == "graphql":
        query = " ".join(fields)
        if not re.search(r"\bmutation\b", query):
            return True
        # One mutation, running exactly one allowed operation.
        if len(re.findall(r"\bmutation\b", query)) != 1:
            return False
        ops = mutation_fields(query)
        return ops is not None and len(ops) == 1 and ops[0] in policy["graphql_mutations"]
    reply = REPLY.match(path)
    if reply:
        # A reply to a review comment: a POST (gh sends one whenever fields
        # are given) with an inline body and nothing else.
        return (
            (reply.group(1).lower() + "/").startswith(OWNERS)
            and method in (None, "POST")
            and fields != []
            and all(f.startswith("body=") for f in fields)
        )
    # Everything else is read only: GET, and no fields, since gh turns any
    # request with fields into a POST. A `.` or `..` segment would climb out
    # of the repository the path names, so none is taken.
    if method not in (None, "GET") or fields:
        return False
    segments = path.split("?", 1)[0].split("/")
    if any(s in (".", "..") or "%2e" in s.lower() for s in segments):
        return False
    if path.lower().startswith(tuple("repos/" + o for o in OWNERS)):
        return True
    # Any other repository: when it is public.
    return segments[0] == "repos" and len(segments) > 2 and plain_repo(
        "/".join(segments[1:3])) and is_public("/".join(segments[1:3]))


# Flags that make gh read (or write) a file named by the caller. The file
# would be read here, in the broker, where /proc/self/environ holds the token
# and WORKBENCH_ROOT holds every workspace; a body posted from one is a body
# the caller can read back. Bodies come from stdin instead (`--body-file -`),
# which the workbench shim forwards.
FILE_FLAGS = ("--body-file", "-F", "--recover", "--notes-file")


def files_ok(argv):
    # A workflow run's -F is an input, which workflow_ok holds instead.
    if argv[:2] == ["workflow", "run"]:
        return True
    for i, a in enumerate(argv):
        if a in FILE_FLAGS:
            if i + 1 >= len(argv) or argv[i + 1] != "-":
                return False
        elif a.startswith(tuple(f + "=" for f in FILE_FLAGS if f.startswith("--"))):
            if a.split("=", 1)[1] != "-":
                return False
        elif a.startswith("-F") and len(a) > 2 and a[2:] != "-":
            return False
    return True


def workflow_ok(argv):
    """`gh workflow run` with no input read from a file: gh reads the value of
    `-F key=@path` from that path, here."""
    for i, a in enumerate(argv):
        if a in ("-F", "--field"):
            value = argv[i + 1] if i + 1 < len(argv) else ""
        elif a.startswith("--field="):
            value = a.split("=", 1)[1]
        elif a.startswith("-F") and len(a) > 2:
            # -Fkey=value, and -F=key=value, which gh reads the same way.
            value = a[3:] if a.startswith("-F=") else a[2:]
        else:
            continue
        if value.split("=", 1)[-1].startswith("@"):
            return False
    return True


# `gh release create TAG [FILE...]` uploads every argument after the tag as
# an asset, read here: `gh release create v1 /proc/self/environ` would
# publish the token. The flags that take a value, so that value is not taken
# for a file; a flag not listed is taken to have none, so a value given to
# it counts as a file and is refused.
RELEASE_VALUE_FLAGS = (
    "-n", "--notes", "-F", "--notes-file", "-t", "--title", "--target",
    "--discussion-category", "--notes-start-tag", "-R", "--repo",
)


def release_ok(argv):
    if argv[:2] != ["release", "create"]:
        return True
    named, i = 0, 2
    while i < len(argv):
        # After `--` every argument is a name, one starting with `-` too.
        if argv[i] == "--":
            named += len(argv) - i - 1
            break
        if argv[i] in RELEASE_VALUE_FLAGS:
            i += 2
            continue
        # A lone `-` is a name to pflag, not a flag.
        named += argv[i] == "-" or not argv[i].startswith("-")
        i += 1
    return named <= 1


def merge_ok(argv):
    # A merge goes through the merge queue, never around it: --admin merges
    # past the queue and the checks it runs.
    if argv[:2] != ["pr", "merge"]:
        return True
    return not any(a == "--admin" or a.startswith("--admin=") for a in argv)


def close_ok(argv):
    # Closing is allowed; deleting the pull request's branch (-d,
    # --delete-branch, in any spelling pflag takes) is a contents write,
    # which the token is held to ready and enqueue only. A comment value
    # is text, as pflag reads it, once grouped has let it through.
    if argv[:2] != ["pr", "close"]:
        return True
    text = free_text(argv)
    return not any(
        i not in text and (a == "-d" or a.startswith(("-d=", "--delete-branch")))
        for i, a in enumerate(argv)
    )


# `gh pr review` is only ever an approval of a dependency bot's pull request,
# at whichever level lists it, and the broker sends it itself (bot_approval)
# rather than running gh. The bots whose pull requests it approves:
BOTS = frozenset({"renovate[bot]", "dependabot[bot]"})
PR_URL = re.compile(r"^https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9._-]+)/pull/([0-9]{1,9})$")


def review_args(argv):
    """(repo, number, body) for `gh pr review N -R OWNER/REPO --approve`
    with a body (`--body TEXT`, or `--body-file -`, when body is None), the
    pull request given by number and -R or by its URL; None for any other
    form."""
    args = []
    for a in argv[2:]:
        args += a.split("=", 1) if a.startswith("--") and "=" in a else [a]
    target = repo = body = None
    approve = from_stdin = False
    i = 0
    while i < len(args):
        a, value = args[i], args[i + 1] if i + 1 < len(args) else None
        if a in ("-a", "--approve"):
            approve, i = True, i + 1
            continue
        if a in ("-R", "--repo") and value is not None and repo is None:
            repo = value
        elif a in ("-b", "--body") and value is not None and body is None:
            body = value
        elif a in ("--body-file", "-F") and value == "-" and not from_stdin:
            from_stdin = True
        elif a.startswith("-") or target is not None:
            return None
        else:
            target, i = a, i + 1
            continue
        i += 2
    url = PR_URL.match(target or "")
    if url and repo is not None and repo.lower() != url.group(1).lower():
        return None
    if url:
        repo, target = url.group(1), url.group(2)
    if not approve or repo is None or not plain_repo(repo) or not DIGITS.fullmatch(target or ""):
        return None
    if (body is not None) == from_stdin:
        return None
    return repo, int(target), body


def gh_api(repo, *args):
    """A JSON answer from `gh api` with the token for `repo`'s owner, or
    ValueError saying why there is none."""
    p = gh(["api", *args], repo_owner(repo), capture_output=True, text=True, timeout=30)
    if p.returncode != 0:
        raise ValueError(p.stderr.strip() or "gh api failed")
    return json.loads(p.stdout)


CHECKS_QUERY = (
    "query($owner:String!,$name:String!,$number:Int!){"
    "repository(owner:$owner,name:$name){pullRequest(number:$number){"
    "commits(last:1){nodes{commit{oid statusCheckRollup{contexts(first:100){"
    "pageInfo{hasNextPage} nodes{"
    "... on CheckRun{name status conclusion} ... on StatusContext{context state}}}}}}}}}"
)
# How a check that is neither green nor left aside reads: still running, or
# failed. A cancelled or skipped run is left aside: a superseded run is
# cancelled, and GitHub's own overall state counts it as a failure.
FAILED = frozenset({"FAILURE", "ERROR", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE"})


def required_checks(repo, base):
    """The check names the base branch requires: its branch protection's and
    any ruleset's. Read from the branch, not from what the commit reports, so
    a required check that has not reported at all is still counted."""
    branch = urllib.parse.quote(base, safe="")
    protection = gh_api(repo, f"repos/{repo}/branches/{branch}").get("protection") or {}
    names = set((protection.get("required_status_checks") or {}).get("contexts") or [])
    rules = gh_api(repo, f"repos/{repo}/rules/branches/{branch}?per_page=100")
    # One page is read; a full one may have more behind it, which could hold
    # a required check, so it is not read as the whole set.
    if len(rules) >= 100:
        raise ValueError(f"{base} has too many rules to read")
    for rule in rules:
        if rule.get("type") == "required_status_checks":
            names |= {c["context"] for c in rule["parameters"]["required_status_checks"]}
    return names


def checks_refusal(commit, head, required):
    """Why the checks on the head commit leave the pull request unapproved,
    or None: every check in `required` (the base branch's) reported there
    and green, at least one of them, and no other check failed or still
    running. Matched by name: branch protection still holds the merge to
    every required check, from the app it names."""
    rollup = commit["statusCheckRollup"]
    if commit["oid"] != head or not rollup:
        return f"no checks are reported on {head[:12]}"
    if rollup["contexts"]["pageInfo"]["hasNextPage"]:
        return f"{head[:12]} has too many checks to read"
    if not required:
        return "the base branch requires no check, so there is nothing to have passed"
    states = {}
    for check in rollup["contexts"]["nodes"]:
        name = check.get("name") or check.get("context")
        if "state" in check:
            state = check["state"]
        else:
            state = check["conclusion"] if check["status"] == "COMPLETED" else "PENDING"
        if name in required:
            # A check can report more than once (a run per workflow event);
            # any one that is not green holds the approval back.
            if states.get(name, "SUCCESS") == "SUCCESS":
                states[name] = state
        elif state in ("PENDING", "EXPECTED"):
            return f"the check {name} is still running"
        elif state in FAILED:
            return f"the check {name} is {state}"
    for name in sorted(required):
        if name not in states:
            return f"the required check {name} has not reported on {head[:12]}"
        if states[name] != "SUCCESS":
            return f"the required check {name} is {states[name]}"
    return None


def approval_refusal(repo, number, body):
    """(why the pull request is not one to approve, None), or (None, the head
    commit to approve). Approved only: an open pull request a dependency bot
    opened, from a branch in the same repository, every commit on it the
    bot's own and signed by GitHub (so nothing anyone else pushed rides on
    the approval), every required check on the head commit green and no other
    failed or still running (checks_refusal), and a body saying
    what was verified."""
    if not body.strip():
        return "an approval says what was verified: give it a body", None
    pr = gh_api(repo, f"repos/{repo}/pulls/{number}")
    author = pr["user"]["login"]
    if pr["state"] != "open" or pr["draft"]:
        return f"{repo}#{number} is not an open pull request ready for review", None
    if author not in BOTS or pr["user"]["type"] != "Bot":
        return (f"{repo}#{number} was opened by {author}; only a dependency bot's"
                f" ({', '.join(sorted(BOTS))}) is approved here"), None
    if ((pr["head"]["repo"] or {}).get("full_name") or "").lower() != repo.lower():
        return f"{repo}#{number} comes from a branch outside {repo}", None
    head = pr["head"]["sha"]
    commits = gh_api(repo, f"repos/{repo}/pulls/{number}/commits?per_page=100")
    if not commits or len(commits) >= 100:
        return f"{repo}#{number} has no commits, or too many to check", None
    for c in commits:
        if ((c["author"] or {}).get("login") != author
                or (c["committer"] or {}).get("login") != "web-flow"
                or c["commit"]["verification"]["verified"] is not True):
            return (f"commit {c['sha'][:12]} on {repo}#{number} is not a commit {author}"
                    " made and GitHub signed: someone else pushed to its branch"), None
    if commits[-1]["sha"] != head:
        return f"{repo}#{number} moved while it was checked; ask again", None
    owner, name = repo.split("/")
    answer = gh_api(repo, "graphql", "-f", f"query={CHECKS_QUERY}", "-f", f"owner={owner}",
                    "-f", f"name={name}", "-F", f"number={number}")
    commit = answer["data"]["repository"]["pullRequest"]["commits"]["nodes"][0]["commit"]
    why = checks_refusal(commit, head, required_checks(repo, pr["base"]["ref"]))
    return (why, None) if why else (None, head)


def bot_approval(repo, number, body):
    """The reply to an allowed `pr review`: the approval, on the head commit
    the checks were read on, so a push after them leaves it stale (branch
    protection dismisses it); or a refusal saying why."""
    try:
        why, head = approval_refusal(repo, number, body)
    except (subprocess.TimeoutExpired, OSError, ValueError, KeyError, TypeError, IndexError) as e:
        return {"rc": 1, "out": "", "err": f"gh-broker: cannot read {repo}#{number} ({e})\n"}
    if why is not None:
        return {"rc": 126, "out": "", "err": f"gh-broker: refused: {why}\n"}
    # -f, never -F: the body is text, and -F would read a body of @path from
    # that file.
    approve = [
        "api", "-X", "POST", f"repos/{repo}/pulls/{number}/reviews",
        "-f", "event=APPROVE", "-f", f"commit_id={head}", "-f", f"body={body}", "--jq", ".state",
    ]
    try:
        p = gh(approve, repo_owner(repo), capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return {"rc": 124, "out": "", "err": f"gh-broker: the approval of {repo}#{number}"
                " timed out after 60s; read the pull request before asking again\n"}
    except OSError as e:
        return {"rc": 1, "out": "", "err": f"gh-broker: cannot approve {repo}#{number} ({e})\n"}
    if p.returncode != 0:
        return {"rc": p.returncode, "out": "", "err": p.stderr}
    return {"rc": 0, "out": f"approved {repo}#{number} at {head}\n", "err": ""}


# `gh wait pr N -R owner/repo [--timeout SECONDS]`: the broker's own command,
# not gh's. It reads the pull request once a minute and answers as soon as
# anything an agent acts on has changed (state, draft, mergeable, the review
# decision, a new push, the merge queue, the overall check result, the count
# of reviews, comments or unresolved threads), or when the timeout passes.
# An agent runs it in the background and is told when it returns, so it waits
# for the event itself instead of guessing when to look, and every step it
# takes afterwards is still a command of its own (#145). Read only, and held
# to the allowed owners like any other command.
# The longest wait, in seconds: one CodeRabbit review slot (about an hour)
# and a margin. A caller that asks for longer gets this, so no wait is
# unbounded. Review threads are read 100 at a time, at most WAIT_PAGES pages
# (a thousand threads) of WAIT_READ_TIMEOUT seconds each, so one look at the
# pull request takes 300 seconds at most, and a whole wait WAIT_CAP plus one
# look. The workbench gh allows that and a margin for the reply.
WAIT_CAP = 3900
WAIT_POLL = 60
WAIT_PAGES = 10
WAIT_READ_TIMEOUT = 30
WAIT_QUERY = (
    "query($owner:String!,$name:String!,$number:Int!,$after:String){"
    "repository(owner:$owner,name:$name){"
    "pullRequest(number:$number){state isDraft mergeable reviewDecision headRefOid"
    " mergeQueueEntry{state} reviews{totalCount} comments{totalCount}"
    " reviewThreads(first:100,after:$after){pageInfo{hasNextPage endCursor}"
    " nodes{isResolved comments{totalCount}}}"
    " commits(last:1){nodes{commit{statusCheckRollup{state}}}}}}}"
)
# ASCII digits only: str.isdigit() also takes "²", which int() then refuses.
# Nine at most, so int() never meets a string past Python's digit limit.
DIGITS = re.compile(r"[0-9]{1,9}")


def wait_args(argv):
    """(repo, number, timeout) for a well formed `wait pr`, else None."""
    if argv[:2] != ["wait", "pr"] or len(argv) < 3 or not DIGITS.fullmatch(argv[2]):
        return None
    repo, timeout, i = None, WAIT_CAP, 3
    while i < len(argv):
        flag, value = argv[i], argv[i + 1] if i + 1 < len(argv) else None
        if value is None:
            return None
        if flag in REPO_FLAGS and repo is None:
            repo = value
        elif flag == "--timeout" and DIGITS.fullmatch(value) and int(value) > 0:
            timeout = min(int(value), WAIT_CAP)
        else:
            return None
        i += 2
    if repo is None or not plain_repo(repo) or not repo.lower().startswith(OWNERS):
        return None
    return repo, int(argv[2]), timeout


def read_pr(repo, number, after):
    """One page of the wait query: the pull request, with its review threads
    from the cursor `after` (None for the first page)."""
    owner, name = repo.split("/")
    cursor = ["-F", "after=null"] if after is None else ["-f", f"after={after}"]
    p = gh(
        [
            "api", "graphql", "-f", f"query={WAIT_QUERY}", "-f", f"owner={owner}",
            "-f", f"name={name}", "-F", f"number={number}", *cursor,
        ],
        repo_owner(repo), capture_output=True, text=True, timeout=WAIT_READ_TIMEOUT,
    )
    # A failed call can still print partial data; it is not a reading.
    if p.returncode != 0:
        raise ValueError(p.stderr)
    return json.loads(p.stdout)["data"]["repository"]["pullRequest"]


def pr_snapshot(repo, number):
    """What `wait` compares: the pull request's state, as a flat dict, or None
    when GitHub could not be read this time, or answered with something that
    is not a whole reading."""
    threads, after = [], None
    try:
        for _ in range(WAIT_PAGES):
            pr = read_pr(repo, number, after)
            if not pr:
                return None
            page = pr["reviewThreads"]
            threads += page["nodes"]
            if not page["pageInfo"]["hasNextPage"]:
                break
            # A cursor that does not move would read the same page again.
            if page["pageInfo"]["endCursor"] in (None, after):
                return None
            after = page["pageInfo"]["endCursor"]
        commits = pr["commits"]["nodes"]
        rollup = commits[0]["commit"]["statusCheckRollup"] if commits else None
        return {
            "state": pr["state"],
            "draft": pr["isDraft"],
            "mergeable": pr["mergeable"],
            "review": pr["reviewDecision"],
            "head": pr["headRefOid"],
            "queue": (pr["mergeQueueEntry"] or {}).get("state"),
            "checks": (rollup or {}).get("state"),
            "reviews": pr["reviews"]["totalCount"],
            "comments": pr["comments"]["totalCount"],
            "open_threads": sum(not t["isResolved"] for t in threads),
            # A reply on a thread that stays open changes nothing above.
            "thread_comments": sum(t["comments"]["totalCount"] for t in threads),
        }
    except (subprocess.TimeoutExpired, OSError, ValueError, KeyError, TypeError):
        return None


def wait_pr(repo, number, timeout, sleep=time.sleep, clock=time.monotonic):
    """The reply to `wait pr`: rc 0 and what changed as soon as something
    does, rc 124 with the state unchanged at the timeout, rc 1 when the pull
    request cannot be read at all. The first look counts against the timeout,
    so the whole wait is the timeout plus at most the one last look."""
    deadline = clock() + timeout
    first = pr_snapshot(repo, number)
    if first is None:
        return {"rc": 1, "out": "", "err": f"gh-broker: cannot read {repo}#{number}\n"}
    while (left := deadline - clock()) > 0:
        sleep(min(WAIT_POLL, left))
        now = pr_snapshot(repo, number)
        if now is None:
            continue
        changed = sorted(k for k in now if now[k] != first[k])
        if changed:
            out = {"changed": changed, "was": {k: first[k] for k in changed}, "now": now}
            return {"rc": 0, "out": json.dumps(out) + "\n", "err": ""}
    out = {"changed": [], "now": first, "waited": timeout}
    return {"rc": 124, "out": json.dumps(out) + "\n",
            "err": f"gh-broker: {repo}#{number} unchanged after {timeout}s\n"}


API_REFUSED = (
    "this gh api call is not allowed: only reads, review comment replies and the"
    " listed GraphQL mutations, on the allowed owners (reads of a public repository too)")
GRAPHQL_SYNTAX = (
    "this GraphQL document uses syntax the broker does not parse (a comment, an escape,"
    " a fragment, a directive, a string with spaces); allowed mutations: ")


def api_refusal(argv, policy):
    """Why api_ok refused a gh api call, named where the generic answer reads
    as a broker bug: a search endpoint, and a GraphQL document whose
    mutations would each be allowed on their own. Read from the same parse
    api_ok makes, and given only when that is what refused the call."""
    parsed = parse_api(argv)
    if parsed is None or parsed[1] is None:
        return API_REFUSED
    method, path, fields = parsed
    if any("=@" in f or f.startswith("@") for f in fields):
        return API_REFUSED
    endpoint = re.sub(r"^https?://api\.github\.com/", "", path, flags=re.I).lower()
    segments = endpoint.split("?", 1)[0].split("/")
    # A search read is refused for its endpoint alone: a write, one with
    # fields, or one whose `.` segments climb elsewhere is refused whatever
    # its endpoint.
    if (
        segments[0] == "search"
        and method in (None, "GET")
        and not fields
        and not any(s in (".", "..") or "%2e" in s for s in segments)
    ):
        return ("gh api search endpoints are not taken here: use gh search issues, prs, code"
                " or repos, which the broker reads the scope of (a repository outside the"
                " allowed owners must be public); user, commit, topic and label searches are not available")
    query = " ".join(fields)
    # The exact path api_ok checks: a full URL to graphql is refused there
    # for being a POST elsewhere, so no mutation reason is given for it.
    if path != "graphql" or not re.search(r"\bmutation\b", query):
        return API_REFUSED
    listed = ", ".join(sorted(policy["graphql_mutations"])) or "none"
    document = " ".join(f.split("=", 1)[1] for f in fields if f.startswith("query="))
    # Outside its string literals, so a value holding the word is not taken
    # for an operation.
    # A comment or an escape can hide the word or a quote from the scans
    # below, so neither is read past.
    if "#" in document or "\\" in document:
        return GRAPHQL_SYNTAX + listed
    keywords = len(re.findall(r"\bmutation\b", re.sub(r'"[^"]*"', '""', document)))
    if keywords > 1:
        return f"this GraphQL document holds more than one mutation; the broker takes one per call, from: {listed}"
    # api_ok counts the word in every field and string, a variable's value
    # too, and wherever it stands in the document (an alias, a field name).
    if (
        keywords == 0
        or not re.match(r"\s*mutation\b", document)
        or len(re.findall(r"\bmutation\b", query)) != 1
    ):
        return ("the word mutation anywhere but as the operation's own keyword (in a string,"
                " an alias, a field name or another field) reads here as a mutation; give that"
                f" value without it. Allowed mutations: {listed}")
    ops = mutation_fields(query)
    if ops is None:
        # api_ok scans every field: what it cannot read may be in a variable.
        if mutation_fields(document) is not None:
            return ("a field other than the query holds text the broker does not parse (a #,"
                    " a backslash, non ASCII, a quoted string with spaces); allowed mutations:"
                    f" {listed}")
        return GRAPHQL_SYNTAX + listed
    # The scan reads an alias written with a space before its colon as a
    # field of its own. The lookbehind starts the match only at the start of
    # a run of spaces, so a long run is scanned once, not once per space.
    spaced = ops
    ops = mutation_fields(re.sub(r"(?<!\s)\s+:", ":", query)) or []
    # A directive (`@include`) reads as a field to mutation_fields, so its
    # name is not taken for an operation.
    directives = set(re.findall(r"@\s*(\w+)", document))
    ops = [op for op in ops if op not in directives]
    refused = sorted({op for op in ops if op not in policy["graphql_mutations"]})
    if refused:
        return f"this GraphQL mutation is not allowed: {', '.join(refused)} not one of: {listed}"
    if [op for op in spaced if op not in directives] != ops:
        return ("write an alias with no space before its colon (a: field), which the broker"
                f" reads as a field otherwise; allowed mutations: {listed}")
    if len(ops) > 1:
        return f"this GraphQL document runs more than one operation; send each as a call of its own, from: {listed}"
    if "@" in document:
        return GRAPHQL_SYNTAX + listed
    if not ops:
        return f"this GraphQL mutation runs no operation; allowed mutations: {listed}"
    return API_REFUSED


# Issues posted upstream: `gh issue create`, `comment` and `edit` on a public
# repository outside the owners, the way a bug found in someone else's
# project is reported. Taken only at a level whose upstream_issues lists the
# command, only with the token kept for it alone (GH_UPSTREAM_TOKEN: a classic
# token with the public_repo scope and nothing else, since a fine grained one
# cannot write outside its own owner), only in the one form UPSTREAM_USAGE
# gives, only when the post holds nothing private (private_content), an edit
# only of an issue that token's account opened, and from an unattended session
# at most UPSTREAM_DAILY posts in any 24 hours. At the other levels the agent
# policy asks a person before each one.
ISSUE_URL = re.compile(r"^https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9._-]+)/issues/([0-9]{1,9})$")
UPSTREAM_TEXT = {"-t": "title", "--title": "title", "-b": "body", "--body": "body"}
UPSTREAM_USAGE = (
    "a post to a public repository outside the allowed owners is an issue post in one form:"
    " gh issue create -R OWNER/REPO --title T --body-file -, gh issue comment N -R OWNER/REPO"
    " --body-file - (or the issue's URL for N -R), or gh issue edit N -R OWNER/REPO with"
    " --title T and/or --body-file -; --body TEXT works for a body too, and no other flag is taken"
)
UPSTREAM_DAY = 86400
UPSTREAM_POST_TIMEOUT = 200
UPSTREAM_MAX = 65536
# Set by main() as the broker starts.
UPSTREAM_TOKEN = None
UPSTREAM_DAILY = 3
PRIVATE_TERMS = ()
# The file the unattended count is kept in (GH_BROKER_STATE), or None to
# keep it in memory.
UPSTREAM_STATE = None


def upstream_args(argv):
    """(command, repo, number, title, body, body_on_stdin) for an upstream
    issue post in the form UPSTREAM_USAGE gives, or None for any other form.
    number is None for a new issue; title and body are None when not given."""
    command = " ".join(argv[:2])
    if command not in UPSTREAM_COMMANDS:
        return None
    args = argv[2:]
    target = repo = None
    text, stdin, i = {}, False, 0
    while i < len(args):
        # --flag=value is split where a flag stands, never in a value
        # (`-b --color=auto` is a body).
        if args[i].startswith("--") and "=" in args[i]:
            (a, value), step = args[i].split("=", 1), 1
        else:
            a, value, step = args[i], args[i + 1] if i + 1 < len(args) else None, 2
        if a in REPO_FLAGS and value is not None and repo is None:
            repo = value
        elif a in UPSTREAM_TEXT and value is not None and UPSTREAM_TEXT[a] not in text:
            text[UPSTREAM_TEXT[a]] = value
        elif a in ("--body-file", "-F") and value == "-" and not stdin:
            stdin = True
        elif a.startswith("-") or target is not None:
            return None
        else:
            target, i = a, i + 1
            continue
        i += step
    url = ISSUE_URL.match(target or "")
    if url:
        if repo is not None and repo.lower() != url.group(1).lower():
            return None
        repo, target = url.group(1), url.group(2)
    if repo is None or not plain_repo(repo) or ("body" in text and stdin):
        return None
    has_body = "body" in text or stdin
    if command == "issue create":
        if target is not None or "title" not in text or not has_body:
            return None
        return command, repo, None, text["title"], text.get("body"), stdin
    if not DIGITS.fullmatch(target or ""):
        return None
    if command == "issue comment" and ("title" in text or not has_body):
        return None
    if command == "issue edit" and not (text or stdin):
        return None
    return command, repo, int(target), text.get("title"), text.get("body"), stdin


def upstream_refusal(argv):
    """Why an issue post that names a repository outside the owners is
    refused, or None for one in the form taken, to a public repository, on a
    broker holding an upstream token."""
    args = upstream_args(argv)
    if args is None:
        return UPSTREAM_USAGE
    repo = args[1]
    if repo.lower().startswith(OWNERS):
        # Its own repository, with another one named elsewhere on the line.
        return "the repository is not under an allowed owner"
    if not is_public(repo):
        return f"{repo} is not a public repository, and only a public one is posted to"
    if not UPSTREAM_TOKEN:
        return ("posting outside the allowed owners needs the upstream token, which this host"
                " has not set (host/workbench help, WORKBENCH_GH_UPSTREAM_SECRET)")
    return None


def upstream_post(argv, level):
    """Whether an allowed request is an issue post upstream."""
    return " ".join(argv[:2]) in POLICIES[level]["upstream_issues"] and not repos_ok(argv)


# What a post upstream may not hold, each under the category a refusal names.
# The text matched is never repeated, in the reply or in the log.
# cspell:ignore bglpat AKIA bxox abposr abxy netmasks
CREDENTIAL = re.compile("|".join([
    r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}",
    r"\bgithub_pat_[A-Za-z0-9_]{30,}",
    r"\bglpat-[A-Za-z0-9_-]{20,}",
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY",
    # An HTTP authorization header, or its scheme and value anywhere.
    r"(?i:\b(?:authorization|proxy-authorization)[\"']?[ \t]*[:=][ \t]*[\"']?(?:basic|bearer|token|digest)?[ \t]*[^\s\"'<]{4,})",
    r"(?i:\b(?:basic|bearer)[ \t]+(?=[A-Za-z0-9+/=._~-]*[0-9+/=])[A-Za-z0-9+/=._~-]{8,})",
    r"\bxox[abposr]-[A-Za-z0-9-]{10,}",
    r"\bAIza[0-9A-Za-z_-]{35}",
    r"\bsk-[A-Za-z0-9_-]{20,}",
    r"\bnpm_[A-Za-z0-9]{36}",
    r"\bhf_[A-Za-z0-9]{30,}",
    r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
    # A password in a URL: a scheme, then a user and a password before an @,
    # all in the authority (a query or a fragment holds none).
    # The scheme is tried only from the start of a run of the characters it
    # may hold, so a long line of them (a.a.a...) is read once, not again
    # from each.
    r"(?<![A-Za-z0-9+.-])[A-Za-z0-9+.-]+://[^\s/:@?#]+:[^\s/@?#]+@",  # pragma: allowlist secret
    # name = value for a secret's name, unless the value is a placeholder
    # (a value of only * or x, <...>, $VAR, {...}). Three characters are
    # enough to be one.
    r"(?i:(?:password|passwd|pwd|passphrase|api[_-]?key|secret[_-]?key|access[_-]?key"
    r"|client[_-]?secret|token|private[_-]?key)[\"']?[ \t]*(?::=|:|=)[ \t]*"
    r"[\"']?(?![*]+(?:[\s\"'<>]|$)|x+(?:[\s\"'<>]|$)|<|\$|\{)[^\s\"'<>]{3,})",
    # A password hash: bcrypt, sha256crypt or sha512crypt, argon2.
    r"\$(?:2[abxy]\$[0-9]{2}\$[./A-Za-z0-9]{53}|[56]\$[./A-Za-z0-9$=]{20,}|argon2(?:id|i|d)\$)",
]))
# A long run of letters and digits mixing upper case, lower case and digits,
# the shape of a generated key. Hex (digests, commits) is left alone, and so
# is a name joined by `-` or `_` (a test, a package), each part on its own.
RANDOM_RUN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9]{32,}(?![A-Za-z0-9])")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})")
# The mail domains a post may name: GitHub's noreply ones, and the ones
# reserved for examples; and git@github.com, which is ssh, not a person.
MAIL_DOMAINS = ("users.noreply.github.com", "noreply.github.com",
                "example.com", "example.org", "example.net")
MAIL_SUFFIXES = (".example", ".invalid", ".test", ".localhost")
MAIL_PLAIN = ("git@github.com",)
# A home folder (/home/NAME, /Users/NAME, /mnt/c/Users/NAME, C:\Users\NAME,
# /root), a user's runtime folder, and an agent session's own folders.
HOME_PATH = re.compile(
    r"(?<![\w.~-])/(?:home|Users|var/home|mnt/[A-Za-z]/Users)/[^/\s]+|(?<![\w.~-])/root(?![\w.-])"
    r"|/run/user/[0-9]+|(?i:\b[a-z]:\\users\\[^\\\s]+)|/tmp/claude-[0-9]+|\.claude/worktrees/"
)
IPV4 = re.compile(r"(?<![\w.])((?:[0-9]{1,3}\.){3}[0-9]{1,3})(?![\w]|\.[0-9])(/[0-9]{1,2}(?![0-9]))?")
IPV6 = re.compile(r"(?<![\w:.])((?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4})(?![\w:])(/[0-9]{1,3}(?![0-9]))?")
# Addresses that identify nothing: loopback, unspecified, multicast and
# reserved ones (netmasks), and the ranges set aside for documentation.
DOC_NETS = tuple(ipaddress.ip_network(n) for n in (
    "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32"))
MAC = re.compile(r"(?<![\w:-])[0-9A-Fa-f]{2}([:-])(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}(?![\w:-])")
# The MACs that identify no device, and the block set aside for documentation.
MAC_PLAIN = re.compile(r"^(?:00[:-]?){5}00$|^(?:ff[:-]?){5}ff$|^00[:-]00[:-]5e[:-]00[:-]53[:-]", re.I)
ATTRIBUTION = re.compile(
    r"(?im)^[ \t]*co-authored-by:[^\n]*(?:claude|anthropic|codex|openai|chatgpt|copilot|gemini)"
    r"|generated (?:with|by) \[?(?:claude|codex|chatgpt|copilot|gemini)|claude\.ai/code|\U0001F916\s*generated"
)


def specific_address(text):
    """Whether `text` names one host's IP address: not a range (a network
    address with a prefix shorter than the whole address; one with host
    bits set, as `ip addr` prints it, is still a host), and not one that
    identifies nothing (loopback, unspecified, multicast, reserved,
    documentation)."""
    for pattern, width in ((IPV4, 32), (IPV6, 128)):
        for m in pattern.finditer(text):
            try:
                address = ipaddress.ip_address(m.group(1))
            except ValueError:
                continue
            if m.group(2) and int(m.group(2)[1:]) < width:
                try:
                    ipaddress.ip_network(m.group(1) + m.group(2), strict=True)
                    continue
                except ValueError:
                    pass
            if (address.is_loopback or address.is_unspecified or address.is_multicast
                    or address.is_reserved or any(address in n for n in DOC_NETS)):
                continue
            return True
    return False


def private_content(text):
    """The categories of private content in `text`, sorted, or [] when it
    holds none: what a refusal names, never the text itself."""
    found = set()
    if CREDENTIAL.search(text) or any(
        re.search("[A-Z]", w) and re.search("[a-z]", w) and re.search("[0-9]", w)
        for w in RANDOM_RUN.findall(text)
    ):
        found.add("a credential")
    for m in EMAIL.finditer(text):
        domain = m.group(1).lower()
        if m.group(0).lower() in MAIL_PLAIN:
            continue
        if domain not in MAIL_DOMAINS and not domain.endswith(MAIL_SUFFIXES):
            found.add("an email address")
    if HOME_PATH.search(text):
        found.add("a home or session folder path")
    if specific_address(text):
        found.add("a specific IP address")
    if any(not MAC_PLAIN.match(m.group(0)) for m in MAC.finditer(text)):
        found.add("a MAC address")
    if ATTRIBUTION.search(text):
        found.add("an AI attribution line")
    folded = text.casefold()
    if any(re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", folded) for t in PRIVATE_TERMS):
        found.add("a private term the host lists")
    return sorted(found)


def read_private_terms(value):
    """The host's private terms (host names, project names, anything that
    must not leave), comma or newline separated, case folded. Each is kept
    however short: a term the host names is never dropped."""
    return tuple(sorted({t.strip().casefold() for t in re.split(r"[,\n]", value) if t.strip()}))


_upstream_lock = threading.Lock()
_upstream_posts = []


def _load_posts():
    """The times of the posts counted, from UPSTREAM_STATE when the host
    gave one (a file no session mounts, so a broker the host removes and
    starts again keeps the count), else from memory. None when the file
    cannot be read: no post is counted, so none is made."""
    if not UPSTREAM_STATE:
        return list(_upstream_posts)
    try:
        with open(UPSTREAM_STATE, encoding="utf-8") as handle:
            return [float(t) for t in json.load(handle)]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, TypeError):
        return None


def _save_posts(posts):
    """Keep `posts`; False when the file cannot be written."""
    _upstream_posts[:] = posts
    if not UPSTREAM_STATE:
        return True
    try:
        with open(UPSTREAM_STATE + ".new", "w", encoding="utf-8") as handle:
            json.dump(posts, handle)
        os.replace(UPSTREAM_STATE + ".new", UPSTREAM_STATE)
    except OSError:
        return False
    return True


def take_post_slot(now):
    """Count an unattended post at `now` (seconds), or None when
    UPSTREAM_DAILY were made in the last 24 hours, or the count cannot be
    kept."""
    with _upstream_lock:
        posts = _load_posts()
        if posts is None:
            return None
        posts = [t for t in posts if now - t < UPSTREAM_DAY]
        if len(posts) >= UPSTREAM_DAILY or not _save_posts([*posts, now]):
            return None
        return now


def give_back_slot(slot):
    """Uncount a post gh never sent, so it does not use up the day."""
    with _upstream_lock:
        posts = _load_posts()
        if posts is not None and slot in posts:
            posts.remove(slot)
            _save_posts(posts)


def upstream_account():
    """(the upstream token's account, None) once the token is checked to be
    a classic token with the public_repo scope and no other, else (None,
    why). Asked on every post: a classic token's scopes can be widened
    without the token changing."""
    try:
        p = gh(["api", "-i", "user"], token=UPSTREAM_TOKEN, capture_output=True, text=True, timeout=30)
    except (subprocess.TimeoutExpired, OSError):
        return None, "cannot reach GitHub to check the upstream token; ask again later"
    if p.returncode != 0:
        return None, "GitHub refused the upstream token; the host replaces it"
    head, _, body = p.stdout.replace("\r\n", "\n").partition("\n\n")
    scopes = None
    for line in head.splitlines()[1:]:
        name, _, value = line.partition(":")
        if name.strip().lower() == "x-oauth-scopes":
            scopes = {s.strip() for s in value.split(",") if s.strip()}
    if scopes != {"public_repo"}:
        return None, ("the upstream token is not a classic token with the public_repo scope"
                      " alone, so it is not used; the host replaces it")
    try:
        login = json.loads(body)["login"]
    except (ValueError, KeyError, TypeError):
        return None, "cannot read the upstream token's account"
    return login, None


def issue_record(repo, number):
    """Whether `number` of `repo` is a pull request, and the login that
    opened it, read with the upstream token, or None when it cannot be
    read. GitHub numbers issues and pull requests alike, and gh comments on
    and edits either."""
    try:
        p = gh(
            [
                "api", f"repos/{repo}/issues/{number}", "--jq",
                '(if .pull_request then "pull" else "issue" end) + " " + .user.login',
            ],
            token=UPSTREAM_TOKEN, capture_output=True, text=True, timeout=30,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    kind, _, login = p.stdout.strip().partition(" ")
    if p.returncode != 0 or kind not in ("issue", "pull") or not login:
        return None
    return kind == "pull", login


def refused(why):
    return {"rc": 126, "out": "", "err": f"gh-broker: refused: {why} (nothing was posted)\n"}


def post_upstream(argv, level, stdin, clock=time.time):
    """The reply to an allowed issue post upstream: posted with the upstream
    token, or refused for what it holds, whose issue it edits, or the
    unattended cap."""
    command, repo, number, title, inline, on_stdin = upstream_args(argv)
    body = str(stdin or "") if on_stdin else ""
    if on_stdin and not body.strip():
        return refused("the body given on stdin is empty")
    # GitHub takes no longer body, and the scan below stays quick.
    if max(len(title or ""), len(inline or ""), len(body)) > UPSTREAM_MAX:
        return refused(f"a title or body is longer than {UPSTREAM_MAX} characters, more than GitHub takes")
    # The values as parsed too, so a line of the body starts a line here
    # whatever form gave it (`--body=Co-Authored-By: ...`).
    found = private_content("\n".join([*argv[2:], title or "", inline or "", body]))
    if found:
        return refused(f"the post holds {', '.join(found)}; take it out and ask again")
    login, why = upstream_account()
    if why is not None:
        return refused(why)
    if number is not None:
        record = issue_record(repo, number)
        if record is None:
            return {"rc": 1, "out": "", "err": f"gh-broker: cannot read {repo}#{number}\n"}
        pull, author = record
        if pull:
            return refused(f"{repo}#{number} is a pull request; only issues are posted to")
        if command == "issue edit" and author.lower() != login.lower():
            return refused(f"{repo}#{number} was opened by {author}; only an issue {login} opened is edited")
    slot = None
    if level == "unattended":
        slot = take_post_slot(clock())
        if slot is None:
            return refused(
                "an unattended session posts outside the allowed owners at most"
                f" {UPSTREAM_DAILY} times in 24 hours; leave this one for a person"
            )
    try:
        # The checks before it take up to 30s each, and the workbench gh
        # waits 330s in all: the post ends before the caller stops waiting.
        p = gh(
            argv, token=UPSTREAM_TOKEN, cwd="/", input=body, capture_output=True, text=True,
            timeout=UPSTREAM_POST_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        # It may have posted: the slot stays used.
        print("UPSTREAM", level, command, repo, number or "", "timed out", flush=True)
        why = f"timed out after {UPSTREAM_POST_TIMEOUT}s; look before asking again"
        return {"rc": 124, "out": "", "err": f"gh-broker: {why}\n"}
    except OSError:
        # gh never started, so nothing was posted.
        if slot is not None:
            give_back_slot(slot)
        print("UPSTREAM", level, command, repo, number or "", "gh did not start", flush=True)
        return {"rc": 1, "out": "", "err": "gh-broker: gh could not be started; nothing was posted\n"}
    # A failed post keeps its slot: GitHub may have taken it before the
    # connection dropped, and the cap holds either way.
    posted = (p.stdout.strip().splitlines() or [""])[-1]
    print("UPSTREAM", level, command, repo, number or "", "rc", p.returncode, posted, flush=True)
    return {"rc": p.returncode, "out": p.stdout, "err": p.stderr}


def redacted(argv):
    """argv with every free text value (a title, a body) left out, for the
    log of a command that may post upstream."""
    text = free_text(argv)
    # A value given as the argument after its flag: all of it is text, even
    # one that starts with -- and holds an = (`--body '--- a=b'`).
    separate = {i for i in text if i > 0 and i - 1 not in text and argv[i - 1].startswith("-")
                and "=" not in argv[i - 1]}

    def shown(i, a):
        if i in separate:
            return "<text>"
        if i in text:
            return a.split("=", 1)[0] + "=<text>" if a.startswith("--") and "=" in a else "<text>"
        if len(a) > 2 and a[0] == "-" and a[1].isalpha():
            # A value attached to a short flag (-bTEXT), which is refused.
            return a[:2] + "<text>"
        return a

    return [shown(i, a) for i, a in enumerate(argv)]


def allowed(argv, level="hardened"):
    return refusal(argv, level) is None


# Why a command is refused at `level`, for the message the caller sees, or
# None when it is allowed.
def refusal(argv, level="hardened"):
    policy = POLICIES[level]
    if not argv:
        return "no command"
    if " ".join(argv[:2]) in policy["broker_commands"]:
        return None if wait_args(argv) else (
            "usage: gh wait pr NUMBER -R OWNER/REPO [--timeout SECONDS], on a"
            f" repository under an allowed owner; at most {WAIT_CAP}s")
    if argv[0] in NEVER:
        return f"'gh {argv[0]}' handles credentials, and is never run here"
    group = grouped(argv)
    if group is not None:
        # Only the flag is named: what follows it may be a body.
        return (f"{group[:2]} is a short flag followed by more characters, grouped flags"
                " (gh takes -dF as -d -F) or an attached value (-L5): give each flag"
                " and each value as an argument of its own (-L 5), and a value that"
                " starts with - as --flag=value, or inside a quoted query that starts"
                " with another term")
    if argv[0] == "api":
        return None if api_ok(argv, policy) else api_refusal(argv, policy)
    if " ".join(argv[:2]) not in policy["commands"]:
        return f"'gh {' '.join(argv[:2])}' is not on the allowlist at the {level} level"
    if not repos_ok(argv) and not public_read_ok(argv, policy):
        if " ".join(argv[:2]) in policy["upstream_issues"]:
            why = upstream_refusal(argv)
            if why is not None:
                return why
        elif " ".join(argv[:2]) in policy["public_reads"]:
            if argv[0] == "search":
                return ("a search may name a repository outside the allowed owners only when it"
                        " is public, and an owner outside them (--owner, org:, user:) never")
            return "the repository is not under an allowed owner, and not public"
        else:
            return "the repository is not under an allowed owner"
    if not files_ok(argv):
        return ("a file named on the command line would be read here, beside the"
                " token; pass the body on stdin (--body-file -), which the"
                " workbench gh does for a --body-file path")
    if not merge_ok(argv):
        return "--admin merges around the merge queue"
    if not close_ok(argv):
        return ("closing a pull request is allowed, deleting its branch is not:"
                " drop -d/--delete-branch")
    if not workflow_ok(argv):
        return ("an input read from a file (-F key=@path) would be read here, beside"
                " the token; give its value (-f key=value)")
    if not release_ok(argv):
        return ("an asset named after the tag would be read here, beside the token;"
                " a release is created with notes only, and assets are uploaded by CI")
    if argv[:2] == ["pr", "review"] and review_args(argv) is None:
        return ("gh pr review here is only an approval of a dependency bot's pull"
                " request: gh pr review N -R OWNER/REPO --approve --body-file -, the"
                " body saying what was verified")
    return None


# Which token serves a request, when owners have tokens of their own. A
# wrong pick fails closed: another owner's token cannot write here, and
# reads only what is public.
# A URL given as an argument of its own (`gh pr view <url>`), not one
# inside a body or a title, nor a body or title that is only a URL.
URL_ARG = re.compile(r"^(?:https?://)?(?:www\.)?github\.com/([^/\s]+)/\S*$", re.I)
TEXT_FLAGS = ("--body", "-b", "--title", "-t", "--notes", "-n", "--message", "-m", "--search", "-S")
# An owner written into a GraphQL query: repository(owner: "x", ...).
QUERY_OWNER = re.compile(r"\bowner\s*:\s*\\?\"([A-Za-z0-9-]+)\\?\"")
# Or through a variable: repository(owner: $org, ...) with -f org=x.
QUERY_OWNER_VAR = re.compile(r"\bowner\s*:\s*\$([A-Za-z_][A-Za-z0-9_]*)")


# Where a command reads a flag differently: `gh label create -d` is a
# description, free text, and so is `gh pr close -c` or `gh pr reopen -c`,
# a comment; `gh pr merge -m` is --merge, which takes no value.
TEXT_FLAGS_ADDED = {
    "label create": ("--description", "-d"),
    "label edit": ("--description", "-d"),
    "pr close": ("--comment", "-c"),
    "pr reopen": ("--comment", "-c"),
}
TEXT_FLAGS_REMOVED = {"pr merge": ("-m",)}


def free_text(argv):
    """The indexes in argv of the values of flags that take free text, in
    the command argv runs."""
    command = " ".join(argv[:2])
    flags = (set(TEXT_FLAGS) | set(TEXT_FLAGS_ADDED.get(command, ()))) - set(TEXT_FLAGS_REMOVED.get(command, ()))
    out = set()
    for i, a in enumerate(argv):
        # A flag's value is text even when it looks like a flag
        # (--description -d): pflag takes it whole, as here.
        if i in out:
            continue
        if a in flags:
            out.add(i + 1)
        elif a.startswith(tuple(f + "=" for f in flags if f.startswith("--"))):
            out.add(i)
    return out
GITHUB_REMOTE = re.compile(
    r"^(?:(?:https?|ssh|git)://(?:[^@/]+@)?(?:ssh\.)?github\.com(?::[0-9]+)?/"
    r"|[^@/\s]+@(?:ssh\.)?github\.com:)([A-Za-z0-9-]+)/",
    re.I,
)
# gh's own order among a checkout's remotes, after one `gh repo set-default`
# marked.
REMOTE_ORDER = ("upstream", "github", "origin")


def named_owners(argv):
    """The owners a command line names (-R, --owner, a URL given as an
    argument, a search qualifier, `gh repo`'s OWNER/REPO, a `gh api` path
    or a GraphQL `owner` field), lower cased, each with its trailing /."""
    text = free_text(argv)
    # Free text is no selector, even when it reads like one (-Rx/y).
    scan = ["" if i in text else a for i, a in enumerate(argv)]
    found = [m.group(1) for a in scan if (m := URL_ARG.match(a))]
    found += [v.split("/", 1)[0] for v in flag_values(scan, REPO_FLAGS)]
    found += flag_values(scan, OWNER_FLAGS)
    found += [value.split("/", 1)[0] for _, value in qualifiers(argv)]
    if argv[:1] == ["repo"]:
        found += [a.split("/", 1)[0] for i, a in enumerate(scan[2:], 2)
                  if plain_repo(a) and not (scan[i - 1].startswith("-") and "=" not in scan[i - 1])][:1]
    parts = api_parts(argv) if argv[:1] == ["api"] else None
    if parts:
        segments = parts[1].split("?", 1)[0].split("/")
        if len(segments) > 1 and segments[0] in ("repos", "orgs", "users"):
            found.append(segments[1])
        found += [f.split("=", 1)[1] for f in parts[2] if f.startswith("owner=")]
        queries = [f for f in parts[2] if f.startswith("query=")]
        found += [o for q in queries for o in QUERY_OWNER.findall(q)]
        names = {v for q in queries for v in QUERY_OWNER_VAR.findall(q)} - {"owner"}
        found += [f.split("=", 1)[1] for f in parts[2] if f.split("=", 1)[0] in names]
    return {o.lower() + "/" for o in found if o}


def git_lines(cwd, *args):
    """The output lines of a read only git command in `cwd`, or none."""
    try:
        p = subprocess.run(
            ["git", "-C", cwd, *args], env=BASE_ENV, capture_output=True, text=True,
            errors="replace", timeout=10,
        )
    except (subprocess.TimeoutExpired, OSError):
        return []
    return p.stdout.splitlines() if p.returncode == 0 else []


def checkout_owner(cwd):
    """The owner of the repository gh picks in `cwd`, as gh does: the one
    `gh repo set-default` recorded, else the first GitHub remote of
    upstream, github and origin, else the first GitHub remote. None when
    it has none."""
    remotes = {}
    for line in git_lines(cwd, "remote", "-v"):
        parts = line.split()
        match = GITHUB_REMOTE.match(parts[1]) if len(parts) > 1 else None
        if match:
            remotes.setdefault(parts[0], match.group(1).lower() + "/")
    for line in git_lines(cwd, "config", "--get-regexp", r"^remote\..*\.gh-resolved$"):
        key, _, value = line.partition(" ")
        name, value = key[len("remote."):-len(".gh-resolved")], value.strip()
        if value == "base" and name in remotes:
            return remotes[name]
        if value != "base" and plain_repo(value):
            return repo_owner(value)
    for name in REMOTE_ORDER:
        if name in remotes:
            return remotes[name]
    return next(iter(remotes.values()), None)


def request_token(argv, cwd):
    """(the token a request runs with, None), or (None, why it has none)."""
    if not OWNER_TOKENS:
        return DEFAULT_TOKEN, None
    named = named_owners(argv)
    # Owners outside the allowed ones are public reads; gh still works on
    # the checkout's repository then, so its owner's token is the one.
    owners = {o for o in named if o in OWNERS} or ({checkout_owner(cwd)} - {None})
    tokens = {token_for(o) for o in owners}
    if len(tokens) > 1:
        return None, "it names owners with different tokens; ask for one owner at a time"
    if tokens:
        return tokens.pop(), None
    if named or DEFAULT_TOKEN:
        return token_for(None), None
    return None, ("it names no owner and was not run in a checkout of one, and there is"
                  " no default token; name the repository (-R OWNER/REPO, or for gh api"
                  " a repos/OWNER/REPO path or an owner field), or run it in a checkout")


def serve(conn, level):
    """Answer one connection, which came in on the socket of `level`."""
    with conn:
        try:
            req = json.loads(conn.makefile().readline())
            argv = [str(a) for a in req["argv"]]
        except (ValueError, KeyError, TypeError):
            conn.sendall(b'{"rc":2,"out":"","err":"gh-broker: malformed request\\n"}')
            return
        why = refusal(argv, level)
        # The text of what may be an issue post upstream stays out of the log.
        logged = json.dumps(redacted(argv) if " ".join(argv[:2]) in UPSTREAM_COMMANDS else argv)
        if why is not None:
            print("REFUSE", level, logged, flush=True)
            files = "allowlist.json" if level == "hardened" else f"allowlist.json, allowlist.{level}.json"
            msg = f"gh-broker: refused: {why} (images/gh-broker/{files})\n"
            conn.sendall(json.dumps({"rc": 126, "out": "", "err": msg}).encode())
            return
        if upstream_post(argv, level):
            print("RUN", level, logged, "upstream", flush=True)
            reply = post_upstream(argv, level, req.get("stdin"))
            if reply["rc"] == 126:
                print("REFUSE", level, logged, reply["err"].strip(), flush=True)
            conn.sendall(json.dumps(reply).encode())
            return
        cwd = req.get("cwd")
        cwd = cwd if isinstance(cwd, str) and os.path.isdir(cwd) else "/"
        token, why = request_token(argv, cwd)
        if why is not None:
            print("REFUSE", level, logged, why, flush=True)
            conn.sendall(json.dumps({"rc": 126, "out": "", "err": f"gh-broker: refused: {why}\n"}).encode())
            return
        print("RUN", level, logged, "in", req.get("cwd"), flush=True)
        if " ".join(argv[:2]) in POLICIES[level]["broker_commands"]:
            conn.sendall(json.dumps(wait_pr(*wait_args(argv))).encode())
            return
        if argv[:2] == ["pr", "review"]:
            repo, number, body = review_args(argv)
            if body is None:
                body = str(req.get("stdin") or "")
            reply = bot_approval(repo, number, body)
            if reply["rc"] == 126:
                print("REFUSE", level, json.dumps(argv), reply["err"].strip(), flush=True)
            conn.sendall(json.dumps(reply).encode())
            return
        try:
            p = gh(
                argv, token=token, cwd=cwd, input=req.get("stdin") or "",
                capture_output=True, text=True, timeout=300,
            )
            reply = {"rc": p.returncode, "out": p.stdout, "err": p.stderr}
        except subprocess.TimeoutExpired:
            reply = {"rc": 124, "out": "", "err": "gh-broker: timed out after 300s\n"}
        conn.sendall(json.dumps(reply).encode())


def listen(level):
    """A socket listening at SOCK_DIR/<level>/gh.sock, or None when the host
    mounted no folder for that level. Says what the level allows beyond
    hardened, so the log records each level's effective list."""
    folder = os.path.join(SOCK_DIR, level)
    if not os.path.isdir(folder):
        return None
    path = os.path.join(folder, "gh.sock")
    if os.path.exists(path):
        os.unlink(path)
    s = socket.socket(socket.AF_UNIX)
    s.bind(path)
    os.chmod(path, 0o660)
    s.listen()
    beyond = {k: sorted(POLICIES[level][k] - POLICIES["hardened"][k]) for k in LIST_KEYS}
    beyond = {k: v for k, v in beyond.items() if v}
    print(f"gh-broker: {level} listening on {path}, beyond hardened: {json.dumps(beyond)}", flush=True)
    return s


def on_stop(_sig, _frame):
    """A stop (podman stop, the last session ending) ends the broker at once.
    As a container's first process it would otherwise ignore SIGTERM, and
    every stop waited out podman's timeout (5 seconds) for the kill."""
    sys.exit(0)


def read_upstream(environ):
    """(the upstream token or None, the unattended daily cap, the private
    terms) from `environ`, or ValueError saying what is wrong."""
    daily = environ.get("GH_BROKER_UPSTREAM_DAILY", "3").strip()
    if not DIGITS.fullmatch(daily):
        raise ValueError("GH_BROKER_UPSTREAM_DAILY is a number of posts (0 for none)")
    return (environ.get("GH_UPSTREAM_TOKEN") or None, int(daily),
            read_private_terms(environ.get("GH_BROKER_PRIVATE_TERMS", "")))


def main():
    global DEFAULT_TOKEN, OWNER_TOKENS, BASE_ENV, UPSTREAM_TOKEN, UPSTREAM_DAILY, PRIVATE_TERMS, UPSTREAM_STATE
    UPSTREAM_STATE = os.environ.get("GH_BROKER_STATE") or None
    if not OWNERS or len(OWNERS) != len(_OWNER_NAMES):
        print("gh-broker: set GH_BROKER_OWNERS to the GitHub owners it may act on, comma separated (host: WORKBENCH_GH_OWNERS)", file=sys.stderr)
        sys.exit(1)
    try:
        DEFAULT_TOKEN, OWNER_TOKENS = read_tokens(os.environ)
    except ValueError as e:
        print(f"gh-broker: GH_BROKER_TOKENS: {e}", file=sys.stderr)
        sys.exit(1)
    try:
        UPSTREAM_TOKEN, UPSTREAM_DAILY, PRIVATE_TERMS = read_upstream(os.environ)
    except ValueError as e:
        print(f"gh-broker: {e}", file=sys.stderr)
        sys.exit(1)
    BASE_ENV = without_tokens(os.environ)
    print(f"gh-broker: issue posts outside the owners {'on' if UPSTREAM_TOKEN else 'off (no upstream token)'},"
          f" unattended at most {UPSTREAM_DAILY} in 24 hours, {len(PRIVATE_TERMS)} private terms", flush=True)
    left = [o.rstrip("/") for o in OWNERS if o not in OWNER_TOKENS]
    if left and not DEFAULT_TOKEN:
        print(f"gh-broker: GH_TOKEN is not set, and {', '.join(left)} has no token of its own;"
              " start it with the token's podman secret", file=sys.stderr)
        sys.exit(1)
    if not os.path.isdir(os.path.join(SOCK_DIR, "hardened")):
        print(f"gh-broker: no {SOCK_DIR}/hardened to listen in; the host mounts a folder per level", file=sys.stderr)
        sys.exit(1)
    # Each socket is registered with its level, once, here: a connection is
    # served at the level of the socket it came in on.
    sel = selectors.DefaultSelector()
    for level in LEVELS:
        s = listen(level)
        if s is not None:
            sel.register(s, selectors.EVENT_READ, level)
    while True:
        for key, _ in sel.select():
            conn, _ = key.fileobj.accept()
            threading.Thread(target=serve, args=(conn, key.data), daemon=True).start()


def run():
    """The script's start: the stop handler, then main(). Set here, in the
    main thread, the only one a handler can be set from (main() also runs
    in test threads)."""
    signal.signal(signal.SIGTERM, on_stop)
    main()


if __name__ == "__main__":
    run()
