"""adb broker: run allowlisted commands on one Android device, holding it.

The device is the credential here. It holds personal data, and an adb shell
reads most of it and has a network of its own, so no workbench and no L2
container is given it (docs/LAYERS.md, "Android devices"). This container
is: the host passes it the device's USB node and nothing else, and the
workbench reaches it through a unix socket per session level, as it reaches
the gh broker.

A request is one JSON line, {"argv": [...], "length": N}. For an install
(N > 0) the broker answers "continue" once the request passes its checks,
and only then do the N bytes of the APK follow. The reply is one JSON
object, {"rc": int, "out": str, "err": str}, with "data" (base64) for a
screenshot. Every
request is logged with its level, so `podman logs adb-broker` is the record
of what was done on the device.

The commands are the broker's own, not adb's, each a fixed form:

  devices                          the device, if connected
  install                          the APK that follows the request
  start PACKAGE                    launch it
  logcat PACKAGE [LINES]           its log lines, by its uid
  screencap PACKAGE                a PNG of the screen, while it is in front
  ui PACKAGE                       its view tree, while it is in front
  input PACKAGE tap X Y | swipe X1 Y1 X2 Y2 [MS] | text TEXT | keyevent KEY
                                    while it is in front
  stop PACKAGE                     force stop it
  uninstall PACKAGE, clear PACKAGE remove it, or clear its data

allowlist.json names the hardened level's commands and allowlist.<level>.json
what each other level adds (docs/MODES.md). Whatever a list says, these hold
in the code at every level:

- Only the device ADB_BROKER_SERIAL is ever addressed.
- install takes only a package whose name matches ADB_BROKER_PACKAGES
  (patterns, comma separated) and that is not on the device already unless
  this broker installed it, so nothing of the device owner's is replaced.
- Every other command names a package this broker installed, and only while
  that install is still the one on the device: the broker keeps each
  package's last update time from its install (in STATE_DIR, a file per
  device serial, so a restart keeps them and another device starts empty),
  and a package updated or replaced since by anything else is dropped, as
  the device owner's. An install whose time could not be read is in reach
  of nothing but a new install through the broker, which confirms it.
- What sees or touches the screen runs on the device behind a check, in the
  same shell, that the package's activity is the one in front, and what reads
  the screen is checked again after it and thrown away if that changed. Keys
  are a few that act inside an app (no home, app switch, power or volume).
- The device is asked about a package in every user (a work profile too),
  and a device that does not answer fails the request without forgetting
  anything. A log is read by uid only for a package with a uid of its own.
- Nothing else: no free form shell, no push or pull, no forward or reverse,
  no root, remount, reboot, tcpip or backup.

A request is read with a deadline and refused before its APK is read when
its command is not an install the level allows; at most SLOTS requests are
served at once.

Exit status codes in a reply: 126 refused (the message says why), 124 timed
out, 2 malformed request, 75 busy, else adb's own.
"""
import base64
import fnmatch
import json
import os
import re
import selectors
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import xml.etree.ElementTree as ET

ETC = os.environ.get("ADB_BROKER_ETC", "/etc/adb-broker")
SOCK_DIR = os.environ.get("ADB_BROKER_DIR", "/run/adb-broker")
STATE_DIR = os.environ.get("HOME", "/var/lib/adb-broker")
LEVELS = ("hardened", "supervised", "unattended")
COMMANDS = frozenset(
    {"devices", "install", "start", "logcat", "screencap", "ui", "input", "stop", "uninstall", "clear"}
)
MAX_APK = 1 << 30
MAX_LINES = 5000
# A device call; an install, which pushes the APK first, gets longer.
TIMEOUT = 60
INSTALL_TIMEOUT = 300
READ_TIMEOUT = 60
# How long a request waits for the device behind another one; the client
# waits long enough for that and every device call of an install.
QUEUE_WAIT = 20
SLOTS = 4
# Busy replies being sent at once, each after reading the request it
# answers so the client gets it rather than a reset; beyond that a
# connection is closed unanswered.
REJECTS = 8
PACKAGE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$")
SERIAL = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
# Printable ASCII but %, which `input text` reads as an escape (%s, a space).
TEXT = re.compile(r"^[ -$&-~]{1,200}$")
KEYS = frozenset(
    f"KEYCODE_{k}" for k in (
        "BACK", "ENTER", "TAB", "SPACE", "DEL", "FORWARD_DEL", "ESCAPE", "MOVE_HOME", "MOVE_END",
        "PAGE_UP", "PAGE_DOWN", "DPAD_UP", "DPAD_DOWN", "DPAD_LEFT", "DPAD_RIGHT", "DPAD_CENTER",
    )
)
NOT_IN_FRONT = "adb-broker-not-in-front"
CHANGED = "adb-broker-changed"
UNREAD = "adb-broker-unread"
# An install the device took whose update time could not be read: never
# adopted on its own, only confirmed by installing it again.
PENDING = "pending"
SCRATCH = "/data/local/tmp/adb-broker"


