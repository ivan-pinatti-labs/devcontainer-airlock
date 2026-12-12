"""review broker: run the blind cross review for a workbench, holding the
reviewer's login.

Listens on REVIEW_BROKER_DIR/review.sock. Each connection carries one JSON
line:

  {"reviewer": "codex", "model": "", "effort": "medium",
    "prompt": "<the review prompt and the diff>",
    "tree": "<base64 of a tar of the tree under review>"}

and gets back one JSON object, {"rc": int, "out": str, "err": str}: out is
the reviewer's answer. Every request is logged to stdout (size, reviewer,
model, effort, then status, duration and the answer's last line), so
`podman logs review-broker` is the record of what was reviewed.

The request chooses the reviewer, the model (from REVIEW_MODELS) and the
effort, nothing else: the command line is this file's. Each review runs in a
folder of its own under /tmp, removed afterwards, holding the tree and a
fresh CODEX_HOME with nothing in it but a copy of the login. So no
configuration, instruction file, skill, MCP server or memory reaches the
reviewer, and nothing it leaves behind reaches the next review. When Codex
refreshes its login during a review, the new one is copied back to the login
folder.

What keeps the login from the reviewer's shell is Codex's own sandbox, given
a permissions profile (config.toml in that CODEX_HOME, default_permissions)
that reads only the system folders, Codex's own folder and the tree: not
CODEX_HOME, not the login folder, and no network. A reply that holds any 24
characters of a token from the login is withheld as well, a second line in
case a shell ever reads more than the profile says.

Refused: a reviewer other than codex, a model or effort not allowed, a tree
over REVIEW_MAX_BYTES or with an unsafe member (a link, an absolute path, a
path outside the tree), a tree holding a .codex path (Codex project
configuration), and more than REVIEW_PER_HOUR reviews in an hour. One review
runs at a time; a request waits for the one before it, up to REVIEW_TIMEOUT,
and no more than MAX_WAITING wait at once. A request has READ_TIMEOUT
seconds to arrive, and no more than MAX_CONNS connections are served at
once: one over that is closed unread. A client that hangs up (its L2 run
stopped or killed) has its review stopped, or its wait for one ended, within
a few seconds.

Exit status codes in the reply:
  2    malformed request
  124  the review, or the wait for the one before it, took longer than
        REVIEW_TIMEOUT seconds
  125  the broker cannot review: no login, or an error of its own (logged);
        or the client hung up, and no one reads the reply
  126  refused (the message says why), or the reply was withheld
  any  otherwise, the exit status of the reviewer itself
"""
# cspell:words killpg signum POLLHUP POLLERR POLLNVAL
import base64
import collections
import io
import json
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time

SOCK_DIR = os.environ.get("REVIEW_BROKER_DIR", "/run/review-broker")
LOGIN_DIR = os.environ.get("REVIEW_LOGIN_DIR", "/var/lib/review-broker/codex")
CODEX = os.environ.get("REVIEW_CODEX", "/usr/local/bin/codex")
# Codex's own folder (bin/codex in it), which its sandbox has to read: the
# sandbox runs Codex itself again inside.
CODEX_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(CODEX)))
PER_HOUR = int(os.environ.get("REVIEW_PER_HOUR", "10"))
TIMEOUT = int(os.environ.get("REVIEW_TIMEOUT", "900"))
MAX_BYTES = int(os.environ.get("REVIEW_MAX_BYTES", str(50 * 1024 * 1024)))
# An empty model means the default of Codex itself.
MODELS = frozenset({""} | {m.strip() for m in os.environ.get("REVIEW_MODELS", "").split(",") if m.strip()})
EFFORTS = frozenset({"low", "medium", "high"})
REVIEWERS = frozenset({"codex"})
# Base64 grows the tree by a third; the prompt carries the diff.
MAX_LINE = MAX_BYTES * 4 // 3 + 16 * 1024 * 1024
# How much of a login token a reply may not hold.
WINDOW = 24
# The login's credentials, by key, wherever they sit in auth.json.
TOKEN_KEYS = frozenset({"access_token", "refresh_token", "id_token", "OPENAI_API_KEY"})
MAX_WAITING = 4
# Connections served at once, each a thread; one over it is closed unread.
MAX_CONNS = 16
READ_TIMEOUT = 60
# How often a running review's login is looked at.
POLL = 5
# The Codex features that reach the network or other programs, or carry
# memory. Its shell stays, to read the code, inside the read only sandbox.
DISABLED = (
    "memories", "external_agent_memory_import", "apps", "plugins",
    "remote_plugin", "browser_use", "browser_use_external",
    "browser_use_full_cdp_access", "computer_use", "image_generation",
    "skill_mcp_dependency_install", "in_app_local_automation", "in_app_browser",
)

