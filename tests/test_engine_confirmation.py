"""The client confirms a supported engine before it does engine-backed work.

Every scenario runs the client as a separate process against a real child
process: either a path that exists nowhere, or the deterministic engine stub
(``tests/stub_engine.py``) started through a launcher script, exactly as the
client starts the real ``forgel`` executable. The stub reports the engine
version from ``FORGEL_STUB_VERSION`` and records the argv it received, so a
scenario can see both the message the reader gets and whether the requested
work was attempted at all.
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

from forgel_code import MIN_ENGINE_VERSION  # noqa: E402


class ConfirmationCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.log = self.home / "argv.log"
        self.env = dict(os.environ)
        for name in ("FORGEL_ENGINE", "FORGEL_CODE_TIMEOUT", "FORGEL_STUB_VERSION"):
            self.env.pop(name, None)
        self.env["FORGEL_CODE_HOME"] = str(self.home / "session")
        self.env["FORGEL_STUB_LOG"] = str(self.log)

    def engine_at(self, version: str) -> None:
        """Point the client at the stub reporting ``version``."""
        self.env["FORGEL_ENGINE"] = str(self._launcher())
        self.env["FORGEL_STUB_VERSION"] = version

    def engine_without_version(self) -> None:
        """Point the client at an engine that answers but names no version."""
        answer = json.dumps({"ok": True, "engine": {"name": "forgel"}})
        binary = self.home / "forgel"
        binary.write_text("#!/bin/sh\nprintf '%s\\n'\n" % answer, encoding="utf-8")
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
        self.env["FORGEL_ENGINE"] = str(binary)

    def engine_missing(self) -> None:
        self.env["FORGEL_ENGINE"] = str(self.home / "no-such-forgel")
        self.env["PATH"] = str(self.home)

    def _launcher(self) -> Path:
        launcher = self.home / "forgel"
        launcher.write_text(
            '#!/bin/sh\nexec %s %s "$@"\n'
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

    def recorded_argv(self):
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def version_report(self) -> dict:
        completed = self.run_client("--version", "--json")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)


class MissingEngineTest(ConfirmationCase):
    """No engine at all is reported actionably, never as a bare not-found."""

    def test_the_message_names_the_minimum_and_the_install(self) -> None:
        self.engine_missing()
        completed = self.run_client("status")

        self.assertNotEqual(completed.returncode, 0)
        self.assertIn(MIN_ENGINE_VERSION, completed.stderr)
        self.assertIn("could not be started", completed.stderr)
        self.assertIn("install.sh", completed.stderr)

    def test_the_minimum_is_the_one_the_version_answer_declares(self) -> None:
        self.engine_missing()
        completed = self.run_client("status")

        self.assertIn(self.version_report()["minimum_engine_version"], completed.stderr)


class OutdatedEngineTest(ConfirmationCase):
    """An engine below the declared minimum is refused before any work."""

    def test_the_message_names_both_versions_and_no_work_runs(self) -> None:
        self.engine_at("0.0.1")
        completed = self.run_client("status")

        self.assertNotEqual(completed.returncode, 0)
        self.assertIn(MIN_ENGINE_VERSION, completed.stderr)
        self.assertIn("0.0.1", completed.stderr)
        self.assertIn("install.sh", completed.stderr)
        # Only the confirmation ran; the requested work never reached the engine.
        self.assertEqual(self.recorded_argv(), [["version", "--json"]])

    def test_the_json_failure_carries_the_same_message(self) -> None:
        self.engine_at("0.0.1")
        completed = self.run_client("status", "--json")

        self.assertNotEqual(completed.returncode, 0)
        payload = json.loads(completed.stdout)
        self.assertFalse(payload["ok"])
        self.assertIn(MIN_ENGINE_VERSION, payload["error"])
        self.assertIn("0.0.1", payload["error"])


class UnconfirmedEngineTest(ConfirmationCase):
    """An engine that names no usable version is refused actionably."""

    def test_the_message_names_the_declared_minimum(self) -> None:
        self.engine_without_version()
        completed = self.run_client("status")

        self.assertNotEqual(completed.returncode, 0)
        self.assertIn(MIN_ENGINE_VERSION, completed.stderr)
        self.assertIn("could not confirm", completed.stderr)


if __name__ == "__main__":
    unittest.main()
