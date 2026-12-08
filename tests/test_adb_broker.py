"""Tests for images/adb-broker/broker.py and its client, images/workbench/bin/adb.

No device and no adb: the broker's Device is given a stand-in for
subprocess.run that answers by the adb arguments, and records them, so each
case shows what would have run on the device and what was refused before
anything did.
"""

# cspell:words aapt badging keyevent monkey uiautomator screencap socketpair
from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import threading

import pytest
from conftest import REPO_ROOT, load

ETC = REPO_ROOT / "images/adb-broker"
broker = load("images/adb-broker/broker.py", "adb_broker")
client = load("images/workbench/bin/adb", "adb_client")

PKG = "dev.example.app.debug"
RESUMED = f"  topResumedActivity=ActivityRecord{{1a2b u0 {PKG}/.MainActivity t7}}\n"


class Done:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


class Runner:
    """subprocess.run for the broker: the first answer whose key is a
    substring of the joined command line, else success with no output."""

    def __init__(self, answers=None):
        self.answers = answers or {}
        self.calls = []

    def __call__(self, cmd, **kwargs):
        line = " ".join(cmd)
        self.calls.append(line)
        for key, answer in self.answers.items():
            if key in line:
                if isinstance(answer, Exception):
                    raise answer
                return answer
        return Done(0, b"" if not kwargs.get("text", True) else "")

    def ran(self, text):
        return any(text in c for c in self.calls)


POLICIES = broker.read_lists(str(ETC))


def device(answers=None, installed=(PKG,), patterns=("*.debug",)):
    d = broker.Device("TAB123", list(patterns), Runner(answers))
    d.installed.update(installed)
    return d


def run(d, argv, level="unattended", apk=None):
    return broker.handle(d, POLICIES[level], argv, apk)


# The lists -------------------------------------------------------------------


def test_levels_add_to_each_other():
    assert POLICIES["hardened"] == {
        "devices",
        "install",
        "start",
        "logcat",
        "screencap",
        "ui",
    }
    assert POLICIES["supervised"] == POLICIES["hardened"] | {"input", "stop"}
    assert POLICIES["unattended"] == POLICIES["supervised"] | {"uninstall", "clear"}


@pytest.mark.parametrize(
    ("name", "doc", "message"),
    [
        ("allowlist.json", {"commands": ["shell"]}, "no such command shell"),
        ("allowlist.json", {"commands": "devices"}, "a list of command names"),
        ("allowlist.json", {"commands": [], "add": []}, "only comment and commands"),
        ("allowlist.supervised.json", {"commands": ["input"]}, "only comment and add"),
        ("allowlist.supervised.json", [], "only comment and add"),
    ],
)
def test_a_list_shaped_otherwise_stops_the_broker(tmp_path, name, doc, message):
    (tmp_path / "allowlist.json").write_text(json.dumps({"commands": ["devices"]}))
    (tmp_path / name).write_text(json.dumps(doc))
    with pytest.raises(ValueError, match=message):
        broker.read_lists(str(tmp_path))


def test_levels_without_a_file_add_nothing(tmp_path):
    (tmp_path / "allowlist.json").write_text(json.dumps({"commands": ["devices"]}))
    lists = broker.read_lists(str(tmp_path))
    assert lists["unattended"] == {"devices"}


def test_the_hardened_list_is_required(tmp_path):
    with pytest.raises(FileNotFoundError):
        broker.read_lists(str(tmp_path))


def test_patterns_are_comma_separated():
    assert broker.patterns(" *.debug, com.example.* ,,") == ["*.debug", "com.example.*"]
    assert broker.patterns(None) == []


# Refusals that hold at every level -------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["shell", "id"],
        ["push", "a", "b"],
        ["forward", "tcp:1", "tcp:2"],
        ["reboot"],
        ["root"],
        ["tcpip", "5555"],
    ],
)
def test_anything_but_its_own_commands_is_refused(argv):
    d = device()
    result = run(d, argv)
    assert result["rc"] == 126
    assert d.run.calls == []


def test_a_command_beyond_the_level_is_refused():
    d = device()
    result = run(d, ["input", PKG, "tap", "1", "2"], level="hardened")
    assert result["rc"] == 126
    assert "not allowed at this session level" in result["err"]