_one_at_a_time = threading.Lock()
_waiting = threading.BoundedSemaphore(MAX_WAITING)
_conns = threading.BoundedSemaphore(MAX_CONNS)
# The running review's login copy and the login it came from, for a stop
# to save a refreshed token from.
_running = {}
_started = collections.deque()
_started_lock = threading.Lock()


def log(*words):
    print(*words, flush=True)


def check(req):
    """Why the request is refused, or None."""
    for key in ("reviewer", "model", "effort"):
        if not isinstance(req.get(key, ""), str):
            return f"{key} is not a string"
    if req.get("reviewer") not in REVIEWERS:
        return f"reviewer {req.get('reviewer')!r} is not served here (only: {', '.join(sorted(REVIEWERS))})"
    if req.get("model", "") not in MODELS:
        return f"model {req.get('model')!r} is not allowed (REVIEW_MODELS: {', '.join(sorted(m for m in MODELS if m)) or 'none'}; empty for the default)"
    if req.get("effort") not in EFFORTS:
        return f"effort {req.get('effort')!r} is not one of {', '.join(sorted(EFFORTS))}"
    if not isinstance(req.get("prompt"), str) or not req["prompt"].strip():
        return "no prompt"
    if not isinstance(req.get("tree"), str):
        return "no tree"
    return None