def read_lists(etc=ETC):
    """Each level's commands: the hardened list from allowlist.json, and
    every other level the one before it plus its allowlist.<level>.json.
    A name the broker does not know, or a file shaped otherwise, stops it."""
    policies, current = {}, frozenset()
    for level in LEVELS:
        name = "allowlist.json" if level == "hardened" else f"allowlist.{level}.json"
        try:
            with open(os.path.join(etc, name)) as f:
                doc = json.load(f)
        except FileNotFoundError:
            if level == "hardened":
                raise
            doc = {}
        key = "commands" if level == "hardened" else "add"
        if not isinstance(doc, dict) or set(doc) - {"comment", key}:
            raise ValueError(f"{name}: only comment and {key}")
        names = doc.get(key, [])
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ValueError(f"{name}: {key} is a list of command names")
        unknown = set(names) - COMMANDS
        if unknown:
            raise ValueError(f"{name}: no such command {', '.join(sorted(unknown))}")
        current = current | frozenset(names)
        policies[level] = current
    return policies


def patterns(value):
    """The package patterns from ADB_BROKER_PACKAGES."""
    return [p.strip() for p in (value or "").split(",") if p.strip()]


class Device:
    """The one device, through adb, and the packages the broker installed
    there, each with its install's last update time. `run` is
    subprocess.run, replaced in tests."""

    def __init__(self, serial, allowed, run=subprocess.run, state=None):
        self.serial = serial
        self.allowed = allowed
        self.run = run
        self.state = state or os.path.join(STATE_DIR, f"installed-{serial}.json")
        self.lock = threading.Lock()
        try:
            with open(self.state) as f:
                loaded = json.load(f)
        except (OSError, ValueError):
            loaded = {}
        self.installed = {}
        if isinstance(loaded, dict):
            self.installed = {k: v for k, v in loaded.items() if PACKAGE.match(k) and isinstance(v, str)}

    def save(self):
        tmp = self.state + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.installed, f)
        os.replace(tmp, self.state)

    def adb(self, *args, binary=False, timeout=TIMEOUT):
        p = self.run(
            ["adb", "-s", self.serial, *args],
            capture_output=True, timeout=timeout,
            **({} if binary else {"encoding": "utf-8", "errors": "replace"}),
        )
        return p.returncode, p.stdout, p.stderr

    def shell(self, *args):
        """adb shell, each argument quoted for the device's shell, which is
        what joins and runs them."""
        return self.adb("shell", " ".join(shlex.quote(a) for a in args))

    def package_dump(self, package):
        """`dumpsys package` for `package`, which knows it in every user
        (a work profile too), or DeviceError when the device did not
        answer: an offline device is not an absent package."""
        rc, out, err = self.shell("dumpsys", "package", package)
        if rc != 0 or not out.strip():
            raise DeviceError((err or out or "no answer").strip())
        return out

    def present(self, package):
        """Whether `package` is on the device, in any user."""
        return f"Package [{package}]" in self.package_dump(package)

    def stamp(self, package):
        """The package's last update time on the device, or None when it is
        not there."""
        out = self.package_dump(package)
        m = re.search(r"^\s*lastUpdateTime=(.+)$", out, re.M)
        return m.group(1).strip() if f"Package [{package}]" in out and m else None

    def uid(self, package):
        """The package's uid, or None when it has none of its own: a uid
        shared with another package would bring that one's log too."""
        rc, out, err = self.shell("cmd", "package", "list", "packages", "-U")
        if rc != 0:
            raise DeviceError((err or "no answer").strip())
        uids = dict(m.groups() for m in re.finditer(r"^package:(\S+) uid:(\d+)", out, re.M))
        mine = uids.get(package)
        return mine if mine and list(uids.values()).count(mine) == 1 else None

    def guarded(self, package, command, then=None):
        """`command` run on the device only while `package`'s activity is
        the one in front, checked in the same device shell, before it and,
        for what reads the screen, after it too: a screen that changed under
        it is thrown away (`then` is the file it wrote)."""
        # Resumed is not enough: the notification shade or Quick Settings
        # can hold the input focus over a resumed activity. Its window must
        # have the focus too.
        def front(on_fail=""):
            return "; ".join(
                f'case "$({source})" in *" {package}/"*) ;; *) {on_fail}echo {NOT_IN_FRONT}; exit 3 ;; esac'
                for source in (
                    "dumpsys activity activities 2>/dev/null | grep -m 1 -E 'topResumedActivity|mResumedActivity'",
                    "dumpsys window 2>/dev/null | grep -m 1 mCurrentFocus",
                )
            )

        script = f"{front()}; {' '.join(shlex.quote(c) for c in command)} || exit $?"
        if then:
            # Removed first too, so a file left by an earlier capture never
            # passes for this one's when the command writes nothing.
            script = f"rm -f {shlex.quote(then)}; {script}; {front(f'rm -f {shlex.quote(then)}; ')}"
        return self.adb("shell", script)


    def as_installed(self, package, command):
        """`command` run on the device only while `package` still has the
        last update time the broker recorded, read in the same device shell
        just before it. A check made by an earlier adb call would miss an
        update landing between the two; pm has no form that takes the
        install it acts on, so this is as close as the check gets: an update
        landing between that read and pm still goes through. A time that
        cannot be read (dumpsys failed, or the package is gone) refuses
        without saying the package changed, so its record is kept."""
        check = (
            f"s=$(dumpsys package {shlex.quote(package)} 2>/dev/null | grep -m 1 lastUpdateTime= "
            "| sed -e 's/^[[:space:]]*lastUpdateTime=//' -e 's/[[:space:]]*$//'); "
            f'[ -n "$s" ] || {{ echo {UNREAD}; exit 5; }}; '
            f'[ "$s" = {shlex.quote(self.installed[package])} ] || {{ echo {CHANGED}; exit 4; }}'
        )
        return self.adb("shell", f"{check}; {' '.join(shlex.quote(c) for c in command)}")