def test_a_package_it_did_not_install_is_out_of_reach():
    d = device(installed=())
    result = run(d, ["start", "com.owner.bank"])
    assert result["rc"] == 126
    assert "not installed by this broker" in result["err"]
    assert d.run.calls == []


@pytest.mark.parametrize(
    "argv", [["start"], ["logcat", "not a package"], ["stop", "-rf"]]
)
def test_a_package_comes_first(argv):
    assert run(device(), argv)["rc"] == 126


@pytest.mark.parametrize(
    "command", ["start", "stop", "uninstall", "clear", "screencap", "ui"]
)
def test_package_commands_take_nothing_else(command):
    d = device({"dumpsys": Done(0, RESUMED)})
    assert run(d, [command, PKG, "extra"])["rc"] == 126


# devices and install ---------------------------------------------------------


def test_devices_names_the_one_device():
    d = device({"get-state": Done(0, "device\n")})
    assert run(d, ["devices"]) == {"rc": 0, "out": "TAB123\tdevice\n", "err": ""}
    assert d.run.calls == ["adb -s TAB123 get-state"]


def test_devices_says_when_it_is_not_connected():
    d = device({"get-state": Done(1, "", "error: device 'TAB123' not found\n")})
    assert run(d, ["devices"]) == {
        "rc": 1,
        "out": "",
        "err": "error: device 'TAB123' not found\n",
    }


def test_install_wants_the_apk_and_nothing_else():
    assert run(device(), ["install"])["rc"] == 126
    assert run(device(), ["install", "/sdcard/x.apk"], apk="x.apk")["rc"] == 126


def test_install_records_a_package_that_matches():
    d = device(
        {
            "aapt dump": Done(0, "package: name='dev.new.debug' versionCode='1'\n"),
            "pm path": Done(1, ""),
        },
        installed=(),
    )
    result = run(d, ["install"], apk="u.apk")
    assert result["rc"] == 0
    assert d.run.ran("adb -s TAB123 install -r u.apk")
    assert "dev.new.debug" in d.installed


def test_install_refuses_a_package_no_pattern_matches():
    d = device({"aapt dump": Done(0, "package: name='com.owner.bank'\n")}, installed=())
    result = run(d, ["install"], apk="u.apk")
    assert result["rc"] == 126
    assert "matches none of the packages" in result["err"]
    assert not d.run.ran(" install ")


def test_install_refuses_to_replace_the_owners_package():
    d = device(
        {
            "aapt dump": Done(0, f"package: name='{PKG}'\n"),
            "pm path": Done(0, "package:/data/app/base.apk\n"),
        },
        installed=(),
    )
    result = run(d, ["install"], apk="u.apk")
    assert result["rc"] == 126
    assert "device owner's" in result["err"]


def test_install_replaces_its_own_package():
    d = device(
        {
            "aapt dump": Done(0, f"package: name='{PKG}'\n"),
            "pm path": Done(0, "package:/data/app/base.apk\n"),
        }
    )
    assert run(d, ["install"], apk="u.apk")["rc"] == 0


def test_install_refuses_what_aapt_cannot_read():
    d = device({"aapt dump": Done(1, "", "not a zip")}, installed=())
    assert run(d, ["install"], apk="u.apk")["rc"] == 126


def test_a_failed_install_records_nothing():
    d = device(
        {
            "aapt dump": Done(0, "package: name='dev.new.debug'\n"),
            "pm path": Done(1, ""),
            "install -r": Done(1, "", "INSTALL_FAILED\n"),
        },
        installed=(),
    )
    assert run(d, ["install"], apk="u.apk")["rc"] == 1
    assert "dev.new.debug" not in d.installed


# The package commands --------------------------------------------------------


def test_start_launches_the_package():
    d = device()
    assert run(d, ["start", PKG])["rc"] == 0
    assert d.run.ran(f"shell monkey -p {PKG} -c android.intent.category.LAUNCHER 1")


