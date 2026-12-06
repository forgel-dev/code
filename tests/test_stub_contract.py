"""Exercise the deterministic engine stub from the dependency contract.

The stub (``tests/stub_engine.py``) is the authoritative fake for the engine's
``forgel <command> --json`` protocol: one JSON object on stdout, the active
project as ``--project <key>`` for the commands that declare it, a usage error
for an option a command does not declare, ``ok: false`` for failures and exit
code 2 plus ``code: unsupported_command`` for an unsupported command. These
tests run it as a child process, exactly as the client does, and never import
it.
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

# Every command that acts on the selected project from R1, with the client argv
# that reaches the engine. ``task`` also needs a task listing, which the canned
# output supplies.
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
# engine declares no project key for them, so the client sends none.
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
        self.launcher = self._write_launcher()
        self.env["FORGEL_ENGINE"] = str(self.launcher)
        self.env["FORGEL_STUB_LOG"] = str(self.log)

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

    def recorded_argv(self):
        lines = self.log.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def test_the_selected_key_reaches_every_scoped_command(self) -> None:
        self.select_project("acme")
        for args, canned in PROJECT_CASES:
            with self.subTest(command=args[0]):
                self.log.unlink(missing_ok=True)
                if canned is None:
                    self.env.pop("FORGEL_STUB_STDOUT", None)
                else:
                    self.env["FORGEL_STUB_STDOUT"] = json.dumps(canned)
                completed = self.run_client(*args)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                argv = self.recorded_argv()[-1]
                index = argv.index("--project")
                self.assertEqual(argv[index + 1], "acme", argv)

    def test_no_default_project_key_is_sent_without_use(self) -> None:
        for args, canned in PROJECT_CASES + INSTALLATION_CASES:
            with self.subTest(command=args[0]):
                self.log.unlink(missing_ok=True)
                if canned is None:
                    self.env.pop("FORGEL_STUB_STDOUT", None)
                else:
                    self.env["FORGEL_STUB_STDOUT"] = json.dumps(canned)
                self.run_client(*args)
                argv = self.recorded_argv()[-1]
                self.assertNotIn("--project", argv)
                self.assertNotIn("local", argv)

    def test_an_installation_command_reaches_the_engine_without_a_project(
        self,
    ) -> None:
        # A selected project changes nothing for a command that takes no
        # project key: the engine accepts it, and none is sent.
        self.select_project("acme")
        for args, _canned in INSTALLATION_CASES:
            with self.subTest(command=args[0]):
                self.log.unlink(missing_ok=True)
                self.env.pop("FORGEL_STUB_STDOUT", None)
                completed = self.run_client(*args)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertEqual(
                    self.recorded_argv()[-1], list(args) + ["--json"]
                )

    def test_the_stand_in_refuses_a_project_key_a_command_does_not_declare(
        self,
    ) -> None:
        completed = subprocess.run(
            [str(self.launcher), "resume", "--project", "acme", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=self.env,
        )

        self.assertEqual(completed.returncode, 2)
        self.assertIn("unrecognized arguments", completed.stderr)
        self.assertEqual(completed.stdout.strip(), "")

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
        completed = subprocess.run(
            [str(self.launcher), "no-such-command", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=self.env,
        )

        self.assertEqual(completed.returncode, 2)
        payload = json.loads(completed.stdout)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["code"], "unsupported_command")


if __name__ == "__main__":
    unittest.main()