class DeviceError(Exception):
    """The device did not answer (offline, unplugged, not authorized)."""


def refuse(why):
    return {"rc": 126, "out": "", "err": f"adb-broker: refused: {why}\n"}


def reply(rc, out="", err=""):
    return {"rc": rc, "out": out, "err": err}


def package_of(apk, run=subprocess.run):
    """The package name aapt reads from an APK, or None."""
    p = run(["aapt", "dump", "badging", apk], capture_output=True, text=True, timeout=TIMEOUT)
    m = re.search(r"^package: name='([^']+)'", p.stdout, re.M) if p.returncode == 0 else None
    return m.group(1) if m else None


def owned(device, package, reinstall=False):
    """None when `package` is the broker's own install, still as it left
    it and in user 0 alone; else the refusal, dropping a package changed
    since. An install whose time could not be read (the device dropped off
    just after) is refused to everything but a `reinstall`: what is on the
    device then cannot be told from a copy put there since."""
    if package not in device.installed:
        return refuse(f"{package} was not installed by this broker, so it is not in reach")
    out = device.package_dump(package)
    stamp = device.stamp(package)
    if stamp is None:
        del device.installed[package]
        device.save()
        return refuse(f"{package} is no longer on the device; install puts it back")
    if device.installed[package] == PENDING:
        if not reinstall:
            return refuse(f"{package}'s install could not be confirmed (the device stopped answering just after); "
                          "install it again through the broker to take it back")
    elif stamp != device.installed[package]:
        del device.installed[package]
        device.save()
        return refuse(f"{package} changed on the device since this broker installed it; it is the device owner's now")
    if re.search(r"^\s*User [1-9]\d*:.*\binstalled=true", out, re.M):
        return refuse(f"{package} is installed in another user on the device too; that copy is the device owner's")
    return None