def test_stop_clear_and_uninstall():
    d = device()
    run(d, ["stop", PKG])
    run(d, ["clear", PKG])
    assert d.run.ran(f"shell am force-stop {PKG}")
    assert d.run.ran(f"shell pm clear {PKG}")
    run(d, ["uninstall", PKG])
    assert d.run.ran(f"adb -s TAB123 uninstall {PKG}")
    assert PKG not in d.installed


def test_a_failed_uninstall_keeps_the_package_in_reach():
    d = device({"uninstall": Done(1, "", "Failure\n")})
    run(d, ["uninstall", PKG])
    assert PKG in d.installed


def test_logcat_reads_the_packages_uid():
    d = device(
        {
            "list packages -U": Done(
                0, f"package:{PKG}.other uid:1\npackage:{PKG} uid:10234\n"
            ),
            "logcat": Done(0, "line\n"),
        }
    )
    assert run(d, ["logcat", PKG, "50"]) == {"rc": 0, "out": "line\n", "err": ""}
    assert d.run.ran("logcat -d -t 50 --uid=10234")


def test_logcat_lines_are_capped_and_default():
    d = device({"list packages -U": Done(0, f"package:{PKG} uid:10234\n")})
    run(d, ["logcat", PKG, "9999"])
    run(d, ["logcat", PKG])
    assert d.run.ran(f"-t {broker.MAX_LINES} ")
    assert d.run.ran("-t 200 ")


@pytest.mark.parametrize("rest", [["x"], ["1", "2"]])
def test_logcat_takes_a_number_only(rest):
    assert run(device(), ["logcat", PKG, *rest])["rc"] == 126


def test_logcat_without_a_uid():
    d = device({"list packages -U": Done(0, "")})
    assert run(d, ["logcat", PKG])["rc"] == 1


# The screen: only while the package is in front -------------------------------


@pytest.mark.parametrize(
    "argv", [["screencap", PKG], ["ui", PKG], ["input", PKG, "tap", "1", "2"]]
)
def test_the_screen_is_off_limits_while_another_app_is_in_front(argv):
    other = "  topResumedActivity=ActivityRecord{9 u0 com.owner.mail/.Inbox t3}\n"
    d = device({"dumpsys": Done(0, other)})
    result = run(d, argv)
    assert result["rc"] == 126
    assert "not in front" in result["err"]


def test_nothing_resumed_counts_as_not_in_front():
    d = device({"dumpsys": Done(0, "no activities\n")})
    assert run(d, ["ui", PKG])["rc"] == 126


def test_screencap_returns_the_png_as_data():
    d = device({"dumpsys": Done(0, RESUMED), "screencap": Done(0, b"\x89PNG", b"")})
    result = run(d, ["screencap", PKG])
    assert result["rc"] == 0
    assert base64.b64decode(result["data"]) == b"\x89PNG"


def test_a_failed_screencap_has_no_data():
    d = device({"dumpsys": Done(0, RESUMED), "screencap": Done(1, b"", b"failed")})
    result = run(d, ["screencap", PKG])
    assert result == {"rc": 1, "out": "", "err": "failed"}


DUMP = (
    "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation=\"0\">"
    f'<node package="com.android.systemui" text="Mail from Bob" bounds="[0,0][10,10]"/>'
    f'<node package="{PKG}" text="Settings" resource-id="x:id/s" clickable="true" checked="false" bounds="[1,2][3,4]">'
    f'<node package="{PKG}" text="" class="android.widget.Switch" bounds="[5,6][7,8]"/></node>'
    "</hierarchy>UI hierchary dumped to: /dev/tty"
)


def test_ui_lists_only_the_packages_own_views():
    d = device({"dumpsys": Done(0, RESUMED), "uiautomator": Done(0, DUMP)})
    result = run(d, ["ui", PKG])
    lines = [json.loads(line) for line in result["out"].splitlines()]
    assert lines == [
        {
            "text": "Settings",
            "resource-id": "x:id/s",
            "bounds": "[1,2][3,4]",
            "clickable": "true",
        },
        {"class": "android.widget.Switch", "bounds": "[5,6][7,8]"},
    ]
    assert "Mail from Bob" not in result["out"]


def test_ui_with_no_dump():
    d = device(
        {
            "dumpsys": Done(0, RESUMED),
            "uiautomator": Done(0, "ERROR: could not get idle state"),
        }
    )
    result = run(d, ["ui", PKG])
    assert result["rc"] == 1