def unpack(data, dest):
    """Unpack the tar in `data` into `dest`. Only plain files and folders
    with relative paths that stay inside; anything else is a refusal, so the
    reviewer reads exactly the tree that was sent."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        members = tar.getmembers()
        # What the files would take once written, not what the archive
        # takes: a sparse member declares a size it does not carry.
        if sum(m.size for m in members) > MAX_BYTES:
            raise ValueError(f"the tree's files come to more than REVIEW_MAX_BYTES ({MAX_BYTES})")
        for m in members:
            if m.issparse():
                raise ValueError(f"a sparse file in the tree: {m.name}")
            parts = m.name.split("/")
            if m.name.startswith("/") or ".." in parts:
                raise ValueError(f"unsafe path in the tree: {m.name}")
            if not (m.isfile() or m.isdir()):
                raise ValueError(f"not a file or folder in the tree: {m.name}")
            if ".codex" in parts:
                raise ValueError(f"the tree holds {m.name}: Codex project configuration is refused")
        tar.extractall(dest, members=members, filter="data")


def login_values(path):
    """The secret parts of the login's tokens: the whole of an opaque one,
    and of a JWT its payload and signature, not the header every JWT of the
    same kind shares. Nothing when the file is gone or half written."""
    out = []

    def walk(v):
        if isinstance(v, dict):
            for k, x in v.items():
                if k in TOKEN_KEYS and isinstance(x, str):
                    parts = x.split(".")
                    out.extend(p for p in (parts[1:] if len(parts) == 3 else [x]) if len(p) >= WINDOW)
                else:
                    walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    try:
        with open(path, encoding="utf-8") as f:
            walk(json.load(f))
    except (OSError, ValueError):
        pass
    return out


def leaks(text, secrets):
    """Whether `text` holds any WINDOW characters of any secret."""
    windows = {s[i:i + WINDOW] for s in secrets for i in range(len(s) - WINDOW + 1)}
    return any(text[i:i + WINDOW] in windows for i in range(len(text) - WINDOW + 1))


def over_rate():
    """Count this review against the hourly cap; True if it is over."""
    now = time.monotonic()
    with _started_lock:
        while _started and now - _started[0] > 3600:
            _started.popleft()
        if len(_started) >= PER_HOUR:
            return True
        _started.append(now)
        return False


def codex_config(tree):
    """config.toml for the review's CODEX_HOME: the permissions profile its
    shell runs under. No --sandbox on the command line, which could stand in
    for the profile."""
    q = json.dumps
    return (
        'default_permissions = "review"\n'
        "[permissions.review.filesystem]\n"
        f'":minimal" = "read"\n{q(CODEX_ROOT)} = "read"\n{q(tree)} = "read"\n'
    )


def codex_command(req, tree, answer):
    cmd = [
        CODEX, "exec", "--skip-git-repo-check", "--ephemeral",
        "--cd", tree, "--output-last-message", answer,
        "-c", f'model_reasoning_effort="{req["effort"]}"',
        "-c", "project_doc_max_bytes=0",
        "-c", 'developer_instructions=""',
        "-c", "skills.include_instructions=false",
        "-c", 'web_search="disabled"',
    ]
    for feature in DISABLED:
        cmd += ["--disable", feature]
    if req.get("model"):
        cmd += ["-c", f'model="{req["model"]}"']
    return cmd + ["-"]


def save_login(src, login):
    """Copy a login Codex refreshed back to the login folder, atomically."""
    with open(src, "rb") as f:
        new = f.read()
    with open(login, "rb") as f:
        if f.read() == new:
            return
    fd, tmp = tempfile.mkstemp(dir=LOGIN_DIR, prefix=".auth.")
    with os.fdopen(fd, "wb") as f:
        f.write(new)
    os.chmod(tmp, 0o600)
    os.replace(tmp, login)
    log("LOGIN refreshed")


def hung_up(conn):
    """Whether the client is gone. It shuts down its writing half once the
    request is sent, so the end of the stream says nothing; a hang up (both
    halves closed, as when its L2 run is stopped or killed) does."""
    p = select.poll()
    p.register(conn, 0)
    return any(ev & (select.POLLHUP | select.POLLERR | select.POLLNVAL) for _, ev in p.poll(0))


GONE = {"rc": 125, "out": "", "err": "review-broker: the client hung up\n"}


def review(req, rid, gone=lambda: False):
    """Run one review. The reply, as a dict. gone says whether the client
    has hung up, looked at as often as the login is."""
    login = os.path.join(LOGIN_DIR, "auth.json")
    if not os.path.isfile(login):
        return {"rc": 125, "out": "", "err": "review-broker: no Codex login; on the host: host/workbench review-login\n"}
    try:
        data = base64.b64decode(req["tree"], validate=True)
    except ValueError:
        return {"rc": 2, "out": "", "err": "review-broker: the tree is not base64\n"}
    if len(data) > MAX_BYTES:
        return {"rc": 126, "out": "", "err": f"review-broker: refused: the tree is {len(data)} bytes, over REVIEW_MAX_BYTES ({MAX_BYTES})\n"}
    work = tempfile.mkdtemp(prefix=f"review-{rid}-")
    try:
        tree = os.path.join(work, "tree")
        home = os.path.join(work, "home")
        codex_home = os.path.join(home, ".codex")
        os.makedirs(tree)
        os.makedirs(codex_home, mode=0o700)
        try:
            unpack(data, tree)
        except (ValueError, OSError, tarfile.TarError) as e:
            return {"rc": 126, "out": "", "err": f"review-broker: refused: {e}\n"}
        # A client that left while it waited, or while its tree was
        # unpacked, starts no reviewer and takes no slot of the hour.
        if gone():
            log("GONE", rid, "before the review")
            return GONE
        # Counted here, once the request is one that would really run.
        if over_rate():
            log("REFUSE", rid, "hourly cap")
            return {"rc": 126, "out": "", "err": f"review-broker: refused: {PER_HOUR} reviews in the last hour (REVIEW_PER_HOUR)\n"}
        shutil.copy2(login, os.path.join(codex_home, "auth.json"))
        with open(os.path.join(codex_home, "config.toml"), "w", encoding="utf-8") as f:
            f.write(codex_config(tree))
        answer = os.path.join(work, "answer.md")
        keep = ("PATH", "LANG", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy", "SSL_CERT_FILE")
        env = {k: v for k, v in os.environ.items() if k in keep}
        env.update(HOME=home, CODEX_HOME=codex_home, TMPDIR=work)
        # Every token value the login held, before the run and at each look
        # during it: a refresh replaces the stored one before the reply is
        # checked, and a fragment of the old one must still be caught.
        seen = login_values(login)
        rc, err = run_codex(req, tree, answer, env, os.path.join(codex_home, "auth.json"), login, seen, gone)
        if rc is None:
            log("GONE", rid, "review stopped")
            return GONE
        out = ""
        if os.path.isfile(answer):
            with open(answer, encoding="utf-8", errors="replace") as f:
                out = f.read()
        secrets = seen + login_values(login) + login_values(os.path.join(codex_home, "auth.json"))
        # stderr goes back only when the review failed; when it did not,
        # it is not checked (Codex echoes the prompt there).
        if leaks(out, secrets) or (rc and leaks(err, secrets)):
            return {"rc": 126, "out": "", "err": "review-broker: the reply held part of the reviewer's login and was withheld\n"}
        # Codex's own log on stderr is long; its tail says what went wrong.
        return {"rc": rc, "out": out, "err": err[-4000:] if rc else ""}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def keep_login(src, login):
    """save_login, logging rather than failing."""
    try:
        save_login(src, login)
    except OSError as e:
        log("LOGIN not saved:", e)


def run_codex(req, tree, answer, env, auth, login, seen, gone=lambda: False):
    """Run the review: (status, stderr), or (None, None) once the client
    hung up and the reviewer was killed. A login Codex refreshes is copied
    back as soon as it changes, not only at the end, so a broker stopped
    mid review does not lose a rotated token."""
    p = subprocess.Popen(
        codex_command(req, tree, answer), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE, env=env, cwd=tree, text=True,
        # A group of its own, so a timeout kills whatever it started too.
        start_new_session=True,
    )
    deadline = time.monotonic() + TIMEOUT
    pending = req["prompt"]
    _running.update(auth=auth, login=login, proc=p)
    try:
        return wait_codex(p, pending, deadline, auth, login, seen, gone)
    finally:
        _running.clear()


def wait_codex(p, pending, deadline, auth, login, seen, gone=lambda: False):
    while True:
        try:
            _, err = p.communicate(pending, timeout=min(POLL, max(deadline - time.monotonic(), 0)))
            keep_login(auth, login)
            return p.returncode, err
        except subprocess.TimeoutExpired:
            pending = None
            if time.monotonic() >= deadline:
                # Killed first, so no refresh lands after the last save.
                stop(p)
                keep_login(auth, login)
                return 124, f"review-broker: the review took longer than {TIMEOUT}s\n"
            if gone():
                # Nobody reads the answer: the reviewer goes, as on a timeout.
                stop(p)
                keep_login(auth, login)
                return None, None
            keep_login(auth, login)
            seen.extend(login_values(auth))


def stop(p):
    """Kill the reviewer's whole process group, and wait for its pipes a few
    seconds at most: a process that left the group could hold them open."""
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        p.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        p.stderr.close()
        p.wait()


def last_line(text):
    lines = [re.sub(r"[*`_]", "", x).strip() for x in text.splitlines()]
    lines = [x for x in lines if x]
    return lines[-1][:80] if lines else "-"


def handle(req, rid, gone=lambda: False):
    why = check(req)
    if why is not None:
        log("REFUSE", rid, why)
        return {"rc": 126, "out": "", "err": f"review-broker: refused: {why}\n"}
    log("REVIEW", rid, req["reviewer"], req.get("model") or "default", req["effort"],
        f"prompt={len(req['prompt'])}", f"tree={len(req['tree']) * 3 // 4}")
    if not _waiting.acquire(blocking=False):
        log("BUSY", rid, "queue full")
        return {"rc": 126, "out": "", "err": f"review-broker: refused: {MAX_WAITING} requests already wait\n"}
    try:
        got = wait_turn(gone)
    finally:
        _waiting.release()
    if got is None:
        log("GONE", rid, "while waiting")
        return GONE
    if not got:
        log("BUSY", rid)
        return {"rc": 124, "out": "", "err": f"review-broker: the review before this one still runs after {TIMEOUT}s\n"}
    try:
        start = time.monotonic()
        reply = review(req, rid, gone)
        if reply is GONE:
            return reply
        log("DONE", rid, f"rc={reply['rc']}", f"{time.monotonic() - start:.0f}s", last_line(reply["out"]))
        return reply
    finally:
        _one_at_a_time.release()


def wait_turn(gone):
    """Wait for the review before this one, up to TIMEOUT, looking every
    POLL seconds whether the client hung up: True for this one's turn,
    False after TIMEOUT, None once the client is gone."""
    deadline = time.monotonic() + TIMEOUT
    while not _one_at_a_time.acquire(timeout=max(min(POLL, deadline - time.monotonic()), 0)):
        if time.monotonic() >= deadline:
            return False
        if gone():
            return None
    # Gone just as its turn came: the next request goes first, rather than
    # wait for this one's tree to be unpacked.
    if gone():
        _one_at_a_time.release()
        return None
    return True


def read_request(conn):
    """The request line, read within READ_TIMEOUT seconds in all (not per
    read, which a client sending a byte at a time would stretch for ever),
    and at most MAX_LINE + 1 bytes of it."""
    deadline = time.monotonic() + READ_TIMEOUT
    buf = bytearray()
    while b"\n" not in buf and len(buf) <= MAX_LINE:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("the request did not arrive in time")
        conn.settimeout(left)
        chunk = conn.recv(min(1 << 20, MAX_LINE + 1 - len(buf)))
        if not chunk:
            break
        buf += chunk
    # Replies are written under a timeout too, so a client that stops
    # reading cannot hold its connection slot for ever.
    conn.settimeout(READ_TIMEOUT)
    return bytes(buf.split(b"\n", 1)[0] + b"\n" if b"\n" in buf else buf)


def drain(conn):
    """Read what is left of a refused request, for READ_TIMEOUT at most, so
    closing does not reset the connection before the client reads the
    refusal."""
    deadline = time.monotonic() + READ_TIMEOUT
    try:
        while (left := deadline - time.monotonic()) > 0:
            conn.settimeout(left)
            if not conn.recv(1 << 20):
                return
    except OSError:
        return


def serve(conn, rid):
    try:
        answer(conn, rid)
    finally:
        _conns.release()


def answer(conn, rid):
    with conn:
        try:
            line = read_request(conn)
            if len(line) > MAX_LINE:
                conn.sendall(json.dumps({"rc": 126, "out": "", "err": "review-broker: refused: request too large\n"}).encode())
                drain(conn)
                return
            req = json.loads(line)
            if not isinstance(req, dict):
                raise ValueError
        except ValueError:
            try:
                conn.sendall(b'{"rc":2,"out":"","err":"review-broker: malformed request\\n"}')
            except OSError:
                log("GONE", rid)
            return
        except OSError:
            log("GONE", rid, "before the request arrived")
            return
        try:
            reply = handle(req, rid, lambda: hung_up(conn))
        except Exception as e:  # noqa: BLE001 # whatever it was, the client gets an answer
            log("ERROR", rid, repr(e))
            reply = {"rc": 125, "out": "", "err": f"review-broker: failed: {e!r}\n"}
        try:
            conn.sendall(json.dumps(reply).encode())
        except OSError:
            log("GONE", rid)


def on_stop(_signum, _frame):
    """A stop (podman stop, restart-review-broker) saves a token the running
    review refreshed since the last look, before the tmpfs holding it goes."""
    # One copy: the review's own thread clears the record when it ends.
    running = dict(_running)
    if running:
        # The reviewer goes first, so no refresh lands after the save.
        try:
            os.killpg(running["proc"].pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        keep_login(running["auth"], running["login"])
    log("review-broker: stopping")
    sys.exit(0)


def main():
    signal.signal(signal.SIGTERM, on_stop)
    if not os.path.isdir(SOCK_DIR):
        print(f"review-broker: no {SOCK_DIR} to listen in; the host mounts it", file=sys.stderr)
        sys.exit(1)
    path = os.path.join(SOCK_DIR, "review.sock")
    if os.path.exists(path):
        os.unlink(path)
    s = socket.socket(socket.AF_UNIX)
    s.bind(path)
    os.chmod(path, 0o660)
    s.listen()
    have = "a login" if os.path.isfile(os.path.join(LOGIN_DIR, "auth.json")) else "no login yet (host/workbench review-login)"
    log(f"review-broker: listening on {path}, {have}, models: {', '.join(sorted(m or 'default' for m in MODELS))},"
        f" {PER_HOUR} an hour, {TIMEOUT}s each")
    n = 0
    while True:
        conn, _ = s.accept()
        n += 1
        if not _conns.acquire(blocking=False):
            log("BUSY", n, "too many connections")
            conn.close()
            continue
        try:
            threading.Thread(target=serve, args=(conn, n), daemon=True).start()
        except RuntimeError as e:
            log("BUSY", n, repr(e))
            _conns.release()
            conn.close()


if __name__ == "__main__":
    main()