def unknown(rc, package, how, out="", err=""):
    """The reply to an install whose outcome is unknown; nothing of it is
    recorded."""
    why = f"the install of {package} {how} and may have finished on the device"
    fix = "if it is there now, it counts as the device owner's: remove it from the device, then install again"
    return reply(rc, out, f"{err}adb-broker: {why}; {fix}\n")


def install(device, apk):
    package = package_of(apk, device.run)
    if package is None or not PACKAGE.match(package):
        return refuse("not an APK whose package name aapt can read")
    if not any(fnmatch.fnmatchcase(package, p) for p in device.allowed):
        return refuse(f"{package} matches none of the packages the host allows (WORKBENCH_ADB_PACKAGES)")
    if package in device.installed and not device.present(package):
        # Removed from the device since (by its owner, say): forgotten, and
        # installed afresh like any other.
        del device.installed[package]
        device.save()
    if package in device.installed:
        why = owned(device, package, reinstall=True)
        if why is not None:
            return why
    elif device.present(package):
        return refuse(f"{package} is already on the device and was not installed here; it is the device owner's")
    # A streamed install splices the APK from the broker's tmpfs, which the
    # kernel refuses (measured 2026-12-08: "splice failed: EINVAL"); a push
    # then install does not.
    # pm replaces by default (its -r is ignored); -R makes a first install
    # fail rather than replace a copy the owner put there while the APK was
    # on its way. -r stays for its own install, for older devices.
    before = device.installed.get(package)
    replace = "-r" if before is not None else "-R"
    if before is not None:
        # Fail closed: an update's record is dropped on disk before it
        # starts, so one that ends unknown (a timeout, a crash, a restart)
        # leaves nothing that would let a retry replace the package.
        del device.installed[package]
        try:
            device.save()
        except OSError as e:
            device.installed[package] = before
            return reply(1, "", f"adb-broker: {package} was not updated: the broker could not save its record first ({e})\n")
    try:
        rc, out, err = device.adb("install", replace, "--no-streaming", "--user", "0", apk, timeout=INSTALL_TIMEOUT)
    except subprocess.TimeoutExpired:
        # Android may have committed it before adb gave up: whatever is
        # there is the owner's until they remove it.
        return unknown(124, package, f"timed out after {INSTALL_TIMEOUT}s")
    if rc != 0:
        if rc < 0 or "Failure [" not in out + err:
            # Killed by a signal, or ended without Android's own refusal:
            # it may have committed, so the same as a timeout.
            return unknown(1, package, f"ended without a result (adb exit status {rc})", out, err)
        # Android refused it ("Failure [...]"), which changed nothing on
        # the device: an update's record comes back (and stays dropped if
        # that cannot be saved).
        if before is not None:
            device.installed[package] = before
            try:
                device.save()
            except OSError:
                del device.installed[package]
        return reply(rc, out, err)
    try:
        device.installed[package] = device.stamp(package) or PENDING
    except (DeviceError, subprocess.TimeoutExpired):
        device.installed[package] = PENDING
    try:
        device.save()
    except OSError as e:
        # Memory goes back to what is on disk (no record), so nothing acts
        # on a record a restart would not have.
        del device.installed[package]
        why = f"{package} is installed, but the broker could not record it ({e})"
        fix = "remove it from the device before installing it here again"
        return reply(1, out, f"adb-broker: {why}, so it counts as the device owner's: {fix}\n")
    return reply(rc, out, err)


def input_args(rest):
    """The `input` arguments for the device, or None when they are not one
    of the fixed forms."""
    if not rest:
        return None
    kind, args = rest[0], rest[1:]
    numbers = all(re.fullmatch(r"\d{1,5}", a) for a in args)
    if kind == "tap" and len(args) == 2 and numbers:
        return ["input", "tap", *args]
    if kind == "swipe" and len(args) in (4, 5) and numbers:
        return ["input", "swipe", *args]
    if kind == "keyevent" and len(args) == 1 and args[0] in KEYS:
        return ["input", "keyevent", args[0]]
    if kind == "text" and len(args) == 1 and TEXT.match(args[0]):
        return ["input", "text", args[0].replace(" ", "%s")]
    return None