def test_a_tree_without_the_packages_views_is_empty():
    assert broker.view_tree("<?xml version='1.0' ?><hierarchy></hierarchy>", PKG) == ""
    assert (
        broker.view_tree("<?xml version='1.0' ?><hierarchy><node></hierarchy>", PKG)
        is None
    )


@pytest.mark.parametrize(
    ("rest", "sent"),
    [
        (["tap", "10", "20"], "input tap 10 20"),
        (["swipe", "1", "2", "3", "4"], "input swipe 1 2 3 4"),
        (["swipe", "1", "2", "3", "4", "300"], "input swipe 1 2 3 4 300"),
        (["keyevent", "KEYCODE_BACK"], "input keyevent KEYCODE_BACK"),
        (["keyevent", "4"], "input keyevent 4"),
        (["text", "172.16.40.1"], "input text 172.16.40.1"),
        (["text", "a b%c"], "input text a%sb%%c"),
        (["text", "it's"], "input text 'it'\"'\"'s'"),
    ],
)
def test_input_takes_fixed_forms(rest, sent):
    d = device({"dumpsys": Done(0, RESUMED)})
    assert run(d, ["input", PKG, *rest])["rc"] == 0
    assert d.run.ran(f"adb -s TAB123 shell {sent}")


@pytest.mark.parametrize(
    "rest",
    [
        [],
        ["tap", "1"],
        ["tap", "1", "x"],
        ["swipe", "1", "2"],
        ["keyevent", "rm -rf"],
        ["text", "é"],
        ["text", "a" * 201],
        ["roll"],
    ],
)
def test_input_refuses_anything_else(rest):
    d = device({"dumpsys": Done(0, RESUMED)})
    assert run(d, ["input", PKG, *rest])["rc"] == 126


# Requests over the socket ----------------------------------------------------


def request(argv, payload=b"", length=None):
    head = (
        json.dumps(
            {"argv": argv, "length": len(payload) if length is None else length}
        ).encode()
        + b"\n"
    )
    return head + payload


def serve(raw, d=None, level="unattended"):
    a, b = socket.socketpair()
    a.sendall(raw)
    a.shutdown(socket.SHUT_WR)
    broker.serve(b, level, d or device(), POLICIES)
    return json.loads(a.makefile("rb").read())


def test_serve_answers_a_request(capsys):
    d = device({"get-state": Done(0, "device\n")})
    assert serve(request(["devices"]), d)["rc"] == 0
    assert 'RUN unattended ["devices"]' in capsys.readouterr().out


def test_serve_logs_a_refusal(capsys):
    assert serve(request(["shell"]))["rc"] == 126
    assert 'REFUSE unattended ["shell"]' in capsys.readouterr().out


def test_serve_writes_the_apk_and_removes_it(tmp_path, monkeypatch):
    monkeypatch.setattr(broker.tempfile, "tempdir", str(tmp_path))
    seen = {}

    def aapt(cmd, **kwargs):
        if cmd[0] == "aapt":
            with open(cmd[-1], "rb") as f:
                seen["bytes"] = f.read()
            return Done(0, "package: name='dev.new.debug'\n")
        return Done(1 if "pm path" in " ".join(cmd) else 0, "")

    d = broker.Device("TAB123", ["*.debug"], aapt)
    assert serve(request(["install"], b"APK" * 1000), d)["rc"] == 0
    assert seen["bytes"] == b"APK" * 1000
    assert os.listdir(tmp_path) == []


def test_serve_times_out():
    d = device({"get-state": subprocess.TimeoutExpired("adb", 300)})
    assert serve(request(["devices"]), d)["rc"] == 124


@pytest.mark.parametrize(
    "raw",
    [b"not json\n", b'{"length": 0}\n', b'{"argv": ["devices"], "length": "x"}\n'],
)
def test_serve_refuses_a_malformed_request(raw):
    assert serve(raw)["rc"] == 2


def test_serve_refuses_an_apk_too_large():
    assert serve(request(["install"], length=broker.MAX_APK + 1))["rc"] == 126


