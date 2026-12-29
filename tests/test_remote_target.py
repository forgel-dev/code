"""Explicit remote target: address and access token for Forgel Code.

These tests exercise the real client library over a loopback TLS listener with
a certificate trusted through the platform trust settings, together with the
validation of incomplete and unusable settings, the failure statements of a
remote daemon and the unchanged same-machine start.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import interactive, remote, screen  # noqa: E402
from forgel_code.cli import main  # noqa: E402
from forgel_code.daemon import Daemon  # noqa: E402
from forgel_code.engine import Engine, EngineError  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from forgel_code.terminal import Terminal  # noqa: E402
from tests.display import Display  # noqa: E402
from tests.test_in_flight_indicator import Screen, wait_for  # noqa: E402
from tests.fake_daemon import (  # noqa: E402
    API_VERSION,
    DaemonServer,
    _home_instance,
    _send_json,
    close_session,
    response_handler,
    start_daemon,
)

TOKEN = "remote-secret-token-12345"
PASSWORD = "remote-password-67890"

CERT_DIR = None
TRUSTED_CERT = None
TRUSTED_KEY = None
UNTRUSTED_CERT = None
UNTRUSTED_KEY = None


def _make_certificate(directory: Path, name: str):
    key = directory / (name + ".key")
    cert = directory / (name + ".crt")
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "2",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost,IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    return cert, key


def setUpModule() -> None:
    global CERT_DIR, TRUSTED_CERT, TRUSTED_KEY, UNTRUSTED_CERT, UNTRUSTED_KEY
    if (
        TRUSTED_CERT is not None
        and Path(TRUSTED_CERT).exists()
        and Path(UNTRUSTED_CERT).exists()
    ):
        return
    CERT_DIR = tempfile.TemporaryDirectory()
    directory = Path(CERT_DIR.name)
    TRUSTED_CERT, TRUSTED_KEY = _make_certificate(directory, "trusted")
    UNTRUSTED_CERT, UNTRUSTED_KEY = _make_certificate(directory, "untrusted")


def tearDownModule() -> None:
    if CERT_DIR is not None:
        CERT_DIR.cleanup()


@contextlib.contextmanager
def environment(values):
    saved = dict(os.environ)
    os.environ.clear()
    os.environ.update(values)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


class RecordingOutput(io.StringIO):
    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()

    def write(self, text: str) -> int:
        with self._lock:
            return super().write(text)

    def getvalue(self) -> str:
        with self._lock:
            return super().getvalue()


class TtyScreen(io.StringIO):
    """Output and input that report themselves as a terminal."""

    def __init__(self, columns: int = 80, lines: int = 24) -> None:
        super().__init__()
        self.display = Display(columns, lines)

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.display.write(text)
        return len(text)

    def text(self) -> str:
        return self.display.text()


class RemoteDaemon(DaemonServer):
    """A TLS stand-in daemon speaking the published API contract remotely."""

    def __init__(
        self,
        home: Path,
        handler=None,
        env=None,
        *,
        handshake_error=None,
        handshake_status: int = 401,
        api_version=None,
    ) -> None:
        self._ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._ssl.load_cert_chain(str(TRUSTED_CERT), str(TRUSTED_KEY))
        self._handshake_error = handshake_error
        self._handshake_status = handshake_status
        self._handshake_version = api_version
        super().__init__(home, handler=handler, env=env)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                raw, _address = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._serve_one, args=(raw,), daemon=True).start()

    def _serve_one(self, raw) -> None:
        try:
            raw.settimeout(10.0)
            connection = self._ssl.wrap_socket(raw, server_side=True)
        except (OSError, ssl.SSLError):
            try:
                raw.close()
            except OSError:
                pass
            return
        self._handle(connection)

    def _dispatch(self, connection, method, target, payload) -> None:
        path = target.split("?", 1)[0]
        if path == "/v1/handshake":
            version = (
                self._handshake_version
                if self._handshake_version is not None
                else self.api_version
            )
            if self._handshake_error is not None:
                code, message = self._handshake_error
                _send_json(
                    connection,
                    self._handshake_status,
                    {
                        "api_version": version,
                        "type": "error",
                        "ok": False,
                        "error": {"code": code, "message": message},
                    },
                )
                return
            _send_json(
                connection,
                200,
                {
                    "api_version": version,
                    "type": "daemon",
                    "ok": True,
                    "instance": _home_instance(self.home),
                },
            )
            return
        super()._dispatch(connection, method, target, payload)


class OutageRemoteDaemon(RemoteDaemon):
    """A remote stand-in that can stop listening and return at the same address."""

    def go_down(self) -> None:
        self._stop.set()
        try:
            self._listener.close()
        except OSError:
            pass
        self._thread.join(2.0)

    def come_back(self) -> None:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", self.port))
        listener.listen(64)
        listener.settimeout(0.05)
        self._stop = threading.Event()
        self._listener = listener
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()


def start_remote(testcase, directory: Path, handler=None, env=None, **options) -> RemoteDaemon:
    server = RemoteDaemon(
        directory / "remote-home", handler=handler, env=env, **options
    )
    testcase.addCleanup(server.close)
    return server


def free_port() -> int:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    listener.close()
    return port


def write_engine(directory: Path) -> Path:
    script = directory / "engine_stub.py"
    script.write_text(
        "import json, os, sys\n"
        "log = os.environ.get('REMOTE_ENGINE_LOG')\n"
        "if log:\n"
        "    with open(log, 'a', encoding='utf-8') as handle:\n"
        "        handle.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[1:2] == ['version']:\n"
        "    value = os.environ.get('REMOTE_ENGINE_VERSION', '0.9.0')\n"
        "    if value == 'unreadable':\n"
        "        sys.stdout.write('not a version report\\n')\n"
        "        raise SystemExit(3)\n"
        "    sys.stdout.write(json.dumps({'ok': True, 'kind': 'version', "
        "'text': value, 'version': value}) + '\\n')\n"
        "    sys.stdout.flush()\n"
        "    raise SystemExit(0)\n"
        "sys.stdout.write(json.dumps({'ok': True}) + '\\n')\n",
        encoding="utf-8",
    )
    launcher = directory / "forgel"
    launcher.write_text(
        '#!/bin/sh\nexec %s %s "$@"\n'
        % (shlex.quote(sys.executable), shlex.quote(str(script))),
        encoding="utf-8",
    )
    launcher.chmod(
        launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
    )
    return launcher


def remote_env(base: dict, **extra) -> dict:
    env = dict(base)
    env.pop("FORGEL_CODE_REMOTE", None)
    env.pop("FORGEL_CODE_TOKEN", None)
    env.update(extra)
    return env


class RemoteSettingsTest(unittest.TestCase):
    def test_precedence_and_environment_fallback(self) -> None:
        env = {
            remote.ADDRESS_ENV: "https://env.example:8443",
            remote.TOKEN_ENV: "env-token",
        }
        chosen = remote.resolve(
            "https://direct.example", "direct-token", environ=env
        )
        self.assertTrue(chosen.remote)
        self.assertEqual(chosen.address, "https://direct.example")
        self.assertEqual(chosen.token, "direct-token")
        self.assertIsNone(chosen.error)

        from_env = remote.resolve(environ=env)
        self.assertTrue(from_env.remote)
        self.assertEqual(from_env.address, "https://env.example:8443")
        self.assertEqual(from_env.token, "env-token")
        self.assertIsNone(from_env.error)

        local = remote.resolve(environ={})
        self.assertFalse(local.remote)
        self.assertIsNone(local.error)

    def test_incomplete_or_unusable_settings_are_refused(self) -> None:
        cases = [
            ("https://daemon.example", None, "token is missing"),
            (None, "abc", "address is missing"),
            ("", "abc", "address is missing"),
            ("https://daemon.example", "", "token is missing"),
            ("", "", "missing or empty"),
            ("http://daemon.example", "abc", "not protected"),
            ("daemon.example", "abc", "not protected"),
            ("https://user:pass@daemon.example", "abc", "user name or password"),
            ("https://daemon.example/path", "abc", "path"),
            ("https://daemon.example?x=1", "abc", "query"),
            ("https://daemon.example#frag", "abc", "fragment"),
            ("https://daemon.example:bad", "abc", "port is not usable"),
            ("https://daemon.example", "has space", "token is invalid"),
            ("https://daemon.example", "bad\u2603token", "token is invalid"),
        ]
        for address, token, expected in cases:
            with self.subTest(address=address, token=token):
                message, code = remote.validate(address, token)
                self.assertIsNotNone(message)
                self.assertIn(expected, message.lower())
                self.assertEqual(message, remote.scrub(message, token))
                self.assertTrue(code)

    def test_one_shot_refuses_bad_settings_before_any_action(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            home = Path(name)
            engine = write_engine(home)
            log = home / "engine.log"
            env = {
                "PATH": os.environ.get("PATH", ""),
                "FORGEL_CODE_HOME": str(home / "client"),
                "FORGEL_HOME": str(home / "engine-home"),
                "FORGEL_ENGINE": str(engine),
                "REMOTE_ENGINE_LOG": str(log),
            }
            with environment(env), mock.patch("sdk.connect") as connect:
                stdout, stderr = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    code = main(
                        [
                            "status",
                            "--json",
                            "--remote",
                            "http://daemon.example",
                            "--token",
                            PASSWORD,
                        ]
                    )
            self.assertNotEqual(code, 0)
            connect.assert_not_called()
            self.assertFalse(log.exists())
            payload = json.loads(stdout.getvalue())
            self.assertFalse(payload["ok"])
            self.assertIn("not protected", payload["error"])
            self.assertIn("not protected", stderr.getvalue())
            self.assertNotIn(PASSWORD, stdout.getvalue())
            self.assertNotIn(PASSWORD, stderr.getvalue())

    def test_interactive_refuses_bad_settings_and_repeats_on_a_request(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            home = Path(name)
            engine = write_engine(home)
            log = home / "engine.log"
            env = {
                "PATH": os.environ.get("PATH", ""),
                "NO_COLOR": "1",
                "TERM": "dumb",
                "FORGEL_CODE_HOME": str(home / "client"),
                "FORGEL_HOME": str(home / "engine-home"),
                "FORGEL_ENGINE": str(engine),
                "REMOTE_ENGINE_LOG": str(log),
            }
            out = RecordingOutput()
            with environment(env), mock.patch("sdk.connect") as connect:
                code = interactive.run(
                    engine=Engine(str(engine)),
                    store=Session(home / "client" / "session.json"),
                    out=out,
                    inp=io.StringIO("status\n"),
                    remote_address="https://daemon.example",
                    token=None,
                )
            self.assertEqual(code, 0, out.getvalue())
            connect.assert_not_called()
            self.assertFalse(log.exists())
            text = out.getvalue()
            self.assertGreaterEqual(text.lower().count("token is missing"), 2)
            self.assertIn(interactive.PROMPT, text)


class RemoteConnectionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin_dir = self.home / "bin"
        self.bin_dir.mkdir()
        self.engine = write_engine(self.bin_dir)
        self.engine_log = self.home / "engine.log"
        self.local_daemon = start_daemon(self, self.home / "local-engine-home")
        self.responses = {
            "status": {
                "ok": True,
                "kind": "status",
                "text": "remote ready",
                "release": {"version": "0.9.0", "state": "open"},
            },
            "tasks": {
                "ok": True,
                "tasks": [{"id": "r-1", "state": "ready", "title": "remote task"}],
            },
            "projects": {
                "ok": True,
                "projects": [{"id": "remote-proj", "name": "remote-proj"}],
            },
            "say": {"ok": True, "reply": "remote answer"},
            "project-for": {
                "ok": True,
                "project": {"id": "remote-proj", "name": "remote-proj"},
            },
            "use": {
                "ok": True,
                "kind": "use",
                "project": {"id": "remote-proj", "name": "remote-proj"},
            },
            "session": {
                "ok": True,
                "kind": "session",
                "session": "local",
                "project": "remote-proj",
                "questions": [],
            },
            "history": {"ok": True, "history": []},
            "resume": {"ok": True, "kind": "control", "text": "resumed"},
            "pause": {"ok": True, "kind": "control", "text": "paused"},
            "command": {"ok": True, "kind": "control", "text": "forwarded"},
        }
        self.server = start_remote(
            self, self.home / "remote", handler=response_handler(self.responses)
        )
        self.address = "https://127.0.0.1:%d" % self.server.port

    def base_env(self, **extra):
        return remote_env(
            {
                "PATH": os.environ.get("PATH", ""),
                "NO_COLOR": "1",
                "TERM": "dumb",
                "FORGEL_HOME": str(self.local_daemon.home),
                "FORGEL_CODE_HOME": str(self.home / "client"),
                "FORGEL_ENGINE": str(self.engine),
                "REMOTE_ENGINE_LOG": str(self.engine_log),
                "SSL_CERT_FILE": str(TRUSTED_CERT),
            },
            **extra,
        )

    def run_client(self, *args: str, env=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with environment(env or self.base_env()):
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def engine_calls(self):
        if not self.engine_log.exists():
            return []
        return [
            json.loads(line)
            for line in self.engine_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def test_one_shot_operations_use_the_remote_daemon(self) -> None:
        code, stdout, stderr = self.run_client(
            "status", "--json", "--remote", self.address, "--token", TOKEN
        )
        self.assertEqual(code, 0, stderr)
        self.assertTrue(json.loads(stdout)["ok"])
        self.assertEqual(json.loads(stdout)["result"]["text"], "remote ready")

        code, stdout, stderr = self.run_client(
            "tasks", "--json", "--token", TOKEN, "--remote", self.address
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(stdout)["result"]["tasks"][0]["id"], "r-1")

        code, stdout, stderr = self.run_client(
            "projects", "--json", "--remote", self.address, "--token", TOKEN
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(stdout)["result"]["projects"][0]["id"], "remote-proj")

        code, stdout, stderr = self.run_client(
            "say", "hello", "--json", "--remote", self.address, "--token", TOKEN
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(stdout)["result"]["reply"], "remote answer")

        operations = [request["operation"] for request in self.server.requests]
        for expected in ("status", "tasks", "projects", "say"):
            self.assertIn(expected, operations)
        self.assertEqual(self.local_daemon.requests, [])
        self.assertEqual(self.engine_calls(), [])

    def test_environment_settings_are_honoured_and_direct_option_wins(self) -> None:
        env = self.base_env(
            **{
                remote.ADDRESS_ENV: "http://invalid.invalid",
                remote.TOKEN_ENV: "env-token",
            }
        )
        code, _, stderr = self.run_client("status", "--json", env=env)
        self.assertNotEqual(code, 0)
        self.assertIn("not protected", stderr)
        self.assertEqual(self.server.requests, [])

        env = self.base_env(
            **{remote.ADDRESS_ENV: self.address, remote.TOKEN_ENV: TOKEN}
        )
        code, stdout, stderr = self.run_client("status", "--json", env=env)
        self.assertEqual(code, 0, stderr)
        self.assertTrue(json.loads(stdout)["ok"])

        # The option given directly at start wins over the environment value.
        env = self.base_env(
            **{remote.ADDRESS_ENV: "http://invalid.invalid", remote.TOKEN_ENV: "bad"}
        )
        code, stdout, stderr = self.run_client(
            "status",
            "--json",
            "--remote",
            self.address,
            "--token",
            TOKEN,
            env=env,
        )
        self.assertEqual(code, 0, stderr)
        self.assertTrue(json.loads(stdout)["ok"])
        self.assertEqual(self.local_daemon.requests, [])
        self.assertEqual(self.engine_calls(), [])

    def test_incompatible_interface_version_refuses_without_an_operation(self) -> None:
        server = start_remote(
            self,
            self.home / "versioned",
            handler=response_handler(self.responses),
            api_version=99,
        )
        address = "https://127.0.0.1:%d" % server.port
        code, _, stderr = self.run_client(
            "status", "--json", "--remote", address, "--token", TOKEN
        )
        self.assertNotEqual(code, 0)
        self.assertIn("interface version is incompatible", stderr)
        self.assertEqual(server.requests, [])
        self.assertEqual(self.local_daemon.requests, [])
        self.assertEqual(self.engine_calls(), [])

    def test_operation_version_mismatch_is_reported_clearly(self) -> None:
        handler = response_handler(
            {"status": {"__error__": ("version_mismatch", "the daemon supports another version")}}
        )
        server = start_remote(self, self.home / "mismatch", handler=handler)
        address = "https://127.0.0.1:%d" % server.port
        code, _, stderr = self.run_client(
            "status", "--remote", address, "--token", TOKEN
        )
        self.assertNotEqual(code, 0)
        self.assertIn("interface version is incompatible", stderr)

    def test_refused_token_carries_the_daemons_reason_without_the_token(self) -> None:
        server = start_remote(
            self,
            self.home / "refused",
            handler=response_handler(self.responses),
            handshake_error=("unauthorized", "the token %s was revoked" % TOKEN),
        )
        address = "https://127.0.0.1:%d" % server.port
        code, stdout, stderr = self.run_client(
            "status", "--json", "--remote", address, "--token", TOKEN
        )
        self.assertNotEqual(code, 0)
        self.assertIn("refused access", stderr)
        self.assertIn("revoked", stderr)
        self.assertIn("refused access", json.loads(stdout)["error"])
        self.assertNotIn(TOKEN, stdout)
        self.assertNotIn(TOKEN, stderr)
        self.assertEqual(server.requests, [])
        self.assertEqual(self.local_daemon.requests, [])

    def test_operation_refusal_quotes_no_token(self) -> None:
        handler = response_handler(
            {
                "status": {
                    "__error__": (
                        "unauthorized",
                        "the access token %s was revoked" % TOKEN,
                    )
                }
            }
        )
        server = start_remote(self, self.home / "operation-refusal", handler=handler)
        address = "https://127.0.0.1:%d" % server.port
        code, stdout, stderr = self.run_client(
            "status", "--json", "--remote", address, "--token", TOKEN
        )
        self.assertNotEqual(code, 0)
        self.assertIn("refused access", stderr)
        self.assertNotIn(TOKEN, stdout)
        self.assertNotIn(TOKEN, stderr)

    def test_unverified_peer_states_token_was_not_sent(self) -> None:
        env = self.base_env(SSL_CERT_FILE=str(UNTRUSTED_CERT))
        code, stdout, stderr = self.run_client(
            "status", "--json", "--remote", self.address, "--token", TOKEN, env=env
        )
        self.assertNotEqual(code, 0)
        self.assertIn("not verified", stderr)
        self.assertIn("token was not sent", stderr)
        self.assertNotIn(TOKEN, stdout)
        self.assertNotIn(TOKEN, stderr)
        self.assertEqual(self.server.requests, [])
        self.assertEqual(self.local_daemon.requests, [])

    def test_unprotected_channel_and_disabled_remote_access_are_named(self) -> None:
        cases = [
            ("unprotected_channel", "not protected"),
            ("remote_access_disabled", "remote access is disabled"),
        ]
        for index, (code, wording) in enumerate(cases):
            with self.subTest(code=code):
                server = start_remote(
                    self,
                    self.home / ("cause%d" % index),
                    handler=response_handler(self.responses),
                    handshake_error=(code, "the daemon refused for its own reason"),
                )
                address = "https://127.0.0.1:%d" % server.port
                status, _, stderr = self.run_client(
                    "status", "--remote", address, "--token", TOKEN
                )
                self.assertNotEqual(status, 0)
                self.assertIn(wording, stderr)
                self.assertIn("own reason", stderr)
                self.assertEqual(server.requests, [])

    def test_unreachable_daemon_starts_no_local_daemon(self) -> None:
        address = "https://127.0.0.1:%d" % free_port()
        code, stdout, stderr = self.run_client(
            "status", "--remote", address, "--token", TOKEN, "--json"
        )
        self.assertNotEqual(code, 0)
        self.assertIn("did not answer", stderr)
        self.assertIn("No local daemon is started", stderr)
        self.assertIn(address, stderr)
        self.assertNotIn(TOKEN, stdout)
        self.assertNotIn(TOKEN, stderr)
        self.assertEqual(self.local_daemon.requests, [])
        self.assertEqual(self.engine_calls(), [])

    def test_connect_dials_the_remote_daemon_again(self) -> None:
        with environment(self.base_env()):
            daemon = Daemon(Engine(str(self.engine)), self.address, TOKEN)
            first = daemon.connect()
            second = daemon.connect()
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertIsNot(second, first)
        self.assertEqual(self.local_daemon.requests, [])
        self.assertEqual(self.engine_calls(), [])

    def test_same_machine_start_is_unchanged(self) -> None:
        env = self.base_env()
        env.pop("SSL_CERT_FILE")
        code, stdout, stderr = self.run_client("status", "--json", env=env)
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(stdout)["ok"], True)
        self.assertEqual(
            [request["operation"] for request in self.local_daemon.requests],
            ["status"],
        )
        self.assertEqual(self.engine_calls(), [["version", "--json"]])


class RemoteInteractiveTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin_dir = self.home / "bin"
        self.bin_dir.mkdir()
        self.engine = write_engine(self.bin_dir)
        self.engine_log = self.home / "engine.log"
        self.local_daemon = start_daemon(self, self.home / "local-engine-home")
        self.responses = {
            "status": {
                "ok": True,
                "release": {"version": "0.9.0", "state": "open"},
            },
            "tasks": {
                "ok": True,
                "tasks": [{"id": "r-1", "state": "ready", "title": "remote task"}],
            },
            "projects": {"ok": True, "projects": [], "text": ""},
            "say": {"ok": True, "reply": "remote answer"},
            "project-for": {
                "ok": True,
                "project": {"id": "remote-proj", "name": "remote-proj"},
            },
            "use": {
                "ok": True,
                "session": "local",
                "project": {"id": "remote-proj", "name": "remote-proj"},
            },
            "session": {"ok": True, "session": "local", "questions": []},
            "resume": {"ok": True, "kind": "control", "text": "resumed"},
            "command": {"ok": True, "kind": "control", "text": "forwarded"},
        }
        self.server = start_remote(
            self, self.home / "remote", handler=response_handler(self.responses)
        )
        self.address = "https://127.0.0.1:%d" % self.server.port

    def base_env(self, **extra):
        return remote_env(
            {
                "PATH": os.environ.get("PATH", ""),
                "NO_COLOR": "1",
                "TERM": "dumb",
                "FORGEL_HOME": str(self.local_daemon.home),
                "FORGEL_CODE_HOME": str(self.home / "client"),
                "FORGEL_ENGINE": str(self.engine),
                "REMOTE_ENGINE_LOG": str(self.engine_log),
                "SSL_CERT_FILE": str(TRUSTED_CERT),
            },
            **extra,
        )

    def engine_calls(self):
        if not self.engine_log.exists():
            return []
        return [
            json.loads(line)
            for line in self.engine_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def open_remote_view(self, server, size=(100, 40)):
        """A session on a real terminal screen against one remote daemon."""
        view = Screen(*size)
        session = interactive.InteractiveSession(
            Engine(str(self.engine)),
            Session(self.home / "client" / "session.json"),
            view,
            view,
            terminal=Terminal(view, view, size=size),
            place=str(self.home),
            daemon=Daemon(
                Engine(str(self.engine)),
                "https://127.0.0.1:%d" % server.port,
                TOKEN,
            ),
        )
        self.addCleanup(close_session, session)
        return session, view

    def test_readable_engine_version_does_not_decide_the_remote_target(self) -> None:
        out = RecordingOutput()
        with environment(
            self.base_env(REMOTE_ENGINE_VERSION="0.0.1")
        ):
            code = interactive.run(
                engine=Engine(str(self.engine)),
                store=Session(self.home / "client" / "session.json"),
                out=out,
                inp=io.StringIO("hello\n"),
                remote_address=self.address,
                token=TOKEN,
            )
        text = out.getvalue()
        self.assertEqual(code, 0, text)
        self.assertIn("remote answer", text)
        self.assertNotIn("requires engine version", text)
        self.assertIn("say", [request["operation"] for request in self.server.requests])
        self.assertEqual(self.local_daemon.requests, [])
        self.assertEqual(self.engine_calls(), [["version", "--json"]])

    def test_startup_identity_block_shows_the_local_engine_version_or_unavailable(
        self,
    ) -> None:
        cases = [
            ("older", "0.0.1", "Engine 0.0.1"),
            ("missing", None, interactive.ENGINE_VERSION_UNAVAILABLE),
            ("unreadable", "unreadable", interactive.ENGINE_VERSION_UNAVAILABLE),
        ]
        for label, version, expected in cases:
            with self.subTest(label=label):
                screen = TtyScreen(80, 24)
                extra = {}
                if version is not None:
                    extra["REMOTE_ENGINE_VERSION"] = version
                engine_path = (
                    str(self.home / "no-such-engine")
                    if label == "missing"
                    else str(self.engine)
                )

                def paint_only(session) -> int:
                    session.paint()
                    return 0

                with environment(self.base_env(**extra)):
                    with mock.patch.object(
                        interactive.InteractiveSession, "run", paint_only
                    ):
                        code = interactive.run(
                            engine=Engine(engine_path),
                            store=Session(self.home / label / "session.json"),
                            out=screen,
                            inp=screen,
                            remote_address=self.address,
                            token=TOKEN,
                        )
                shown = screen.text()
                self.assertEqual(code, 0, shown)
                for row in interactive.LOGO:
                    self.assertIn(row, shown)
                self.assertIn("Forgel Code %s" % interactive.__version__, shown)
                self.assertIn(expected, shown)
                self.assertNotIn("requires engine version", shown)
                self.assertEqual(self.local_daemon.requests, [])

    def test_missing_or_unreadable_engine_does_not_block_a_remote_target(self) -> None:
        cases = [
            ("missing", None),
            ("unreadable", "unreadable"),
        ]
        for label, version in cases:
            with self.subTest(label=label):
                out = RecordingOutput()
                extra = {}
                if version is not None:
                    extra["REMOTE_ENGINE_VERSION"] = version
                engine_path = (
                    str(self.home / "no-such-engine")
                    if label == "missing"
                    else str(self.engine)
                )
                with environment(self.base_env(**extra)):
                    code = interactive.run(
                        engine=Engine(engine_path),
                        store=Session(self.home / label / "session.json"),
                        out=out,
                        inp=io.StringIO("hello\n"),
                        remote_address=self.address,
                        token=TOKEN,
                    )
                text = out.getvalue()
                self.assertEqual(code, 0, text)
                self.assertIn("remote answer", text)
                self.assertNotIn("requires engine version", text)
                self.assertEqual(self.local_daemon.requests, [])

    def test_remote_streamed_reply_and_question_answer(self) -> None:
        script_path = self.home / "script.json"
        say_log = self.home / "say.log"
        answer_log = self.home / "answer.log"
        script_path.write_text(
            json.dumps(
                [
                    {"text": "I need a decision. "},
                    {
                        "question": {
                            "kind": "question",
                            "id": "q-1",
                            "question": "which database should the service use?",
                            "options": [
                                {"id": "postgres", "label": "Postgres"},
                                {"id": "sqlite", "label": "SQLite"},
                            ],
                        }
                    },
                    {"await_answer": True},
                    {"text": "I have the answer"},
                    {"final": {"ok": True}},
                ]
            ),
            encoding="utf-8",
        )
        server_env = {
            "STREAM_SCRIPT": str(script_path),
            "STREAM_SAY_LOG": str(say_log),
            "STREAM_ANSWER_LOG": str(answer_log),
        }
        server = start_remote(self, self.home / "stream", env=server_env)
        address = "https://127.0.0.1:%d" % server.port
        env = self.base_env()
        out = RecordingOutput()
        with environment(env):
            session = interactive.InteractiveSession(
                Engine(str(self.engine)),
                Session(self.home / "client" / "session.json"),
                out,
                io.StringIO(""),
                size=(80, 40),
                daemon=Daemon(Engine(str(self.engine)), address, TOKEN),
            )
            self.addCleanup(close_session, session)
            session.submit("ask me something")
            deadline = time.monotonic() + 10
            while session.current_question() is None and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertIsNotNone(session.current_question(), out.getvalue())
            self.assertIn("I need a decision.", out.getvalue())
            session.dispatch(Key("down"))
            session.dispatch(Key("enter"))
            self.assertTrue(session.wait_for_idle(20), out.getvalue())
        self.assertIn("I have the answer", out.getvalue())
        self.assertTrue(
            any(record["selected"] == ["sqlite"] for record in self._lines(answer_log))
        )
        self.assertEqual(
            [record["text"] for record in self._lines(say_log)],
            ["ask me something"],
        )
        self.assertEqual(self.local_daemon.requests, [])

    @staticmethod
    def _lines(path: Path):
        if not path.exists():
            return []
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def test_remote_single_multiple_and_typed_question_answers(self) -> None:
        questions_path = self.home / "questions.json"
        answer_log = self.home / "answer.log"
        questions_path.write_text(
            json.dumps(
                [
                    {"id": "q-single", "state": "pending"},
                    {"id": "q-multi", "state": "pending"},
                    {"id": "q-text", "state": "pending"},
                ]
            ),
            encoding="utf-8",
        )
        server = start_remote(
            self,
            self.home / "answers",
            env={
                "STREAM_QUESTIONS": str(questions_path),
                "STREAM_ANSWER_LOG": str(answer_log),
            },
        )
        address = "https://127.0.0.1:%d" % server.port
        out = RecordingOutput()
        with environment(self.base_env()):
            session = interactive.InteractiveSession(
                Engine(str(self.engine)),
                Session(self.home / "client" / "session.json"),
                out,
                io.StringIO(""),
                size=(80, 40),
                daemon=Daemon(Engine(str(self.engine)), address, TOKEN),
            )
            self.addCleanup(close_session, session)
            self.assertTrue(
                session.answer_in_engine({"id": "q-single"}, ["postgres"], "")
            )
            self.assertTrue(
                session.answer_in_engine(
                    {"id": "q-multi"}, ["lint", "unit"], "and smoke"
                )
            )
            self.assertTrue(
                session.answer_in_engine({"id": "q-text"}, [], "typed answer")
            )
        records = self._lines(answer_log)
        self.assertEqual(records[0]["selected"], ["postgres"])
        self.assertEqual(records[1]["selected"], ["lint", "unit"])
        self.assertEqual(records[1]["text"], "and smoke")
        self.assertEqual(records[2]["selected"], [])
        self.assertEqual(records[2]["text"], "typed answer")
        self.assertEqual(
            [request["operation"] for request in server.requests],
            ["answer", "answer", "answer"],
        )
        self.assertEqual(self.local_daemon.requests, [])

    def test_remote_interrupt_slash_command_projects_and_tasks(self) -> None:
        script_path = self.home / "slow.json"
        script_path.write_text(
            json.dumps(
                [{"text": "working..."}, {"sleep": 5.0}, {"text": "late"}]
            ),
            encoding="utf-8",
        )
        server_env = {"STREAM_SCRIPT": str(script_path)}
        server = start_remote(self, self.home / "slow", env=server_env)
        address = "https://127.0.0.1:%d" % server.port
        out = RecordingOutput()
        with environment(self.base_env()):
            session = interactive.InteractiveSession(
                Engine(str(self.engine)),
                Session(self.home / "client" / "session.json"),
                out,
                io.StringIO(""),
                size=(80, 40),
                daemon=Daemon(Engine(str(self.engine)), address, TOKEN),
            )
            self.addCleanup(close_session, session)
            session.submit("work slowly")
            deadline = time.monotonic() + 10
            while (
                not (
                    session.worker is not None
                    and getattr(session.worker, "request_id", None)
                )
                and time.monotonic() < deadline
            ):
                time.sleep(0.02)
            self.assertIsNotNone(
                getattr(session.worker, "request_id", None), out.getvalue()
            )
            session.interrupt()
            self.assertTrue(session.wait_for_idle(10), out.getvalue())
            self.assertTrue(session.forward_command("resume"), out.getvalue())
            payload = session.call("tasks", {"project": "remote-proj"})
            self.assertIsNotNone(payload)
        operations = [request["operation"] for request in server.requests]
        self.assertIn("interrupt", operations)
        self.assertIn("command", operations)
        self.assertIn("tasks", operations)
        self.assertEqual(self.local_daemon.requests, [])

    def test_remote_session_reconnects_after_the_connection_is_lost(self) -> None:
        server = OutageRemoteDaemon(
            self.home / "reconnecting",
            handler=response_handler(self.responses),
        )
        self.addCleanup(server.close)
        address = "https://127.0.0.1:%d" % server.port
        out = RecordingOutput()
        with environment(self.base_env()):
            daemon = Daemon(Engine(str(self.engine)), address, TOKEN)
            session = interactive.InteractiveSession(
                Engine(str(self.engine)),
                Session(self.home / "client" / "session.json"),
                out,
                io.StringIO(""),
                size=(80, 40),
                daemon=daemon,
            )
            self.addCleanup(close_session, session)
            session.submit("hello")
            self.assertTrue(session.wait_for_idle(20), out.getvalue())
            self.assertIn("remote answer", out.getvalue())
            first_client = daemon._client
            self.assertIsNotNone(first_client)

            server.go_down()
            session.submit("while away")
            self.assertTrue(session.wait_for_idle(20), out.getvalue())
            failure_text = out.getvalue()
            self.assertIn("did not answer", failure_text)
            self.assertIn("No local daemon is started", failure_text)
            self.assertIsNone(daemon._client)

            server.come_back()
            session.submit("hello again")
            self.assertTrue(session.wait_for_idle(20), out.getvalue())
            final_text = out.getvalue()
            self.assertGreaterEqual(final_text.count("remote answer"), 2)
            self.assertIsNotNone(daemon._client)
            self.assertIsNot(daemon._client, first_client)
        self.assertEqual(self.local_daemon.requests, [])
        self.assertNotIn(TOKEN, out.getvalue())

    def test_interactive_failure_stays_open_and_repeats_the_statement(self) -> None:
        server = start_remote(
            self,
            self.home / "refusing",
            handler=response_handler(self.responses),
            handshake_error=("unauthorized", "access refused: token %s revoked" % TOKEN),
        )
        address = "https://127.0.0.1:%d" % server.port
        out = RecordingOutput()
        env = self.base_env()
        with environment(env):
            code = interactive.run(
                engine=Engine(str(self.engine)),
                store=Session(self.home / "client" / "session.json"),
                out=out,
                inp=io.StringIO("hello\n"),
                remote_address=address,
                token=TOKEN,
            )
        text = out.getvalue()
        self.assertEqual(code, 0, text)
        self.assertGreaterEqual(text.count("refused access"), 2)
        self.assertNotIn(TOKEN, text)
        self.assertEqual(server.requests, [])
        self.assertEqual(self.local_daemon.requests, [])
        self.assertEqual(self.engine_calls(), [["version", "--json"]])
        client_home = self.home / "client"
        if client_home.exists():
            for path in client_home.rglob("*"):
                if path.is_file():
                    self.assertNotIn(
                        TOKEN, path.read_text(encoding="utf-8", errors="ignore")
                    )

    def test_remote_request_shows_in_flight_and_answer_as_it_arrives(self) -> None:
        script_path = self.home / "inflight.json"
        say_log = self.home / "inflight-say.log"
        script_path.write_text(
            json.dumps(
                [
                    {"text": "the answer is being written "},
                    {"sleep": 0.8},
                    {"text": "and here is the rest"},
                    {"final": {"ok": True}},
                ]
            ),
            encoding="utf-8",
        )
        server = start_remote(
            self,
            self.home / "inflight",
            env={"STREAM_SCRIPT": str(script_path), "STREAM_SAY_LOG": str(say_log)},
        )
        message = "work on the remote request"
        indicator = (
            screen.INDICATOR_MARKER
            + " "
            + interactive._message("indicator_generic", "en")
        )
        with environment(self.base_env()):
            session, view = self.open_remote_view(server)
            session.submit(message)
            self.assertIn(message, view.text())
            self.assertTrue(
                wait_for(lambda: indicator in view.text()), view.text()
            )
            saw_partial_while_running = False
            message_always_shown = True
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                shown = view.text()
                if message not in shown:
                    message_always_shown = False
                if (
                    not saw_partial_while_running
                    and "the answer is being written" in shown
                ):
                    # The answer text is on the screen while the request runs.
                    self.assertTrue(
                        session.active
                        or (
                            session.worker is not None
                            and session.worker.running()
                        ),
                        shown,
                    )
                    self.assertIn(indicator, shown)
                    saw_partial_while_running = True
                if "and here is the rest" in shown:
                    break
                time.sleep(0.01)
            self.assertTrue(message_always_shown, view.text())
            self.assertTrue(saw_partial_while_running, view.text())
            self.assertTrue(session.wait_for_idle(20), view.text())
        shown = view.text()
        self.assertIn(message, shown)
        self.assertIn("the answer is being written", shown)
        self.assertIn("and here is the rest", shown)
        self.assertNotIn(indicator, shown)
        self.assertNotIn("current action:", shown)
        self.assertIsNone(session.composition.indicator)
        self.assertEqual(
            [record["text"] for record in self._lines(say_log)], [message]
        )
        self.assertEqual(self.local_daemon.requests, [])

    def test_remote_failure_removes_the_indicator_and_keeps_the_message(self) -> None:
        script_path = self.home / "failing.json"
        say_log = self.home / "failing-say.log"
        script_path.write_text(
            json.dumps(
                [
                    {"text": "the work starts "},
                    {"sleep": 0.6},
                    {
                        "exit": True,
                        "error": {
                            "code": "operation_failed",
                            "message": "the remote work failed",
                        },
                    },
                ]
            ),
            encoding="utf-8",
        )
        server = start_remote(
            self,
            self.home / "failing",
            env={"STREAM_SCRIPT": str(script_path), "STREAM_SAY_LOG": str(say_log)},
        )
        message = "do the remote work that fails"
        indicator = (
            screen.INDICATOR_MARKER
            + " "
            + interactive._message("indicator_generic", "en")
        )
        with environment(self.base_env()):
            session, view = self.open_remote_view(server)
            session.submit(message)
            self.assertTrue(
                wait_for(lambda: indicator in view.text()), view.text()
            )
            self.assertTrue(session.wait_for_idle(20), view.text())
        shown = view.text()
        self.assertIn(message, shown)
        self.assertIn("the remote work failed", shown)
        self.assertNotIn(indicator, shown)
        self.assertIsNone(session.composition.indicator)
        self.assertEqual(self.local_daemon.requests, [])

    def test_remote_interrupt_removes_the_indicator_and_keeps_the_message(
        self,
    ) -> None:
        script_path = self.home / "interruptible.json"
        say_log = self.home / "interruptible-say.log"
        script_path.write_text(
            json.dumps(
                [
                    {"text": "working..."},
                    {"sleep": 5.0},
                    {"text": "too late"},
                    {"final": {"ok": True}},
                ]
            ),
            encoding="utf-8",
        )
        server = start_remote(
            self,
            self.home / "interruptible",
            env={"STREAM_SCRIPT": str(script_path), "STREAM_SAY_LOG": str(say_log)},
        )
        message = "work slowly on the remote daemon"
        indicator = (
            screen.INDICATOR_MARKER
            + " "
            + interactive._message("indicator_generic", "en")
        )
        with environment(self.base_env()):
            session, view = self.open_remote_view(server)
            session.submit(message)
            self.assertTrue(
                wait_for(lambda: indicator in view.text()), view.text()
            )
            self.assertTrue(
                wait_for(lambda: "working..." in view.text()), view.text()
            )
            session.interrupt()
            self.assertTrue(session.wait_for_idle(10), view.text())
        shown = view.text()
        self.assertIn(message, shown)
        self.assertNotIn("too late", shown)
        self.assertNotIn(indicator, shown)
        self.assertIsNone(session.composition.indicator)
        self.assertEqual(self.local_daemon.requests, [])

    def test_remote_request_question_shows_options_and_typed_form(self) -> None:
        script_path = self.home / "multi-question.json"
        answer_log = self.home / "multi-question-answers.log"
        script_path.write_text(
            json.dumps(
                [
                    {"text": "I need a decision. "},
                    {
                        "question": {
                            "kind": "question",
                            "id": "q-checks",
                            "question": "which checks should run?",
                            "multiple": True,
                            "options": [
                                {"id": "lint", "label": "Lint"},
                                {"id": "unit", "label": "Unit"},
                            ],
                        }
                    },
                    {"await_answer": True},
                    {"text": "I have the checks"},
                    {"final": {"ok": True}},
                ]
            ),
            encoding="utf-8",
        )
        server = start_remote(
            self,
            self.home / "multi-question",
            env={
                "STREAM_SCRIPT": str(script_path),
                "STREAM_ANSWER_LOG": str(answer_log),
            },
        )
        with environment(self.base_env()):
            session, view = self.open_remote_view(server)
            session.submit("ask me which checks to run")
            self.assertTrue(
                wait_for(lambda: session.current_question() is not None),
                view.text(),
            )
            shown = view.text()
            self.assertIn("I need a decision.", shown)
            self.assertIn("which checks should run?", shown)
            self.assertIn("Lint", shown)
            self.assertIn("Unit", shown)
            self.assertIn(interactive._message("question_multiple", "en"), shown)
            self.assertIn(
                interactive._message("question_free_empty", "en"), shown
            )
            self.assertIsNotNone(session.worker)
            self.assertTrue(session.worker.running(), shown)
            session.dispatch(Key("tab"))
            session.dispatch(Key("down"))
            session.dispatch(Key("tab"))
            for character in "and smoke":
                session.dispatch(Key("char", character))
            session.dispatch(Key("enter"))
            self.assertTrue(session.wait_for_idle(20), view.text())
        shown = view.text()
        self.assertIn("I have the checks", shown)
        self.assertIsNone(session.composition.question)
        self.assertIsNone(session.current_question())
        self.assertNotIn(
            interactive._message("question_free_empty", "en"),
            "\n".join(view.visible_rows()),
        )
        self.assertEqual(
            self._lines(answer_log),
            [
                {
                    "question": "q-checks",
                    "selected": ["lint", "unit"],
                    "text": "and smoke",
                }
            ],
        )
        self.assertEqual(self.local_daemon.requests, [])

    def test_remote_prompt_questions_are_shown_and_answered_for_each_kind(
        self,
    ) -> None:
        questions_path = self.home / "kept-questions.json"
        answer_log = self.home / "kept-answers.log"
        server = start_remote(
            self,
            self.home / "kept",
            env={
                "STREAM_QUESTIONS": str(questions_path),
                "STREAM_ANSWER_LOG": str(answer_log),
            },
        )
        questions_path.write_text(
            json.dumps(
                [
                    {
                        "id": "q-single",
                        "state": "pending",
                        "question": "which database should the service use?",
                        "options": [
                            {
                                "id": "postgres",
                                "label": "Postgres",
                                "description": "the managed instance",
                            },
                            {"id": "sqlite", "label": "SQLite"},
                        ],
                    },
                    {
                        "id": "q-multi",
                        "state": "pending",
                        "question": "which checks should run?",
                        "multiple": True,
                        "options": [
                            {"id": "lint", "label": "Lint"},
                            {"id": "unit", "label": "Unit"},
                        ],
                    },
                    {
                        "id": "q-text",
                        "state": "pending",
                        "question": "what should the service be called?",
                    },
                ]
            ),
            encoding="utf-8",
        )
        with environment(self.base_env()):
            session, view = self.open_remote_view(server, size=(110, 44))
            session.refresh()
            session.paint()
            shown = view.text()
            self.assertIn("which database should the service use?", shown)
            self.assertIn("Postgres", shown)
            self.assertIn("the managed instance", shown)
            self.assertIn("which checks should run?", shown)
            self.assertIn("what should the service be called?", shown)
            self.assertIn(
                interactive._message("question_free_empty", "en"), shown
            )
            self.assertIn(interactive._message("state_answering", "en") % 3, shown)
            self.assertFalse(
                session.worker is not None and session.worker.running(),
                "the question was only shown while a request was running",
            )

            # The single answer takes the second offered option.
            session.dispatch(Key("down"))
            session.dispatch(Key("enter"))
            self.assertEqual(
                self._lines(answer_log)[0],
                {"question": "q-single", "selected": ["sqlite"], "text": ""},
            )
            self.assertEqual(
                session.current_question().get("id"), "q-multi"
            )

            # The several-choice answer ticks two options and adds typed words.
            session.dispatch(Key("tab"))
            session.dispatch(Key("down"))
            session.dispatch(Key("tab"))
            for character in "and smoke":
                session.dispatch(Key("char", character))
            session.dispatch(Key("enter"))
            self.assertEqual(
                self._lines(answer_log)[1],
                {
                    "question": "q-multi",
                    "selected": ["lint", "unit"],
                    "text": "and smoke",
                },
            )
            self.assertEqual(
                session.current_question().get("id"), "q-text"
            )

            # The typed answer answers the last question on its own.
            for character in "payments":
                session.dispatch(Key("char", character))
            session.dispatch(Key("enter"))
            self.assertEqual(
                self._lines(answer_log)[2],
                {"question": "q-text", "selected": [], "text": "payments"},
            )
        self.assertTrue(session.pending_questions() == [])
        self.assertIsNone(session.current_question())
        self.assertIsNone(session.composition.question)
        self.assertNotIn(
            interactive._message("question_free_empty", "en"),
            "\n".join(view.visible_rows()),
        )
        self.assertEqual(
            [
                request["params"].get("question_id")
                for request in server.requests
                if request["operation"] == "answer"
            ],
            ["q-single", "q-multi", "q-text"],
        )
        self.assertEqual(self.local_daemon.requests, [])


if __name__ == "__main__":
    unittest.main()
