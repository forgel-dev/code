"""Exercise the recorded daemon contract behind the client's requests.

The stand-in daemon speaks the published daemon API contract: operations carry
only their documented parameters, the active project as the ``project``
parameter for the operations that declare it, an unsupported parameter is
refused, a structured failure stays a failure, and an unknown operation is a
structured signal. These tests run the client against that daemon and check the
requests it sends.
"""

from __future__ import annotations

import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STUB = Path(__file__).resolve().parent / "stub_engine.py"
sys.path.insert(0, str(ROOT))

from forgel_code.daemon import Daemon  # noqa: E402
from forgel_code.engine import Engine, EngineError  # noqa: E402
from tests.fake_daemon import start_daemon  # noqa: E402

# Every command that acts on the selected project from R1. ``task`` also needs
# a task listing, which the canned output supplies.
PROJECT_CASES = [
    (("say", "add a login screen"), None),
    (("status",), None),
    (("tasks",), None),
    (("task", "t-1"), {"ok": True, "tasks": [{"id": "t-1", "state": "ready"}]}),
    (("accept", "t-1"), None),
    (("rework", "t-1", "the button is dead"), None),
    (("plan", "ship v1"), None),
    (("session",), None),
]

# The commands that act on the installation rather than on a project: the
# daemon declares no project parameter for them, so the client sends none.
INSTALLATION_CASES = [
    (("resume",), None),
    (("pause",), None),
    (("history",), None),
    (("projects",), None),
]


class StubContractTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.log = self.home / "argv.log"
        self.daemon = start_daemon(self, self.home / "engine-home")

        self.env = dict(os.environ)
        for name in (
            "FORGEL_STUB_STDOUT",
            "FORGEL_STUB_EXIT",
            "FORGEL_STUB_SLEEP",
            "FORGEL_CODE_TIMEOUT",
            "FORGEL_ENGINE",
        ):
            self.env.pop(name, None)
        self.session_path = self.home / "session" / "session.json"
        self.env["FORGEL_CODE_HOME"] = str(self.home / "session")
        self.env["FORGEL_HOME"] = str(self.daemon.home)
        self.launcher = self._write_launcher()
        self.env["FORGEL_ENGINE"] = str(self.launcher)
        self.env["FORGEL_STUB_LOG"] = str(self.log)
        self.daemon.env = self.env

    def _write_launcher(self) -> Path:
        launcher = self.home / "forgel"
        launcher.write_text(
            "#!/bin/sh\nexec %s %s \"$@\"\n"
            % (shlex.quote(sys.executable), shlex.quote(str(STUB))),
            encoding="utf-8",
        )
        launcher.chmod(
            launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        )
        return launcher

    def run_client(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "forgel_code", *args],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=self.env,
        )

    def select_project(self, key: str) -> None:
        """Record a selected project the way ``forgel-code use`` does."""
        from forgel_code.session import Session

        Session(self.session_path).save_project(key)

    def recorded_requests(self):
        return list(self.daemon.requests)

    def test_the_selected_key_reaches_every_scoped_command(self) -> None:
        self.select_project("acme")
        for args, canned in PROJECT_CASES:
            with self.subTest(command=args[0]):
                self.daemon.requests.clear()
                if canned is None:
                    self.env.pop("FORGEL_STUB_STDOUT", None)
                else:
                    self.env["FORGEL_STUB_STDOUT"] = json.dumps(canned)
                completed = self.run_client(*args)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                request = self.recorded_requests()[-1]
                self.assertEqual(request["params"].get("project"), "acme", request)

    def test_no_default_project_key_is_sent_without_use(self) -> None:
        for args, canned in PROJECT_CASES + INSTALLATION_CASES:
            with self.subTest(command=args[0]):
                self.daemon.requests.clear()
                if canned is None:
                    self.env.pop("FORGEL_STUB_STDOUT", None)
                else:
                    self.env["FORGEL_STUB_STDOUT"] = json.dumps(canned)
                self.run_client(*args)
                params = self.recorded_requests()[-1]["params"]
                self.assertNotIn("project", params)
                self.assertNotIn("local", json.dumps(params))

    def test_an_installation_command_reaches_the_engine_without_a_project(
        self,
    ) -> None:
        self.select_project("acme")
        for args, _canned in INSTALLATION_CASES:
            with self.subTest(command=args[0]):
                self.daemon.requests.clear()
                self.env.pop("FORGEL_STUB_STDOUT", None)
                completed = self.run_client(*args)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                request = self.recorded_requests()[-1]
                self.assertEqual(request["operation"], args[0])
                self.assertEqual(request["params"], {})

    def test_the_stand_in_refuses_a_project_key_a_command_does_not_declare(
        self,
    ) -> None:
        os.environ["FORGEL_HOME"] = str(self.daemon.home)
        daemon = Daemon(Engine(str(self.launcher)))
        with self.assertRaises(EngineError) as caught:
            daemon.call("pause", {"project": "acme"})

        self.assertEqual(caught.exception.code, "invalid_params")
        self.assertIn("project", caught.exception.message)

    def test_ok_false_with_exit_zero_is_a_failure(self) -> None:
        self.env["FORGEL_STUB_STDOUT"] = json.dumps(
            {
                "ok": False,
                "error": {"code": "task_closed", "message": "already closed"},
            }
        )
        completed = self.run_client("status", "--json")

        self.assertNotEqual(completed.returncode, 0)
        payload = json.loads(completed.stdout)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["engine_error"]["code"], "task_closed")

    def test_the_version_report_is_the_recorded_permitted_form(self) -> None:
        completed = subprocess.run(
            [str(self.launcher), "version", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=self.env,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(
            payload["version"],
            self.env.get("FORGEL_STUB_VERSION", "0.1.0"),
        )
        # No second location for the version is asserted.
        self.assertNotIn("engine", payload)

    def test_unsupported_command_is_a_structured_signal(self) -> None:
        os.environ["FORGEL_HOME"] = str(self.daemon.home)
        daemon = Daemon(Engine(str(self.launcher)))
        with self.assertRaises(EngineError) as caught:
            daemon.call("no-such-command")

        self.assertEqual(caught.exception.code, "unsupported_operation")


if __name__ == "__main__":
    unittest.main()