def test_serve_says_when_the_apk_ends_early(tmp_path, monkeypatch):
    monkeypatch.setattr(broker.tempfile, "tempdir", str(tmp_path))
    assert serve(request(["install"], b"short", length=100))["rc"] == 2
    assert os.listdir(tmp_path) == []


def test_listen_makes_a_socket_per_level_folder(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(broker, "SOCK_DIR", str(tmp_path))
    (tmp_path / "supervised").mkdir()
    (tmp_path / "supervised" / "adb.sock").write_text("stale")
    s = broker.listen("supervised", POLICIES)
    try:
        assert os.path.exists(tmp_path / "supervised" / "adb.sock")
        assert "supervised listening" in capsys.readouterr().out
    finally:
        s.close()
    assert broker.listen("hardened", POLICIES) is None


@pytest.mark.parametrize(
    ("env", "message"),
    [
        (
            {"ADB_BROKER_SERIAL": "", "ADB_BROKER_PACKAGES": "*.debug"},
            "ADB_BROKER_SERIAL",
        ),
        (
            {"ADB_BROKER_SERIAL": "TAB123", "ADB_BROKER_PACKAGES": ""},
            "ADB_BROKER_PACKAGES",
        ),
        (
            {"ADB_BROKER_SERIAL": "TAB123", "ADB_BROKER_PACKAGES": "*.debug"},
            "no level folder",
        ),
    ],
)
def test_main_needs_a_serial_patterns_and_a_folder(
    tmp_path, monkeypatch, capsys, env, message
):
    monkeypatch.setattr(broker, "SOCK_DIR", str(tmp_path))
    monkeypatch.setattr(broker, "ETC", str(ETC))
    monkeypatch.setattr(broker, "read_lists", lambda: POLICIES)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(SystemExit):
        broker.main()
    assert message in capsys.readouterr().err


def test_main_serves_on_each_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(broker, "SOCK_DIR", str(tmp_path))
    monkeypatch.setattr(broker, "read_lists", lambda: POLICIES)
    monkeypatch.setenv("ADB_BROKER_SERIAL", "TAB123")
    monkeypatch.setenv("ADB_BROKER_PACKAGES", "*.debug")
    (tmp_path / "hardened").mkdir()
    served = threading.Event()

    def fake_serve(conn, level, dev, policies):
        conn.close()
        served.set()

    monkeypatch.setattr(broker, "serve", fake_serve)
    t = threading.Thread(target=broker.main, daemon=True)
    t.start()
    path = tmp_path / "hardened" / "adb.sock"
    for _ in range(200):
        if path.exists():
            break
        threading.Event().wait(0.01)
    c = socket.socket(socket.AF_UNIX)
    c.connect(str(path))
    c.close()
    assert served.wait(5)


def test_the_device_quotes_shell_arguments():
    d = device()
    d.shell("input", "text", "a;b")
    assert d.run.calls[-1] == "adb -s TAB123 shell input text 'a;b'"


def test_present_and_uid():
    d = device(
        {
            "pm path": Done(0, "package:/x\n"),
            "list packages -U": Done(1, f"package:{PKG} uid:1\n"),
        }
    )
    assert d.present(PKG)
    assert d.uid(PKG) is None


# The client ------------------------------------------------------------------


class Broker:
    """A broker on a socket in tmp_path that records the request and sends
    `answer`."""

    def __init__(self, path, answer):
        self.path, self.answer, self.seen = str(path), answer, None
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(self.path)
        self.server.listen()
        self.thread = threading.Thread(target=self.one, daemon=True)
        self.thread.start()

    def one(self):
        conn, _ = self.server.accept()
        with conn:
            f = conn.makefile("rb")
            head = json.loads(f.readline())
            self.seen = (head, f.read(head["length"]) if head["length"] else b"")
            conn.sendall(json.dumps(self.answer).encode())
        self.server.close()


@pytest.fixture
def sock(tmp_path, monkeypatch):
    path = tmp_path / "adb.sock"
    monkeypatch.setenv("ADB_BROKER_SOCK", str(path))
    return path


def test_client_relays_a_command(sock, capsys):
    b = Broker(sock, {"rc": 0, "out": "TAB123\tdevice\n", "err": ""})
    assert client.main(["devices"]) == 0
    b.thread.join(5)
    assert b.seen == ({"argv": ["devices"], "length": 0}, b"")
    assert capsys.readouterr().out == "TAB123\tdevice\n"


def test_client_sends_the_apk_after_the_request(sock, tmp_path):
    apk = tmp_path / "app.apk"
    apk.write_bytes(b"PK\x03\x04data")
    b = Broker(sock, {"rc": 0, "out": "Success\n", "err": ""})
    assert client.main(["install", str(apk)]) == 0
    b.thread.join(5)
    assert b.seen == ({"argv": ["install"], "length": 8}, b"PK\x03\x04data")


def test_client_writes_a_screenshot(sock, tmp_path):
    out = tmp_path / "shot.png"
    b = Broker(
        sock,
        {"rc": 0, "out": "", "err": "", "data": base64.b64encode(b"\x89PNG").decode()},
    )
    assert client.main(["screencap", PKG, str(out)]) == 0
    b.thread.join(5)
    assert b.seen[0]["argv"] == ["screencap", PKG]
    assert out.read_bytes() == b"\x89PNG"


def test_client_says_when_it_cannot_write_the_screenshot(sock, tmp_path, capsys):
    Broker(sock, {"rc": 0, "out": "", "err": "", "data": "AA=="})
    assert client.main(["screencap", PKG, str(tmp_path / "missing" / "shot.png")]) == 1
    assert "cannot write" in capsys.readouterr().err


def test_client_passes_a_refusal_on(sock, capsys):
    Broker(sock, {"rc": 126, "out": "", "err": "adb-broker: refused: no\n"})
    assert client.main(["shell", "id"]) == 126
    assert "refused" in capsys.readouterr().err


def test_client_usage(capsys):
    assert client.main([]) == 2
    assert client.main(["--help"]) == 0
    assert "adb install APK" in capsys.readouterr().out


@pytest.mark.parametrize(
    "argv", [["install"], ["install", "a", "b"], ["screencap", PKG]]
)
def test_client_usage_errors(argv, capsys):
    assert client.main(argv) == 2


def test_client_cannot_read_the_apk(tmp_path, capsys):
    assert client.main(["install", str(tmp_path / "none.apk")]) == 1
    assert "cannot read" in capsys.readouterr().err


def test_client_without_a_broker(sock, capsys):
    assert client.main(["devices"]) == 127
    assert "not reachable" in capsys.readouterr().err


def test_client_inside_the_sandbox(monkeypatch, capsys):
    def denied(*args):
        raise OSError(1, "Operation not permitted")

    monkeypatch.setattr(client.socket, "socket", denied)
    assert client.main(["devices"]) == 127
    assert "command sandbox" in capsys.readouterr().err


def test_client_other_socket_errors(monkeypatch, capsys):
    def failed(*args):
        raise OSError(24, "Too many open files")

    monkeypatch.setattr(client.socket, "socket", failed)
    assert client.main(["devices"]) == 127
    assert "cannot open a unix socket" in capsys.readouterr().err


class FakeSocket:
    def __init__(self, error):
        self.error = error

    def settimeout(self, t):
        pass

    def connect(self, path):
        pass

    def sendall(self, data):
        raise self.error


@pytest.mark.parametrize(
    ("error", "rc", "text"),
    [
        (TimeoutError(), 124, "no reply"),
        (OSError(32, "Broken pipe"), 127, "connection to the adb broker failed"),
    ],
)
def test_client_transport_errors(monkeypatch, capsys, error, rc, text):
    monkeypatch.setattr(client.socket, "socket", lambda *a: FakeSocket(error))
    assert client.main(["devices"]) == rc
    assert text in capsys.readouterr().err


def test_client_empty_reply(sock, capsys, monkeypatch):
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(sock))
    server.listen()

    def accept_and_close():
        conn, _ = server.accept()
        conn.makefile("rb").readline()
        conn.close()

    t = threading.Thread(target=accept_and_close, daemon=True)
    t.start()
    assert client.main(["devices"]) == 1
    assert "empty reply" in capsys.readouterr().err
    server.close()