def view_tree(xml_text, package):
    """The nodes of `package` in a uiautomator dump, one JSON object a line:
    the other apps' nodes (the status bar, a notification) are left out."""
    start = xml_text.find("<?xml")
    end = xml_text.rfind("</hierarchy>")
    if start < 0 or end < 0:
        return None
    try:
        root = ET.fromstring(xml_text[start:end + len("</hierarchy>")])
    except ET.ParseError:
        return None
    keep = ("text", "resource-id", "content-desc", "class", "bounds", "clickable", "checked", "enabled", "focused")
    lines = []
    for node in root.iter("node"):
        if node.get("package") == package:
            lines.append(json.dumps({k: node.get(k) for k in keep if node.get(k) not in (None, "", "false")}))
    return "\n".join(lines) + ("\n" if lines else "")


def screen(device, package, command, path):
    """Run `command` (writing `path` on the device) behind the front check,
    then read `path` back and remove it. (rc, bytes, err) or a refusal."""
    rc, out, err = device.guarded(package, command, then=path)
    if rc == 3 and NOT_IN_FRONT in out:
        return refuse(f"{package} is not in front, so the screen is not its")
    if rc != 0:
        return reply(rc, "", err or out)
    # exec-out is a raw stream with no exit status of the command it ran,
    # so what came back is checked for what was asked.
    rc, data, err = device.adb("exec-out", "cat", path, binary=True)
    device.shell("rm", "-f", path)
    expected = b"\x89PNG" if path.endswith(".png") else b"<?xml"
    if rc == 0 and not data.startswith(expected):
        return reply(1, "", f"adb-broker: {path} did not come back from the device\n")
    return rc, data, err


def handle(device, policy, argv, apk=None):
    """The reply to one request, at the level whose commands are `policy`;
    a device that does not answer fails the request and changes nothing."""
    try:
        return act(device, policy, argv, apk)
    except DeviceError as e:
        return reply(1, "", f"adb-broker: the device did not answer ({e})\n")


def act(device, policy, argv, apk=None):
    """The reply to one request, at the level whose commands are `policy`."""
    why = early_refusal(policy, argv, apk is not None)
    if why is not None:
        return why
    command, rest = argv[0], argv[1:]
    if command == "devices":
        rc, out, err = device.adb("get-state")
        return reply(rc, f"{device.serial}\t{out.strip()}\n" if rc == 0 else "", err)
    if command == "install":
        return install(device, apk)
    if not rest or not PACKAGE.match(rest[0]):
        return refuse(f"{command} names a package first")
    package, rest = rest[0], rest[1:]
    simple = command in ("start", "stop", "uninstall", "clear", "screencap", "ui")
    if simple and rest:
        return refuse(f"{command} takes a package only")
    if command == "logcat" and (len(rest) > 1 or (rest and not re.fullmatch(r"[1-9]\d{0,3}", rest[0]))):
        return refuse("logcat takes a package and an optional number of lines")
    args = input_args(rest) if command == "input" else None
    if command == "input" and args is None:
        return refuse(f"input is tap X Y, swipe X1 Y1 X2 Y2 [MS], text TEXT (printable ASCII, no %) "
                      f"or keyevent with one of {', '.join(sorted(KEYS))}")
    why = owned(device, package)
    if why is not None:
        return why
    if command == "start":
        return reply(*device.shell("monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1"))
    if command == "stop":
        return reply(*device.shell("am", "force-stop", package))
    if command in ("clear", "uninstall"):
        rc, out, err = device.as_installed(package, ("pm", command, "--user", "0", package))
        if rc == 4 and CHANGED in out:
            del device.installed[package]
            device.save()
            return refuse(f"{package} changed on the device since this broker installed it; it is the device owner's now")
        if rc == 5 and UNREAD in out:
            return refuse(f"could not read {package}'s update time on the device, so nothing was done; try again")
        if command == "uninstall" and rc == 0:
            del device.installed[package]
            device.save()
        return reply(rc, out, err)
    if command == "logcat":
        uid = device.uid(package)
        if uid is None:
            return refuse(f"{package} has no uid of its own, so its log would hold another package's too")
        lines = min(int(rest[0]) if rest else 200, MAX_LINES)
        # The whole buffer, filtered by uid, and its last lines kept here:
        # logcat's own -t counts lines before the uid filter, so on a busy
        # device the package's lines fall outside it (measured 2026-12-08: an
        # empty answer while the app was logging).
        rc, out, err = device.adb("logcat", "-d", f"--uid={uid}")
        kept = out.splitlines(keepends=True)[-lines:] if rc == 0 else []
        return reply(rc, "".join(kept), err)
    if command == "input":
        rc, out, err = device.guarded(package, args)
        if rc == 3 and NOT_IN_FRONT in out:
            return refuse(f"{package} is not in front, so the screen is not its")
        return reply(rc, out, err)
    if command == "screencap":
        result = screen(device, package, ("screencap", "-p", f"{SCRATCH}.png"), f"{SCRATCH}.png")
        if isinstance(result, dict):
            return result
        rc, data, err = result
        answer = reply(rc, "", err.decode(errors="replace"))
        if rc == 0:
            answer["data"] = base64.b64encode(data).decode()
        return answer
    result = screen(device, package, ("uiautomator", "dump", f"{SCRATCH}.xml"), f"{SCRATCH}.xml")
    if isinstance(result, dict):
        return result
    rc, data, err = result
    tree = view_tree(data.decode(errors="replace"), package) if rc == 0 else None
    if tree is None:
        return reply(rc or 1, "", err.decode(errors="replace") or "adb-broker: no view tree in the dump\n")
    return reply(0, tree)


