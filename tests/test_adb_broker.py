"""Tests for images/adb-broker/broker.py.

No device and no adb: the broker's Device is given a stand-in for
subprocess.run that answers by the adb arguments, and records them, so each
case shows what would have run on the device and what was refused before
anything did.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import threading

import pytest
from conftest import REPO_ROOT, load

ETC = REPO_ROOT / "images/adb-broker"
broker = load("images/adb-broker/broker.py", "adb_broker")

PKG = "dev.example.app.debug"
STAMP = "2026-12-08 10:00:00"
POLICIES = broker.read_lists(str(ETC))


class Done:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


class Runner:
    """subprocess.run for the broker. A device holding `packages` (name:
    last update time): `dumpsys package NAME` describes one that is there,
    and an install puts the package aapt last named there. `answers` go
    first: the first whose key is a substring of the command line."""

    def __init__(self, answers=None, packages=None):
        self.answers = answers or {}
        self.packages = {PKG: STAMP} if packages is None else dict(packages)
        self.calls = []
        self.installing = None

    def __call__(self, cmd, **kwargs):
        line = " ".join(cmd)
        self.calls.append(line)
        text = kwargs.get("text") or "encoding" in kwargs
        for key, answer in self.answers.items():
            if key in line:
                if isinstance(answer, Exception):
                    raise answer
                m = (
                    re.search(r"name='([^']+)'", answer.stdout)
                    if key == "aapt dump"
                    else None
                )
                self.installing = m.group(1) if m else self.installing
                return answer
        checked = re.search(r'\[ "\$s" = (.+?) \] \|\| \{ echo ', line)
        if checked:
            # as_installed's check, which the device shell runs: the
            # package's update time against the one the broker recorded.
            name = line.rsplit(" ", 1)[-1]
            if self.packages.get(name) != shlex.split(checked.group(1))[0]:
                return Done(4, f"{broker.CHANGED}\n")
            if " uninstall " in line:
                del self.packages[name]
            return Done(0, "Success\n")
        if "dumpsys package" in line:
            name = line.rsplit(" ", 1)[-1]
            if name in self.packages:
                return Done(
                    0,
                    f"Packages:\n  Package [{name}]\n    lastUpdateTime={self.packages[name]}\n",
                )
            return Done(0, "Activity Resolver Table:\n")
        if "--no-streaming" in line and self.installing:
            self.packages[self.installing] = STAMP
        return Done(0, "" if text else b"", "" if text else b"")

    def ran(self, text):
        return any(text in c for c in self.calls)


@pytest.fixture
def state(tmp_path):
    return str(tmp_path / "installed.json")


@pytest.fixture
def make(state):
    """A device the broker installed PKG on, at STAMP."""

    def make(answers=None, installed=(PKG,), patterns=("*.debug",), packages=None):
        d = broker.Device("TAB123", list(patterns), Runner(answers, packages), state)
        d.installed.update({p: STAMP for p in installed})
        return d

    return make


def saved(state):
    with open(state) as f:
        return json.load(f)


def run(d, argv, level="unattended", apk=None):
    return broker.handle(d, POLICIES[level], argv, apk)


OFFLINE = Done(1, "", "error: device offline\n")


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
    assert POLICIES["supervised"] == POLICIES["hardened"] | {
        "input",
        "stop",
        "uninstall",
        "clear",
    }
    assert POLICIES["unattended"] == POLICIES["supervised"]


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
    assert broker.read_lists(str(tmp_path))["unattended"] == {"devices"}


def test_the_hardened_list_is_required(tmp_path):
    with pytest.raises(FileNotFoundError):
        broker.read_lists(str(tmp_path))


def test_patterns_are_comma_separated():
    assert broker.patterns(" *.debug, com.example.* ,,") == ["*.debug", "com.example.*"]
    assert broker.patterns(None) == []


# What the broker remembers ---------------------------------------------------


def test_each_device_has_a_state_file_of_its_own(tmp_path, monkeypatch):
    monkeypatch.setattr(broker, "STATE_DIR", str(tmp_path))
    d = broker.Device("TAB123", ["*.debug"], Runner())
    d.installed[PKG] = STAMP
    d.save()
    assert os.listdir(tmp_path) == ["installed-TAB123.json"]
    assert broker.Device("OTHER9", ["*.debug"], Runner()).installed == {}
    assert broker.Device("TAB123", ["*.debug"], Runner()).installed == {PKG: STAMP}


def test_installs_are_kept_across_a_restart(state):
    with open(state, "w") as f:
        json.dump({PKG: STAMP, "not a package": STAMP, "dev.other.debug": 7}, f)
    assert broker.Device("TAB123", ["*.debug"], Runner(), state).installed == {
        PKG: STAMP
    }


@pytest.mark.parametrize("text", ["not json", "[1, 2]"])
def test_a_state_file_it_cannot_read_is_no_install(state, text):
    with open(state, "w") as f:
        f.write(text)
    assert broker.Device("TAB123", ["*.debug"], Runner(), state).installed == {}


def test_a_package_changed_since_its_install_is_dropped(make, state):
    d = make(packages={PKG: "2026-12-09 08:00:00"})
    result = run(d, ["start", PKG])
    assert result["rc"] == 126
    assert "device owner's now" in result["err"]
    assert d.installed == {}
    assert saved(state) == {}
    assert not d.run.ran("monkey")


def test_a_package_gone_from_the_device_is_dropped(make):
    d = make(packages={})
    result = run(d, ["logcat", PKG])
    assert result["rc"] == 126
    assert "no longer on the device; install puts it back" in result["err"]
    assert d.installed == {}


def test_a_device_that_does_not_answer_forgets_nothing(make):
    d = make({"dumpsys package": OFFLINE})
    result = run(d, ["start", PKG])
    assert result == {
        "rc": 1,
        "out": "",
        "err": "adb-broker: the device did not answer (error: device offline)\n",
    }
    assert d.installed == {PKG: STAMP}
    assert not d.run.ran("monkey")


def test_an_empty_answer_is_no_answer(make):
    assert run(make({"dumpsys package": Done(0, "")}), ["start", PKG])["rc"] == 1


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
def test_anything_but_its_own_commands_is_refused(make, argv):
    d = make()
    assert run(d, argv)["rc"] == 126
    assert d.run.calls == []


def test_a_command_beyond_the_level_is_refused(make):
    result = run(make(), ["input", PKG, "tap", "1", "2"], level="hardened")
    assert result["rc"] == 126
    assert "not allowed at this session level" in result["err"]


def test_a_package_it_did_not_install_is_out_of_reach(make):
    d = make(installed=())
    result = run(d, ["start", "com.owner.bank"])
    assert result["rc"] == 126
    assert "not installed by this broker" in result["err"]
    assert d.run.calls == []


@pytest.mark.parametrize(
    "argv", [["start"], ["logcat", "not a package"], ["stop", "-rf"]]
)
def test_a_package_comes_first(make, argv):
    assert run(make(), argv)["rc"] == 126


@pytest.mark.parametrize(
    "command", ["start", "stop", "uninstall", "clear", "screencap", "ui"]
)
def test_package_commands_take_nothing_else(make, command):
    assert run(make(), [command, PKG, "extra"])["rc"] == 126


@pytest.mark.parametrize(
    ("argv", "apk"),
    [
        (["install"], None),
        (["install", "/sdcard/x.apk"], "x.apk"),
        (["start", PKG], "x.apk"),
    ],
)
def test_only_an_install_takes_an_apk_and_needs_one(make, argv, apk):
    assert run(make(), argv, apk=apk)["rc"] == 126


# devices and install ---------------------------------------------------------


def test_devices_names_the_one_device(make):
    d = make({"get-state": Done(0, "device\n")})
    assert run(d, ["devices"]) == {"rc": 0, "out": "TAB123\tdevice\n", "err": ""}
    assert d.run.calls == ["adb -s TAB123 get-state"]


def test_devices_says_when_it_is_not_connected(make):
    d = make({"get-state": Done(1, "", "error: device 'TAB123' not found\n")})
    assert run(d, ["devices"]) == {
        "rc": 1,
        "out": "",
        "err": "error: device 'TAB123' not found\n",
    }


def test_install_records_a_package_that_matches(make, state):
    d = make(
        {"aapt dump": Done(0, "package: name='dev.new.debug' versionCode='1'\n")},
        installed=(),
    )
    assert run(d, ["install"], apk="u.apk")["rc"] == 0
    assert d.run.ran("adb -s TAB123 install -R --no-streaming --user 0 u.apk")
    assert d.installed == {"dev.new.debug": STAMP}
    assert saved(state) == {"dev.new.debug": STAMP}


def test_install_refuses_a_package_no_pattern_matches(make):
    d = make({"aapt dump": Done(0, "package: name='com.owner.bank'\n")}, installed=())
    result = run(d, ["install"], apk="u.apk")
    assert result["rc"] == 126
    assert "matches none of the packages" in result["err"]
    assert not d.run.ran(" install ")


def test_install_refuses_to_replace_the_owners_package_in_any_user(make):
    d = make({"aapt dump": Done(0, f"package: name='{PKG}'\n")}, installed=())
    result = run(d, ["install"], apk="u.apk")
    assert result["rc"] == 126
    assert "device owner's" in result["err"]
    assert d.run.ran(f"shell dumpsys package {PKG}")


def test_install_on_a_device_that_does_not_answer(make):
    d = make(
        {
            "aapt dump": Done(0, "package: name='dev.new.debug'\n"),
            "dumpsys package": OFFLINE,
        },
        installed=(),
    )
    assert run(d, ["install"], apk="u.apk")["rc"] == 1
    assert not d.run.ran("--no-streaming")


def test_install_replaces_its_own_package(make):
    d = make({"aapt dump": Done(0, f"package: name='{PKG}'\n")})
    assert run(d, ["install"], apk="u.apk")["rc"] == 0
    assert d.run.ran(" install -r --no-streaming ")


def test_install_will_not_replace_its_own_package_changed_since(make):
    d = make(
        {"aapt dump": Done(0, f"package: name='{PKG}'\n")},
        packages={PKG: "2026-12-09 08:00:00"},
    )
    assert run(d, ["install"], apk="u.apk")["rc"] == 126
    assert not d.run.ran("--no-streaming")


def test_install_again_after_the_package_was_removed(make, state):
    d = make({"aapt dump": Done(0, f"package: name='{PKG}'\n")}, packages={})
    assert run(d, ["install"], apk="u.apk")["rc"] == 0
    assert d.run.ran(" install -R --no-streaming ")
    assert saved(state) == {PKG: STAMP}


def test_an_install_that_times_out_is_an_unknown_outcome(make):
    # The device may have committed it before adb gave up: not recorded,
    # and the reply says how the owner gets it back in reach.
    d = make(
        {
            "aapt dump": Done(0, "package: name='dev.new.debug'\n"),
            "--no-streaming": subprocess.TimeoutExpired("adb", 300),
        },
        installed=(),
    )
    result = run(d, ["install"], apk="u.apk")
    assert result["rc"] == 124
    assert "may have finished on the device" in result["err"]
    assert "remove it from the device" in result["err"]
    assert d.installed == {}


@pytest.mark.parametrize("before", [None, STAMP, "pending"])
def test_an_install_committed_before_its_timeout_is_the_owners_until_removed(
    make, state, before
):
    # A first install, an update of the broker's own, and an update of a
    # pending one: the device takes the APK, adb gives up anyway.
    d = make(
        {"aapt dump": Done(0, f"package: name='{PKG}'\n")},
        installed=(),
        packages={} if before is None else {PKG: STAMP},
    )
    if before is not None:
        d.installed[PKG] = before
    real = d.run

    def commits_then_times_out(cmd, **kwargs):
        if "--no-streaming" in " ".join(cmd) and not real.ran("--no-streaming"):
            real(cmd, **kwargs)
            raise subprocess.TimeoutExpired("adb", 300)
        return real(cmd, **kwargs)

    d.run = commits_then_times_out
    assert run(d, ["install"], apk="u.apk")["rc"] == 124
    assert d.installed == {}
    if before is not None:
        assert saved(state) == {}
    # Not replaced again, not in reach of any other command.
    retry = run(d, ["install"], apk="u.apk")
    assert retry["rc"] == 126
    assert "device owner's" in retry["err"]
    assert run(d, ["start", PKG])["rc"] == 126
    # The owner removes it; the next install is a first one again.
    del real.packages[PKG]
    assert run(d, ["install"], apk="u.apk")["rc"] == 0
    assert d.installed == {PKG: STAMP}


def test_a_time_read_that_times_out_after_the_install_is_pending(make, state):
    d = make({"aapt dump": Done(0, "package: name='dev.new.debug'\n")}, installed=())
    real = d.run

    def slow_after_install(cmd, **kwargs):
        if "dumpsys package" in " ".join(cmd) and real.ran("--no-streaming"):
            raise subprocess.TimeoutExpired("adb", 60)
        return real(cmd, **kwargs)

    d.run = slow_after_install
    assert run(d, ["install"], apk="u.apk")["rc"] == 0
    assert saved(state) == {"dev.new.debug": broker.PENDING}


def full():
    raise OSError(28, "No space left on device")


def test_a_first_install_it_cannot_record_is_not_kept(make, monkeypatch):
    d = make({"aapt dump": Done(0, "package: name='dev.new.debug'\n")}, installed=())
    monkeypatch.setattr(d, "save", full)
    result = run(d, ["install"], apk="u.apk")
    assert result["rc"] == 1
    assert "is installed, but the broker could not record it" in result["err"]
    assert "remove it from the device" in result["err"]
    assert d.installed == {}


def failing_on(d, *calls):
    """d.save, failing on the given calls (1 is the first)."""
    real, count = d.save, {"n": 0}

    def save():
        count["n"] += 1
        if count["n"] in calls:
            raise OSError(28, "No space left on device")
        real()

    return save


def updating(make, state, stamp=STAMP):
    """A device holding the broker's own PKG (recorded as `stamp`, on
    disk too), being given an update."""
    d = make({"aapt dump": Done(0, f"package: name='{PKG}'\n")}, installed=())
    d.installed[PKG] = stamp
    d.save()
    return d


def test_an_update_whose_record_cannot_be_dropped_first_is_not_started(
    make, state, monkeypatch
):
    d = updating(make, state)
    monkeypatch.setattr(d, "save", failing_on(d, 1))
    result = run(d, ["install"], apk="u.apk")
    assert result["rc"] == 1
    assert "was not updated" in result["err"]
    assert not d.run.ran("--no-streaming")
    assert d.installed == {PKG: STAMP}


def test_an_update_it_cannot_record_after_is_not_kept(make, state, monkeypatch):
    d = updating(make, state)
    monkeypatch.setattr(d, "save", failing_on(d, 2))
    result = run(d, ["install"], apk="u.apk")
    assert result["rc"] == 1
    assert "remove it from the device" in result["err"]
    assert d.installed == {}
    assert saved(state) == {}


def test_a_failed_update_gets_its_record_back(make, state):
    d = updating(make, state)
    d.run.answers["--no-streaming"] = Done(
        1,
        "",
        "adb: failed to install u.apk: Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]\n",
    )
    assert run(d, ["install"], apk="u.apk")["rc"] == 1
    assert saved(state) == {PKG: STAMP}


def test_a_failed_update_whose_record_cannot_come_back_stays_dropped(
    make, state, monkeypatch
):
    d = updating(make, state)
    d.run.answers["--no-streaming"] = Done(
        1, "", "adb: failed to install u.apk: Failure [INSTALL_FAILED_INVALID_APK]\n"
    )
    monkeypatch.setattr(d, "save", failing_on(d, 2))
    assert run(d, ["install"], apk="u.apk")["rc"] == 1
    assert d.installed == {}


def test_a_pending_update_that_commits_times_out_and_cannot_save_is_refused_after_a_restart(
    make, state, monkeypatch
):
    # The record is dropped on disk before the update, so the save failing
    # afterwards cannot leave one that a restarted broker would act on.
    d = updating(make, state, broker.PENDING)
    real = d.run

    def commits_then_times_out(cmd, **kwargs):
        if "--no-streaming" in " ".join(cmd):
            real(cmd, **kwargs)
            raise subprocess.TimeoutExpired("adb", 300)
        return real(cmd, **kwargs)

    d.run = commits_then_times_out
    monkeypatch.setattr(d, "save", failing_on(d, 2, 3, 4))
    assert run(d, ["install"], apk="u.apk")["rc"] == 124
    restarted = broker.Device("TAB123", ["*.debug"], real, state)
    assert restarted.installed == {}
    retry = run(restarted, ["install"], apk="u.apk")
    assert retry["rc"] == 126
    assert "device owner's" in retry["err"]


@pytest.mark.parametrize(
    "ending",
    [Done(-15, "", ""), Done(1, "", "adb: connection reset\n")],
    ids=["signal", "no-android-result"],
)
def test_an_update_that_ends_without_androids_result_keeps_its_record_dropped(
    make, state, ending
):
    # Killed by a signal, or failed without Android's "Failure [...]": it
    # may have committed, so the record is not restored, on disk either.
    d = updating(make, state, broker.PENDING)
    real = d.run

    def commits_then_ends(cmd, **kwargs):
        if "--no-streaming" in " ".join(cmd):
            real(cmd, **kwargs)
            return ending
        return real(cmd, **kwargs)

    d.run = commits_then_ends
    result = run(d, ["install"], apk="u.apk")
    assert result["rc"] == 1
    assert "may have finished on the device" in result["err"]
    restarted = broker.Device("TAB123", ["*.debug"], real, state)
    assert restarted.installed == {}
    assert run(restarted, ["install"], apk="u.apk")["rc"] == 126
    assert sum("--no-streaming" in c for c in real.calls) == 1


def test_install_refuses_what_aapt_cannot_read(make):
    d = make({"aapt dump": Done(1, "", "not a zip")}, installed=())
    assert run(d, ["install"], apk="u.apk")["rc"] == 126


def test_a_failed_install_records_nothing(make):
    d = make(
        {
            "aapt dump": Done(0, "package: name='dev.new.debug'\n"),
            "--no-streaming": Done(
                1,
                "",
                "adb: failed to install u.apk: Failure [INSTALL_FAILED_INVALID_APK]\n",
            ),
        },
        installed=(),
    )
    assert run(d, ["install"], apk="u.apk")["rc"] == 1
    assert d.installed == {}


# The package commands --------------------------------------------------------


def test_start_launches_the_package(make):
    d = make()
    assert run(d, ["start", PKG])["rc"] == 0
    assert d.run.ran(f"shell monkey -p {PKG} -c android.intent.category.LAUNCHER 1")


def test_stop_clear_and_uninstall(make, state):
    d = make()
    run(d, ["stop", PKG])
    run(d, ["clear", PKG])
    assert d.run.ran(f"shell am force-stop {PKG}")
    assert d.run.calls[-1].endswith(f"exit 4; }}; pm clear --user 0 {PKG}")
    run(d, ["uninstall", PKG])
    assert d.run.calls[-1].endswith(f"exit 4; }}; pm uninstall --user 0 {PKG}")
    assert PKG not in d.run.packages
    assert d.installed == {}
    assert saved(state) == {}


def test_a_failed_uninstall_keeps_the_package_in_reach(make):
    d = make({"pm uninstall": Done(1, "", "Failure\n")})
    run(d, ["uninstall", PKG])
    assert PKG in d.installed


@pytest.mark.parametrize("command", ["clear", "uninstall"])
def test_clear_and_uninstall_check_the_install_in_the_same_device_shell(make, command):
    d = make()
    run(d, [command, PKG])
    script = d.run.calls[-1]
    assert script.startswith(
        f"adb -s TAB123 shell s=$(dumpsys package {PKG} 2>/dev/null"
    )
    assert (
        f"[ \"$s\" = '{STAMP}' ] || {{ echo {broker.CHANGED}; exit 4; }}; pm {command}"
        in script
    )


@pytest.mark.parametrize("command", ["clear", "uninstall"])
def test_an_update_after_the_check_is_caught_on_the_device(make, state, command):
    # owned() reads the recorded stamp, then the device's changes before
    # the command's own shell reads it again.
    class Updated(Runner):
        def __call__(self, cmd, **kwargs):
            if "exit 4" in " ".join(cmd):
                self.packages[PKG] = "2026-12-09 09:00:00"
            return super().__call__(cmd, **kwargs)

    d = broker.Device("TAB123", ["*.debug"], Updated(), state)
    d.installed[PKG] = STAMP
    result = run(d, [command, PKG])
    assert result["rc"] == 126
    assert "changed on the device" in result["err"]
    assert PKG in d.run.packages
    assert d.installed == {}
    assert saved(state) == {}


@pytest.mark.parametrize("command", ["clear", "uninstall"])
def test_a_stamp_the_device_shell_cannot_read_keeps_the_record(make, state, command):
    # dumpsys fails in the command's own shell after owned() read it fine.
    class Unread(Runner):
        def __call__(self, cmd, **kwargs):
            if "exit 5" in " ".join(cmd):
                return Done(5, f"{broker.UNREAD}\n")
            return super().__call__(cmd, **kwargs)

    d = broker.Device("TAB123", ["*.debug"], Unread(), state)
    d.installed[PKG] = STAMP
    d.save()
    result = run(d, [command, PKG])
    assert result["rc"] == 126
    assert "could not read" in result["err"]
    assert PKG in d.run.packages
    assert d.installed == {PKG: STAMP}
    assert saved(state) == {PKG: STAMP}


ALL_PACKAGES = f"package:com.owner.mail uid:10100\npackage:{PKG} uid:10234\n"


def test_logcat_reads_the_packages_uid_from_the_whole_buffer(make):
    d = make({"list packages -U": Done(0, ALL_PACKAGES), "logcat": Done(0, "line\n")})
    assert run(d, ["logcat", PKG, "50"]) == {"rc": 0, "out": "line\n", "err": ""}
    assert d.run.ran("logcat -d --uid=10234")
    assert not d.run.ran(" -t ")


def test_logcat_keeps_the_last_lines_capped_and_by_default(make):
    log = "".join(f"line {i}\n" for i in range(broker.MAX_LINES + 300))
    d = make({"list packages -U": Done(0, ALL_PACKAGES), "logcat": Done(0, log)})
    assert (
        run(d, ["logcat", PKG, "2"])["out"]
        == f"line {broker.MAX_LINES + 298}\nline {broker.MAX_LINES + 299}\n"
    )
    assert run(d, ["logcat", PKG, "9999"])["out"].count("\n") == broker.MAX_LINES
    assert run(d, ["logcat", PKG])["out"].count("\n") == 200


def test_a_failed_logcat_returns_no_lines(make):
    d = make(
        {
            "list packages -U": Done(0, ALL_PACKAGES),
            "logcat": Done(1, "partial\n", "error\n"),
        }
    )
    assert run(d, ["logcat", PKG]) == {"rc": 1, "out": "", "err": "error\n"}


@pytest.mark.parametrize("rest", [["x"], ["1", "2"]])
def test_logcat_takes_a_number_only(make, rest):
    assert run(make(), ["logcat", PKG, *rest])["rc"] == 126


@pytest.mark.parametrize("lines", ["0", "00", "12345", "x"])
def test_logcat_takes_one_line_or_more(make, lines):
    result = run(make(), ["logcat", PKG, lines])
    assert result["rc"] == 126
    assert "optional number of lines" in result["err"]


def test_logcat_refuses_a_shared_uid(make):
    d = make(
        {
            "list packages -U": Done(
                0, f"package:com.owner.companion uid:10234\npackage:{PKG} uid:10234\n"
            )
        }
    )
    result = run(d, ["logcat", PKG])
    assert result["rc"] == 126
    assert "no uid of its own" in result["err"]
    assert not d.run.ran("logcat -d")


def test_logcat_without_an_answer(make):
    assert run(make({"list packages -U": OFFLINE}), ["logcat", PKG])["rc"] == 1


# The screen: checked on the device, in the same shell ------------------------


NOT_IN_FRONT = Done(3, f"{broker.NOT_IN_FRONT}\n")


@pytest.mark.parametrize(
    "argv", [["screencap", PKG], ["ui", PKG], ["input", PKG, "tap", "1", "2"]]
)
def test_the_screen_is_off_limits_while_another_app_is_in_front(make, argv):
    d = make({"topResumedActivity": NOT_IN_FRONT})
    result = run(d, argv)
    assert result["rc"] == 126
    assert "not in front" in result["err"]
    assert not d.run.ran("exec-out")


def test_the_check_and_the_command_are_one_device_shell(make):
    d = make()
    run(d, ["input", PKG, "tap", "10", "20"])
    script = d.run.calls[-1]
    assert script.startswith('adb -s TAB123 shell case "$(dumpsys activity activities')
    assert f'*" {PKG}/"*) ;;' in script
    assert script.endswith("esac; input tap 10 20 || exit $?")


def test_what_reads_the_screen_is_checked_again_after(make):
    d = make({"exec-out cat": Done(0, b"\x89PNG", b"")})
    run(d, ["screencap", PKG])
    script = next(c for c in d.run.calls if "screencap -p" in c)
    after = script.split("|| exit $?; ", 1)[1]
    assert after.startswith('case "$(dumpsys activity activities')
    assert f"rm -f {broker.SCRATCH}.png; echo {broker.NOT_IN_FRONT}; exit 3" in after


def test_a_file_left_from_an_earlier_capture_is_removed_first(make):
    d = make({"exec-out cat": Done(0, b"\x89PNG", b"")})
    run(d, ["screencap", PKG])
    script = next(c for c in d.run.calls if "screencap -p" in c)
    assert script.startswith(f"adb -s TAB123 shell rm -f {broker.SCRATCH}.png; case ")


def test_screencap_returns_the_png_as_data(make):
    d = make({"exec-out cat": Done(0, b"\x89PNG", b"")})
    result = run(d, ["screencap", PKG])
    assert result["rc"] == 0
    assert base64.b64decode(result["data"]) == b"\x89PNG"
    assert d.run.ran(f"shell rm -f {broker.SCRATCH}.png")


def test_a_failed_screencap_on_the_device(make):
    d = make({"topResumedActivity": Done(1, "", "screencap failed\n")})
    assert run(d, ["screencap", PKG]) == {
        "rc": 1,
        "out": "",
        "err": "screencap failed\n",
    }


def test_a_failed_read_back_has_no_data(make):
    d = make({"exec-out cat": Done(1, b"", b"No such file")})
    assert run(d, ["screencap", PKG]) == {"rc": 1, "out": "", "err": "No such file"}


DUMP = (
    "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation=\"0\">"
    '<node package="com.android.systemui" text="Mail from Bob" bounds="[0,0][10,10]"/>'
    f'<node package="{PKG}" text="Settings" resource-id="x:id/s" clickable="true" checked="false" bounds="[1,2][3,4]">'
    f'<node package="{PKG}" text="" class="android.widget.Switch" bounds="[5,6][7,8]"/></node>'
    "</hierarchy>"
)


def test_ui_lists_only_the_packages_own_views(make):
    d = make({"exec-out cat": Done(0, DUMP.encode(), b"")})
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


def test_ui_with_no_dump(make):
    d = make({"exec-out cat": Done(0, b"ERROR: could not get idle state", b"")})
    assert run(d, ["ui", PKG]) == {
        "rc": 1,
        "out": "",
        "err": f"adb-broker: {broker.SCRATCH}.xml did not come back from the device\n",
    }


def test_a_dump_cut_short_is_no_tree():
    assert broker.view_tree("<?xml version='1.0' ?><hierarchy><node", PKG) is None


def test_ui_with_a_broken_dump(make):
    d = make(
        {
            "exec-out cat": Done(
                0, b"<?xml version='1.0' ?><hierarchy><node></hierarchy>", b""
            )
        }
    )
    assert run(d, ["ui", PKG]) == {
        "rc": 1,
        "out": "",
        "err": "adb-broker: no view tree in the dump\n",
    }


def test_a_screenshot_that_did_not_come_back(make):
    d = make({"exec-out cat": Done(0, b"", b"")})
    result = run(d, ["screencap", PKG])
    assert result["rc"] == 1
    assert "did not come back" in result["err"]
    assert "data" not in result


def test_input_needs_the_packages_window_to_have_the_focus(make):
    d = make()
    run(d, ["input", PKG, "tap", "1", "2"])
    assert "dumpsys window 2>/dev/null | grep -m 1 mCurrentFocus" in d.run.calls[-1]


def test_a_package_also_in_another_user_is_out_of_reach(make):
    d = make(
        {
            "dumpsys package": Done(
                0,
                f"  Package [{PKG}]\n    lastUpdateTime={STAMP}\n"
                "    User 0: installed=true\n    User 10: installed=true\n",
            )
        }
    )
    result = run(d, ["uninstall", PKG])
    assert result["rc"] == 126
    assert "another user" in result["err"]
    assert not d.run.ran("pm uninstall")


def test_an_install_whose_time_could_not_be_read_is_confirmed_by_installing_again(
    make, state
):
    d = make({"aapt dump": Done(0, "package: name='dev.new.debug'\n")}, installed=())
    real = d.run

    def drops_after_install(cmd, **kwargs):
        line = " ".join(cmd)
        if (
            "dumpsys package" in line
            and real.ran("--no-streaming")
            and not real.ran("monkey")
        ):
            real.calls.append(line)
            return OFFLINE
        return real(cmd, **kwargs)

    d.run = drops_after_install
    assert run(d, ["install"], apk="u.apk")["rc"] == 0
    assert d.installed == {"dev.new.debug": broker.PENDING}
    d.run = real
    # Whatever is there now (the broker's, or a copy put there since) is
    # not adopted on its own.
    result = run(d, ["start", "dev.new.debug"])
    assert result["rc"] == 126
    assert "could not be confirmed" in result["err"]
    assert not real.ran("monkey")
    assert saved(state) == {"dev.new.debug": broker.PENDING}
    assert run(d, ["install"], apk="u.apk")["rc"] == 0
    assert real.ran(" install -r --no-streaming ")
    assert saved(state) == {"dev.new.debug": STAMP}
    assert run(d, ["start", "dev.new.debug"])["rc"] == 0


def test_typed_text_is_left_out_of_the_log(make, capsys):
    a, b = socket.socketpair()
    a.sendall(
        json.dumps(
            {"argv": ["input", PKG, "text", "synthetic-marker"], "length": 0}
        ).encode()
        + b"\n"
    )
    a.shutdown(socket.SHUT_WR)
    broker.serve(b, "unattended", make(), POLICIES)
    out = capsys.readouterr().out
    assert "synthetic-marker" not in out
    assert '"<text>"' in out


def test_ui_that_fails_on_the_device(make):
    d = make({"topResumedActivity": Done(2, "", "uiautomator: error\n")})
    assert run(d, ["ui", PKG])["rc"] == 2


def test_view_trees():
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
        (["text", "192.0.2.1"], "input text 192.0.2.1"),
        (["text", "a b"], "input text a%sb"),
        (["text", "it's"], "input text 'it'\"'\"'s'"),
    ],
)
def test_input_takes_fixed_forms(make, rest, sent):
    d = make()
    assert run(d, ["input", PKG, *rest])["rc"] == 0
    assert d.run.ran(f"; {sent} || exit $?")


@pytest.mark.parametrize(
    "rest",
    [
        [],
        ["tap", "1"],
        ["tap", "1", "x"],
        ["swipe", "1", "2"],
        ["keyevent", "4"],
        ["keyevent", "KEYCODE_HOME"],
        ["keyevent", "KEYCODE_POWER"],
        ["text", "é"],
        ["text", "50%"],
        ["text", "a" * 201],
        ["roll"],
    ],
)
def test_input_refuses_anything_else(make, rest):
    d = make()
    assert run(d, ["input", PKG, *rest])["rc"] == 126
    assert not d.run.ran("input ")


def test_the_device_quotes_shell_arguments(make):
    d = make()
    d.shell("input", "text", "a;b")
    assert d.run.calls[-1] == "adb -s TAB123 shell input text 'a;b'"


# Requests over the socket ----------------------------------------------------


def request(argv, payload=b"", length=None):
    head = (
        json.dumps(
            {"argv": argv, "length": len(payload) if length is None else length}
        ).encode()
        + b"\n"
    )
    return head + payload


def serve(raw, d, level="unattended", slots=None):
    a, b = socket.socketpair()
    a.sendall(raw)
    a.shutdown(socket.SHUT_WR)
    broker.serve(b, level, d, POLICIES, slots)
    raw = a.makefile("rb").read()
    return json.loads(raw.removeprefix(b"continue\n"))


def test_serve_answers_a_request(make, capsys):
    d = make({"get-state": Done(0, "device\n")})
    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    assert serve(request(["devices"]), d, slots=slots)["rc"] == 0
    assert 'RUN unattended ["devices"]' in capsys.readouterr().out
    assert slots.acquire(blocking=False)


def test_serve_logs_a_refusal(make, capsys):
    assert serve(request(["shell"]), make())["rc"] == 126
    assert 'REFUSE unattended ["shell"]' in capsys.readouterr().out


def test_serve_writes_the_apk_and_removes_it(make, tmp_path, monkeypatch):
    monkeypatch.setattr(broker.tempfile, "tempdir", str(tmp_path))
    d = make({"aapt dump": Done(0, "package: name='dev.new.debug'\n")}, installed=())
    seen = {}
    real = d.run

    def adb(cmd, **kwargs):
        if cmd[0] == "aapt":
            with open(cmd[-1], "rb") as f:
                seen["bytes"] = f.read()
        return real(cmd, **kwargs)

    d.run = adb
    assert serve(request(["install"], b"APK" * 1000), d)["rc"] == 0
    assert seen["bytes"] == b"APK" * 1000
    assert sorted(os.listdir(tmp_path)) == ["installed.json"]


def test_an_apk_is_not_read_for_a_request_that_takes_none(make, tmp_path, monkeypatch):
    monkeypatch.setattr(broker.tempfile, "tempdir", str(tmp_path))
    result = serve(request(["start", PKG], b"APK"), make())
    assert result["rc"] == 126
    assert "nothing else takes one" in result["err"]
    assert os.listdir(tmp_path) == []


def test_an_apk_with_nowhere_to_go(make, tmp_path, monkeypatch):
    monkeypatch.setattr(broker.tempfile, "tempdir", str(tmp_path / "gone"))
    result = serve(request(["install"], b"APK"), make())
    assert result["rc"] == 2
    assert "could not be received" in result["err"]


def test_an_apk_that_cannot_be_written(make, tmp_path, monkeypatch):
    monkeypatch.setattr(broker.tempfile, "tempdir", str(tmp_path))
    real = broker.os.fdopen

    class Full:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.f.close()

        def write(self, data):
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(broker.os, "fdopen", lambda fd, mode: Full(real(fd, mode)))
    result = serve(request(["install"], b"APK"), make())
    assert result["rc"] == 2
    assert "could not be received" in result["err"]
    assert os.listdir(tmp_path) == []


def test_serve_times_out(make):
    d = make({"get-state": subprocess.TimeoutExpired("adb", 300)})
    assert serve(request(["devices"]), d)["rc"] == 124


def test_a_request_behind_another_is_answered_busy(make, monkeypatch):
    monkeypatch.setattr(broker, "QUEUE_WAIT", 0.05)
    d = make({"get-state": Done(0, "device\n")})
    d.lock.acquire()
    try:
        result = serve(request(["devices"]), d)
    finally:
        d.lock.release()
    assert result["rc"] == 75
    assert "busy" in result["err"]
    assert not d.run.ran("get-state")


def test_a_failure_inside_the_broker_fails_the_request(make, capsys):
    d = make({"get-state": RuntimeError("boom")})
    result = serve(request(["devices"]), d)
    assert result["rc"] == 1
    assert "failed inside the broker" in result["err"]
    assert "RuntimeError('boom')" in capsys.readouterr().err
    assert d.lock.acquire(blocking=False)


def test_device_output_that_is_not_utf8_is_read_anyway(make):
    d = make()
    seen = []

    def adb(cmd, **kwargs):
        seen.append(kwargs)
        return Done(0, "x", "")

    d.run = adb
    d.adb("logcat", "-d")
    d.adb("exec-out", "screencap", "-p", binary=True)
    text, binary = seen
    assert (text["encoding"], text["errors"]) == ("utf-8", "replace")
    assert not {"encoding", "errors", "text"} & binary.keys()


@pytest.mark.parametrize(
    "raw",
    [
        b"not json\n",
        b'{"length": 0}\n',
        b'{"argv": ["devices"], "length": "x"}\n',
        b'{"argv": ["devices"], "length": 1e999}\n',
        b'{"argv": ["devices"], "length": true}\n',
        b"[1]\n",
        b'{"argv": ["devices"]}',
    ],
)
def test_serve_refuses_a_malformed_request(make, raw, capsys):
    assert serve(raw, make())["rc"] == 2
    assert "REJECT unattended" in capsys.readouterr().out


def test_a_request_never_run_is_logged_as_rejected(make, monkeypatch, capsys):
    monkeypatch.setattr(broker, "QUEUE_WAIT", 0.05)
    d = make()
    d.lock.acquire()
    try:
        serve(request(["devices"]), d)
    finally:
        d.lock.release()
    assert 'REJECT unattended ["devices"]' in capsys.readouterr().out


def test_a_failed_upload_is_logged_as_rejected(make, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(broker.tempfile, "tempdir", str(tmp_path))
    serve(request(["install"], b"short", length=100), make())
    assert 'REJECT unattended ["install"]' in capsys.readouterr().out


def test_serve_refuses_an_apk_too_large(make):
    assert serve(request(["install"], length=broker.MAX_APK + 1), make())["rc"] == 126


def test_serve_says_when_the_apk_ends_early(make, tmp_path, monkeypatch):
    monkeypatch.setattr(broker.tempfile, "tempdir", str(tmp_path))
    assert serve(request(["install"], b"short", length=100), make())["rc"] == 2
    assert os.listdir(tmp_path) == []


def test_a_request_that_trickles_in_is_cut_off(make, monkeypatch):
    monkeypatch.setattr(broker, "READ_TIMEOUT", 0.2)
    a, b = socket.socketpair()
    a.sendall(b'{"argv": ["devices"]')
    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    broker.serve(b, "hardened", make(), POLICIES, slots)
    assert slots.acquire(blocking=False)
    a.close()


def test_a_request_kept_alive_past_the_deadline_is_cut_off(make, monkeypatch):
    # Each piece comes well within the idle timeout; the whole request does
    # not, and the total deadline ends it before the sender gives up.
    monkeypatch.setattr(broker, "READ_TIMEOUT", 0.3)
    a, b = socket.socketpair()
    stop = threading.Event()

    def trickle():
        a.sendall(b'{"argv": ["devices"], "pad": "')
        while not stop.wait(0.05):
            try:
                a.sendall(b"x")
            except OSError:
                return

    sender = threading.Thread(target=trickle, daemon=True)
    sender.start()
    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    done = threading.Thread(
        target=broker.serve, args=(b, "hardened", make(), POLICIES, slots), daemon=True
    )
    done.start()
    done.join(3)
    stop.set()
    assert not done.is_alive()
    assert slots.acquire(blocking=False)
    a.close()


def test_a_client_that_goes_away_frees_its_slot(make):
    a, b = socket.socketpair()
    a.close()
    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    broker.serve(b, "hardened", make(), POLICIES, slots)
    assert slots.acquire(blocking=False)


class Listener:
    """A listening socket whose accept() hands out `conn`."""

    def __init__(self, conn):
        self.conn = conn

    def accept(self):
        return self.conn, None


def taken():
    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    return slots


@pytest.mark.parametrize("argv", [["devices"], ["install"]])
def test_accept_answers_busy_after_reading_the_request(make, argv):
    # As the client does: the request first, then (an install waiting for
    # "continue") the first line back, with nothing shut down.
    a, b = socket.socketpair()
    a.sendall(request(argv, length=5 if argv == ["install"] else 0))
    rejects = threading.BoundedSemaphore(1)
    broker.accept(Listener(b), "hardened", make(), POLICIES, taken(), rejects)
    assert json.loads(a.makefile("rb").readline())["rc"] == 75
    assert rejects.acquire(timeout=2)


def test_with_no_busy_reply_left_the_connection_is_closed(make):
    a, b = socket.socketpair()
    rejects = threading.BoundedSemaphore(1)
    rejects.acquire()
    broker.accept(Listener(b), "hardened", make(), POLICIES, taken(), rejects)
    assert a.recv(10) == b""


def test_a_busy_reply_to_a_client_gone_stops_nothing(make):
    a, b = socket.socketpair()
    a.close()
    rejects = threading.BoundedSemaphore(1)
    broker.accept(Listener(b), "hardened", make(), POLICIES, taken(), rejects)
    assert rejects.acquire(timeout=2)


class Refusing:
    def accept(self):
        raise OSError(24, "Too many open files")


def test_an_accept_that_fails_is_logged_and_passed(make, capsys):
    slots = threading.BoundedSemaphore(1)
    broker.accept(Refusing(), "hardened", make(), POLICIES, slots)
    assert "accept failed" in capsys.readouterr().err
    assert slots.acquire(blocking=False)


def test_accept_serves_on_a_thread(make):
    a, b = socket.socketpair()
    a.sendall(request(["devices"]))
    a.shutdown(socket.SHUT_WR)
    d = make({"get-state": Done(0, "device\n")})
    broker.accept(Listener(b), "hardened", d, POLICIES, threading.BoundedSemaphore(1))
    assert json.loads(a.makefile("rb").read())["rc"] == 0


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
    monkeypatch.setattr(broker, "STATE_DIR", str(tmp_path))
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

    def fake_accept(sock, level, dev, policies, slots, rejects):
        sock.accept()[0].close()
        served.set()

    monkeypatch.setattr(broker, "accept", fake_accept)
    threading.Thread(target=broker.main, daemon=True).start()
    path = tmp_path / "hardened" / "adb.sock"
    c = socket.socket(socket.AF_UNIX)
    for _ in range(500):
        try:
            c.connect(str(path))
            break
        except OSError:
            # Not bound, or bound and not listening yet.
            threading.Event().wait(0.01)
    c.close()
    assert served.wait(5)


@pytest.mark.parametrize(
    ("on_device", "rc", "marker"),
    [
        (STAMP, 0, None),
        ("2026-12-09 09:00:00", 4, broker.CHANGED),
        (None, 5, broker.UNREAD),
    ],
)
def test_the_device_side_check_runs_in_a_posix_shell(
    make, tmp_path, on_device, rc, marker
):
    """The script as_installed sends, run by sh with dumpsys and pm stubbed:
    the command runs only when the device's stamp is the recorded one, and a
    stamp it cannot read is told apart from one that changed."""
    d = make()
    d.as_installed(PKG, ("pm", "clear", "--user", "0", PKG))
    script = d.run.calls[-1].split(" shell ", 1)[1]
    dump = "Packages:\n"
    if on_device is not None:
        dump += (
            f"  Package [{PKG}] (1a2b3c):\n    versionCode=1\n"
            f"    lastUpdateTime={on_device}  \n    firstInstallTime=2026-12-01 08:00:00\n"
        )
    (tmp_path / "dump.txt").write_text(dump)
    for name, body in (
        ("dumpsys", f'cat "{tmp_path}/dump.txt"'),
        ("pm", f'echo "pm $*" > "{tmp_path}/ran"; echo Success'),
    ):
        stub = tmp_path / name
        stub.write_text(f"#!/bin/sh\n{body}\n")
        stub.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    sh = shutil.which("sh")
    assert sh is not None
    # The broker's own script, run by the shell it is written for.
    p = subprocess.run(  # noqa: S603
        [sh, "-c", script], check=False, capture_output=True, text=True, env=env
    )
    assert p.returncode == rc
    if marker is None:
        assert (tmp_path / "ran").read_text() == f"pm clear --user 0 {PKG}\n"
    else:
        assert marker in p.stdout
        assert not (tmp_path / "ran").exists()
