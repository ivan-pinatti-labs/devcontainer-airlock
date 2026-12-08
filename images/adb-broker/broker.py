"""adb broker: run allowlisted commands on one Android device, holding it.

The device is the credential here. It holds personal data, and an adb shell
reads most of it and has a network of its own, so no workbench and no L2
container is given it (docs/LAYERS.md, "Android devices"). This container
is: the host passes it the device's USB node and nothing else, and the
workbench reaches it through a unix socket per session level, as it reaches
the gh broker.

A request is one JSON line, {"argv": [...], "length": N}, followed by N bytes
(the APK of an install, else nothing). The reply is one JSON object, {"rc":
int, "out": str, "err": str}, with "data" (base64) for a screenshot. Every
request is logged with its level, so `podman logs adb-broker` is the record
of what was done on the device.

The commands are the broker's own, not adb's, each a fixed form:

  devices                          the device, if connected
  install                          the APK that follows the request
  start PACKAGE                    launch it
  logcat PACKAGE [LINES]           its log lines, by its uid
  screencap PACKAGE                a PNG of the screen, while it is in front
  ui PACKAGE                       its view tree, while it is in front
  input PACKAGE tap X Y | swipe X1 Y1 X2 Y2 [MS] | text TEXT | keyevent CODE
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
- Every other command names a package this broker installed. It remembers
  them in memory only, so a restart forgets them all and the device owner's
  apps were never in reach.
- Nothing else: no free form shell, no push or pull, no forward or reverse,
  no root, remount, reboot, tcpip or backup.

Exit status codes in a reply: 126 refused (the message says why), 124 timed
out, 2 malformed request, else adb's own.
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
LEVELS = ("hardened", "supervised", "unattended")
COMMANDS = frozenset(
    {"devices", "install", "start", "logcat", "screencap", "ui", "input", "stop", "uninstall", "clear"}
)
MAX_APK = 1 << 30
MAX_LINES = 5000
TIMEOUT = 300
PACKAGE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$")
SERIAL = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
TEXT = re.compile(r"^[ -~]{1,200}$")
RESUMED = re.compile(r"(?:topResumedActivity|mResumedActivity|ResumedActivity)[:=].*?\s([A-Za-z][\w.]*)/")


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
    """The one device, through adb. `run` is subprocess.run, replaced in
    tests."""

    def __init__(self, serial, allowed, run=subprocess.run):
        self.serial = serial
        self.allowed = allowed
        self.run = run
        self.installed = set()
        self.lock = threading.Lock()

    def adb(self, *args, binary=False):
        p = self.run(
            ["adb", "-s", self.serial, *args],
            capture_output=True, text=not binary, timeout=TIMEOUT,
        )
        return p.returncode, p.stdout, p.stderr

    def shell(self, *args):
        """adb shell, each argument quoted for the device's shell, which is
        what joins and runs them."""
        return self.adb("shell", " ".join(shlex.quote(a) for a in args))

    def present(self, package):
        rc, out, _ = self.shell("pm", "path", package)
        return rc == 0 and out.strip().startswith("package:")

    def uid(self, package):
        rc, out, _ = self.shell("cmd", "package", "list", "packages", "-U", package)
        for line in out.splitlines():
            m = re.match(r"^package:(\S+) uid:(\d+)", line.strip())
            if rc == 0 and m and m.group(1) == package:
                return m.group(2)
        return None

    def in_front(self, package):
        _, out, _ = self.shell("dumpsys", "activity", "activities")
        for line in out.splitlines():
            m = RESUMED.search(line)
            if m:
                return m.group(1) == package
        return False


def refuse(why):
    return {"rc": 126, "out": "", "err": f"adb-broker: refused: {why}\n"}


def reply(rc, out="", err=""):
    return {"rc": rc, "out": out, "err": err}


def package_of(apk, run=subprocess.run):
    """The package name aapt reads from an APK, or None."""
    p = run(["aapt", "dump", "badging", apk], capture_output=True, text=True, timeout=TIMEOUT)
    m = re.search(r"^package: name='([^']+)'", p.stdout, re.M) if p.returncode == 0 else None
    return m.group(1) if m else None


def install(device, apk):
    package = package_of(apk, device.run)
    if package is None or not PACKAGE.match(package):
        return refuse("not an APK whose package name aapt can read")
    if not any(fnmatch.fnmatchcase(package, p) for p in device.allowed):
        return refuse(f"{package} matches none of the packages the host allows (WORKBENCH_ADB_PACKAGES)")
    if package not in device.installed and device.present(package):
        return refuse(f"{package} is already on the device and was not installed here; it is the device owner's")
    rc, out, err = device.adb("install", "-r", apk)
    if rc == 0:
        device.installed.add(package)
    return reply(rc, out, err)


def ints(values, count_ok):
    if len(values) not in count_ok or not all(re.fullmatch(r"\d{1,5}", v) for v in values):
        return None
    return values


def input_args(rest):
    """The `input` arguments for the device, or None when they are not one
    of the fixed forms."""
    if not rest:
        return None
    kind, args = rest[0], rest[1:]
    if kind == "tap" and ints(args, (2,)):
        return ["input", "tap", *args]
    if kind == "swipe" and ints(args, (4, 5)):
        return ["input", "swipe", *args]
    if kind == "keyevent" and len(args) == 1 and re.fullmatch(r"(KEYCODE_[A-Z0-9_]+|\d{1,3})", args[0]):
        return ["input", "keyevent", args[0]]
    if kind == "text" and len(args) == 1 and TEXT.match(args[0]):
        return ["input", "text", args[0].replace("%", "%%").replace(" ", "%s")]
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


def handle(device, policy, argv, apk=None):
    """The reply to one request, at the level whose commands are `policy`."""
    if not argv or argv[0] not in COMMANDS:
        return refuse(f"not a command of the broker: {' '.join(argv)[:80]}")
    command, rest = argv[0], argv[1:]
    if command not in policy:
        return refuse(f"'{command}' is not allowed at this session level")
    if command == "devices":
        rc, out, err = device.adb("get-state")
        return reply(rc, f"{device.serial}\t{out.strip()}\n" if rc == 0 else "", err)
    if command == "install":
        if apk is None or rest:
            return refuse("install takes the APK the client sends, and no arguments")
        return install(device, apk)
    if not rest or not PACKAGE.match(rest[0]):
        return refuse(f"{command} names a package first")
    package, rest = rest[0], rest[1:]
    if package not in device.installed:
        return refuse(f"{package} was not installed by this broker, so it is not in reach")
    if command == "start":
        if rest:
            return refuse("start takes a package only")
        rc, out, err = device.shell("monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1")
        return reply(rc, out, err)
    if command in ("stop", "uninstall", "clear"):
        if rest:
            return refuse(f"{command} takes a package only")
        if command == "stop":
            rc, out, err = device.shell("am", "force-stop", package)
        elif command == "clear":
            rc, out, err = device.shell("pm", "clear", package)
        else:
            rc, out, err = device.adb("uninstall", package)
            if rc == 0:
                device.installed.discard(package)
        return reply(rc, out, err)
    if command == "logcat":
        if len(rest) > 1 or (rest and not re.fullmatch(r"\d{1,4}", rest[0])):
            return refuse("logcat takes a package and an optional number of lines")
        lines = min(int(rest[0]) if rest else 200, MAX_LINES)
        uid = device.uid(package)
        if uid is None:
            return reply(1, "", f"adb-broker: no uid for {package}\n")
        rc, out, err = device.adb("logcat", "-d", "-t", str(lines), f"--uid={uid}")
        return reply(rc, out, err)
    # screencap, ui and input see or touch the screen: only while the
    # package is the one in front.
    if not device.in_front(package):
        return refuse(f"{package} is not in front, so the screen is not its")
    if command == "screencap":
        if rest:
            return refuse("screencap takes a package only")
        rc, out, err = device.adb("exec-out", "screencap", "-p", binary=True)
        result = reply(rc, "", err.decode(errors="replace") if isinstance(err, bytes) else err)
        if rc == 0:
            result["data"] = base64.b64encode(out).decode()
        return result
    if command == "ui":
        if rest:
            return refuse("ui takes a package only")
        rc, out, err = device.adb("exec-out", "uiautomator", "dump", "/dev/tty")
        tree = view_tree(out, package) if rc == 0 else None
        if tree is None:
            return reply(rc or 1, "", err or "adb-broker: no view tree in the dump\n")
        return reply(0, tree)
    args = input_args(rest)
    if args is None:
        return refuse("input is tap X Y, swipe X1 Y1 X2 Y2 [MS], text TEXT (printable ASCII) or keyevent CODE")
    rc, out, err = device.shell(*args)
    return reply(rc, out, err)


def receive(conn):
    """(argv, the APK's path or None) from a connection, or a reply when the
    request is malformed. The APK is written to a file of its own."""
    f = conn.makefile("rb")
    try:
        req = json.loads(f.readline())
        argv = [str(a) for a in req["argv"]]
        length = int(req.get("length") or 0)
    except (ValueError, KeyError, TypeError):
        return None, None, reply(2, "", "adb-broker: malformed request\n")
    if not 0 <= length <= MAX_APK:
        return None, None, refuse(f"an APK is at most {MAX_APK} bytes")
    if not length:
        return argv, None, None
    fd, path = tempfile.mkstemp(suffix=".apk")
    left = length
    with os.fdopen(fd, "wb") as out:
        while left:
            chunk = f.read(min(left, 1 << 20))
            if not chunk:
                break
            out.write(chunk)
            left -= len(chunk)
    if left:
        os.unlink(path)
        return None, None, reply(2, "", "adb-broker: the APK ended early\n")
    return argv, path, None


def serve(conn, level, device, policies):
    with conn:
        argv, apk, early = receive(conn)
        try:
            if early is not None:
                result = early
            else:
                with device.lock:
                    try:
                        result = handle(device, policies[level], argv, apk)
                    except subprocess.TimeoutExpired:
                        result = reply(124, "", f"adb-broker: timed out after {TIMEOUT}s\n")
                print("REFUSE" if result["rc"] == 126 else "RUN", level, json.dumps(argv), flush=True)
        finally:
            if apk:
                os.unlink(apk)
        conn.sendall(json.dumps(result).encode())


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
    while True:
        for key, _ in sel.select():
            conn, _ = key.fileobj.accept()
            threading.Thread(target=serve, args=(conn, key.data, device, policies), daemon=True).start()


if __name__ == "__main__":
    main()