def early_refusal(policy, argv, has_apk):
    """The refusal a request gets from its command line alone, before any
    APK is read or anything runs, else None."""
    if not argv or argv[0] not in COMMANDS:
        return refuse(f"not a command of the broker: {' '.join(argv)[:80]}")
    if argv[0] not in policy:
        return refuse(f"'{argv[0]}' is not allowed at this session level")
    if (argv[0] == "install") != has_apk or (argv[0] == "install" and argv[1:]):
        return refuse("install takes the APK the client sends, and no arguments; nothing else takes one")
    return None


def receive(conn, policy):
    """(argv, the APK's path or None, None), or (None, None, reply) when
    the request is malformed or refused before its APK is read. The APK
    is written to a file of its own."""
    f = conn.makefile("rb")
    try:
        line = f.readline(65536)
        if not line.endswith(b"\n"):
            raise ValueError("no whole line")
        req = json.loads(line)
        argv = [str(a) for a in req["argv"]]
        length = req.get("length") or 0
        if type(length) is not int:
            raise TypeError("length is not an integer")
    except (ValueError, KeyError, TypeError, AttributeError):
        return None, None, reply(2, "", "adb-broker: malformed request\n")
    if not 0 <= length <= MAX_APK:
        return None, None, refuse(f"an APK is at most {MAX_APK} bytes")
    why = early_refusal(policy, argv, length > 0)
    if why is not None:
        return argv, None, why
    if not length:
        return argv, None, None
    # The client sends the APK only on this, so a request refused above
    # never has one to leave unread.
    conn.sendall(b"continue\n")
    path, left = None, length
    try:
        fd, path = tempfile.mkstemp(suffix=".apk")
        with os.fdopen(fd, "wb") as out:
            while left:
                chunk = f.read(min(left, 1 << 20))
                if not chunk:
                    break
                out.write(chunk)
                left -= len(chunk)
    except OSError as e:
        if path:
            os.unlink(path)
        return argv, None, reply(2, "", f"adb-broker: the APK could not be received ({e})\n")
    if left:
        os.unlink(path)
        return argv, None, reply(2, "", "adb-broker: the APK ended early\n")
    return argv, path, None


def logged(argv):
    """argv as the log shows it: text typed into an app (a password, say)
    is left out."""
    if argv and argv[0] == "input" and len(argv) > 3 and argv[2] == "text":
        return [*argv[:3], "<text>"]
    return argv


def run_locked(device, policy, argv, apk):
    """handle(), one request on the device at a time: None for one that
    waited QUEUE_WAIT behind another, never run; whatever goes wrong inside
    fails the request, not the broker."""
    if not device.lock.acquire(timeout=QUEUE_WAIT):
        return None
    try:
        return handle(device, policy, argv, apk)
    except subprocess.TimeoutExpired as e:
        return reply(124, "", f"adb-broker: a device call timed out after {e.timeout:g}s\n")
    except Exception as e:  # noqa: BLE001 (a reply rather than a dead thread)
        print(f"adb-broker: request failed: {e!r}", file=sys.stderr, flush=True)
        return reply(1, "", "adb-broker: the request failed inside the broker; its log says why\n")
    finally:
        device.lock.release()


