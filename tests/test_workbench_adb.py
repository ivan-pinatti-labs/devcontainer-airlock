"""Tests for images/workbench/bin/adb, the adb broker's client in the
workbench: a broker on a socket in the test's own directory answers it."""

from __future__ import annotations

import base64
import json
import os
import socket
import threading

import pytest
from conftest import load

client = load("images/workbench/bin/adb", "adb_client")
PKG = "dev.example.app.debug"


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
            if head["length"]:
                conn.sendall(b"continue\n")
            self.seen = (head, f.read(head["length"]) if head["length"] else b"")
            conn.sendall(json.dumps(self.answer).encode())
        self.server.close()


@pytest.fixture(autouse=True)
def in_tmp(tmp_path, monkeypatch):
    # The client takes paths only inside the current directory.
    monkeypatch.chdir(tmp_path)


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


def test_client_never_overwrites_a_file(sock, tmp_path, capsys):
    kept = tmp_path / "notes.png"
    kept.write_bytes(b"mine")
    Broker(sock, {"rc": 0, "out": "", "err": "", "data": "AA=="})
    assert client.main(["screencap", PKG, str(kept)]) == 1
    assert kept.read_bytes() == b"mine"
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
    "argv",
    [
        ["install"],
        ["install", "a", "b"],
        ["screencap", PKG],
        ["screencap", PKG, "shot.txt"],
    ],
)
def test_client_usage_errors(argv, capsys):
    assert client.main(argv) == 2


def test_client_cannot_read_the_apk(tmp_path, capsys):
    assert client.main(["install", str(tmp_path / "none.apk")]) == 1
    assert "cannot read" in capsys.readouterr().err


def test_client_refuses_what_is_not_a_file(tmp_path, capsys):
    fifo = tmp_path / "app.apk"
    os.mkfifo(fifo)
    assert client.main(["install", str(fifo)]) == 2
    assert "is not a file" in capsys.readouterr().err


def test_client_refuses_an_apk_over_the_limit(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(client, "MAX_APK", 4)
    apk = tmp_path / "app.apk"
    apk.write_bytes(b"PK\x03\x04data")
    assert client.main(["install", str(apk)]) == 2
    assert "over the broker's" in capsys.readouterr().err


def test_client_refuses_an_apk_outside_the_current_directory(
    tmp_path, capsys, monkeypatch
):
    (tmp_path / "app.apk").write_bytes(b"PK")
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    assert client.main(["install", "../app.apk"]) == 2
    assert "outside the current directory" in capsys.readouterr().err


def test_client_refuses_a_link_out_of_the_current_directory(tmp_path, monkeypatch):
    (tmp_path / "app.apk").write_bytes(b"PK")
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "app.apk").symlink_to(tmp_path / "app.apk")
    monkeypatch.chdir(tmp_path / "work")
    assert client.main(["install", "app.apk"]) == 2


def test_client_refuses_a_screenshot_outside_the_current_directory(capsys):
    assert client.main(["screencap", "dev.example.app.debug", "../shot.png"]) == 2
    assert "inside the current directory" in capsys.readouterr().err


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


@pytest.mark.parametrize("answer", [{"rc": 0}, "not an object", [1, 2]])
def test_client_malformed_reply(sock, capsys, answer):
    Broker(sock, answer)
    assert client.main(["devices"]) == 127
    assert "malformed reply from the adb broker" in capsys.readouterr().err


def test_client_reads_a_refusal_sent_before_the_apk_was_read(sock, tmp_path):
    apk = tmp_path / "big.apk"
    apk.write_bytes(b"x" * (16 << 20))
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(sock))
    server.listen()

    def refuse_early():
        conn, _ = server.accept()
        conn.makefile("rb").readline()
        conn.sendall(
            json.dumps(
                {"rc": 75, "out": "", "err": "adb-broker: busy, try again\n"}
            ).encode()
        )
        conn.shutdown(socket.SHUT_RDWR)
        conn.close()

    threading.Thread(target=refuse_early, daemon=True).start()
    assert client.main(["install", str(apk)]) == 75
    server.close()