def serve(conn, level, device, policies, slots=None):
    try:
        with conn:
            # Each read waits READ_TIMEOUT at most, and the whole request
            # (an APK included) READ_TIMEOUT in all: a client that trickles
            # it in has its connection cut, and its slot back.
            conn.settimeout(READ_TIMEOUT)
            cut = threading.Timer(READ_TIMEOUT, conn.shutdown, (socket.SHUT_RD,))
            cut.start()
            try:
                argv, apk, early = receive(conn, policies[level])
            finally:
                cut.cancel()
            try:
                result = early if early is not None else run_locked(device, policies[level], argv, apk)
            finally:
                if apk:
                    os.unlink(apk)
            # RUN only for what reached the device's turn; REJECT for a
            # request that never did (malformed, upload failed, busy).
            if result is None:
                result, label = reply(75, "", "adb-broker: busy with another request, try again\n"), "REJECT"
            elif result["rc"] == 126:
                label = "REFUSE"
            else:
                label = "REJECT" if early is not None else "RUN"
            print(label, level, json.dumps(logged(argv)), flush=True)
            conn.sendall(json.dumps(result).encode())
    except OSError:
        # The client went away or never sent its request in time.
        pass
    finally:
        if slots is not None:
            slots.release()


def listen(level, policies):
    folder = os.path.join(SOCK_DIR, level)
    if not os.path.isdir(folder):
        return None
    path = os.path.join(folder, "adb.sock")
    if os.path.exists(path):
        os.unlink(path)
    s = socket.socket(socket.AF_UNIX)
    s.bind(path)
    os.chmod(path, 0o660)
    s.listen()
    print(f"adb-broker: {level} listening on {path}: {' '.join(sorted(policies[level]))}", flush=True)
    return s


def reject(conn, rejects):
    """Answer busy, after reading the request, so the client reads the
    answer rather than a reset from a close over unread bytes."""
    try:
        with conn:
            conn.settimeout(2)
            conn.makefile("rb").readline(65536)
            conn.sendall(json.dumps(reply(75, "", "adb-broker: busy, try again\n")).encode())
    except OSError:
        # Gone already, or too slow to say what it wanted; the others go on.
        pass
    finally:
        rejects.release()


def accept(sock, level, device, policies, slots, rejects=None):
    """Serve one connection on a thread of its own, or answer busy when
    SLOTS are already taken (REJECTS of those at once, then close)."""
    try:
        conn, _ = sock.accept()
    except OSError as e:
        # Out of descriptors, say: this connection is lost, the others go on.
        print(f"adb-broker: accept failed: {e}", file=sys.stderr, flush=True)
        return
    if not slots.acquire(blocking=False):
        if rejects is not None and rejects.acquire(blocking=False):
            threading.Thread(target=reject, args=(conn, rejects), daemon=True).start()
        else:
            conn.close()
        return
    threading.Thread(target=serve, args=(conn, level, device, policies, slots), daemon=True).start()


def main():
    serial = os.environ.get("ADB_BROKER_SERIAL", "")
    allowed = patterns(os.environ.get("ADB_BROKER_PACKAGES"))
    if not SERIAL.match(serial):
        print("adb-broker: set ADB_BROKER_SERIAL to the device's serial (host: WORKBENCH_ADB_SERIAL)", file=sys.stderr)
        sys.exit(1)
    if not allowed:
        print("adb-broker: set ADB_BROKER_PACKAGES to the package patterns it may install (host: WORKBENCH_ADB_PACKAGES)",
              file=sys.stderr)
        sys.exit(1)
    policies = read_lists()
    device = Device(serial, allowed)
    sel = selectors.DefaultSelector()
    for level in LEVELS:
        s = listen(level, policies)
        if s is not None:
            sel.register(s, selectors.EVENT_READ, level)
    if not sel.get_map():
        print(f"adb-broker: no level folder in {SOCK_DIR} to listen in", file=sys.stderr)
        sys.exit(1)
    slots = threading.BoundedSemaphore(SLOTS)
    rejects = threading.BoundedSemaphore(REJECTS)
    while True:
        for key, _ in sel.select():
            accept(key.fileobj, key.data, device, policies, slots, rejects)


if __name__ == "__main__":
    main()
