"""The client confirms a supported engine before it does engine-backed work.

Every scenario runs the client as a separate process against a real child
process: either a path that exists nowhere, or a deterministic engine that
answers the form the recorded engine contract permits. The engine reports its
version in the top-level ``version`` field of its JSON answer and records the
argv it received, so a scenario can see both the message the reader gets and
whether the requested work was attempted at all.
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

from tests.fake_daemon import start_daemon  # noqa: E402

from forgel_code import MIN_ENGINE_VERSION  # noqa: E402
from forgel_code.compat import (  # noqa: E402
    numeric_version,
    reported_version,
    supported,
    version_key,
)


class ConfirmationCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.log = self.home / "argv.log"
        self.daemon = start_daemon(self, self.home / "engine-home")
        self.env = dict(os.environ)
        for name in ("FORGEL_ENGINE", "FORGEL_CODE_TIMEOUT", "FORGEL_STUB_VERSION"):
            self.env.pop(name, None)
        self.env["FORGEL_CODE_HOME"] = str(self.home / "session")
        self.env["FORGEL_HOME"] = str(self.daemon.home)
        self.env["FORGEL_STUB_LOG"] = str(self.log)

    def engine_at(self, version: str) -> None:
        """Point the client at the stub reporting ``version``."""
        self.env["FORGEL_ENGINE"] = str(self._launcher())
        self.env["FORGEL_STUB_VERSION"] = version

    def engine_answering(self, answer: str) -> None:
        """Point the client at an engine whose version answer is ``answer``.

        The engine records the argv it received and answers every other command
        successfully, so a scenario sees whether the requested work ran.
        """
        script = self.home / "reporting_engine.py"
        script.write_text(
            "import json\n"
            "import os\n"
            "import sys\n"
            "record = os.environ.get('FORGEL_STUB_LOG')\n"
            "if record:\n"
            "    with open(record, 'a', encoding='utf-8') as handle:\n"
            "        handle.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "if sys.argv[1:2] == ['version']:\n"
            "    sys.stdout.write(%r)\n"
            "    sys.stdout.flush()\n"
            "    raise SystemExit(0)\n"
            "print(json.dumps({'ok': True, 'command': sys.argv[1]}))\n"
            % answer,
            encoding="utf-8",
        )
        launcher = self.home / "forgel"
        launcher.write_text(
            "#!/bin/sh\nexec %s %s \"$@\"\n"
            % (shlex.quote(sys.executable), shlex.quote(str(script))),
            encoding="utf-8",
        )
        launcher.chmod(
            launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        )
        self.env["FORGEL_ENGINE"] = str(launcher)

    def engine_without_version(self) -> None:
        """Point the client at an engine that answers but names no version."""
        self.engine_answering(
            json.dumps(
                {"ok": True, "kind": "version", "text": "", "error": "", "version": ""}
            )
            + "\n"
        )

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

    def declared_minimum(self) -> str:
        """The engine floor the client's own version report names."""
        completed = self.run_client("--version")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        marker = "minimum supported engine version: "
        for line in completed.stdout.splitlines():
            if line.startswith(marker):
                return line[len(marker):].strip()
        self.fail("the version report names no minimum: %r" % completed.stdout)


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

        self.assertIn(self.declared_minimum(), completed.stderr)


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
        self.assertIn("install.sh", payload["error"])


class UnconfirmedEngineTest(ConfirmationCase):
    """An engine that names no usable version is refused actionably."""

    def test_the_message_names_the_declared_minimum(self) -> None:
        self.engine_without_version()
        completed = self.run_client("status")

        self.assertNotEqual(completed.returncode, 0)
        self.assertIn(MIN_ENGINE_VERSION, completed.stderr)
        self.assertIn("could not confirm", completed.stderr)
        self.assertIn("install.sh", completed.stderr)


class PermittedReportFormTest(ConfirmationCase):
    """Every permitted form of the version report is accepted at startup."""

    def assert_accepted(self, answer: str) -> None:
        self.engine_answering(answer)
        self.daemon.requests.clear()
        completed = self.run_client("status")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        # The confirmation ran on the engine interface and the requested work
        # reached the daemon through its published API.
        self.assertEqual(self.recorded_argv(), [["version", "--json"]])
        self.assertEqual(
            [request["operation"] for request in self.daemon.requests],
            ["status"],
        )

    def test_the_guaranteed_report_is_accepted(self) -> None:
        self.assert_accepted(
            json.dumps(
                {
                    "ok": True,
                    "kind": "version",
                    "text": "0.1.0",
                    "error": "",
                    "version": "0.1.0",
                }
            )
            + "\n"
        )

    def test_a_leading_version_marker_changes_nothing(self) -> None:
        self.assert_accepted(
            json.dumps({"ok": True, "version": "v0.1.0"}) + "\n"
        )

    def test_trailing_zero_components_change_nothing(self) -> None:
        for version in ("0.1", "0.1.0.0"):
            with self.subTest(version=version):
                if self.log.exists():
                    self.log.unlink()
                self.assert_accepted(
                    json.dumps({"ok": True, "version": version}) + "\n"
                )

    def test_an_internal_prerelease_above_the_minimum_is_accepted(self) -> None:
        self.assert_accepted(
            json.dumps({"ok": True, "version": "0.2.0-alpha.1"}) + "\n"
        )

    def test_a_report_among_other_lines_is_accepted(self) -> None:
        self.assert_accepted(
            "engine starting\n"
            + json.dumps({"ok": True, "version": "0.1.0"})
            + "\nengine ready\n"
        )


class UnreadableReportTest(ConfirmationCase):
    """An answer the client cannot read is refused actionably."""

    def assert_refused(self, completed: subprocess.CompletedProcess) -> None:
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn(MIN_ENGINE_VERSION, completed.stderr)
        self.assertIn("could not read the engine's version answer", completed.stderr)
        self.assertIn("install.sh", completed.stderr)
        # Only the confirmation ran; the requested work never reached the engine.
        self.assertEqual(self.recorded_argv(), [["version", "--json"]])

    def test_the_human_answer_names_the_minimum_and_the_upgrade(self) -> None:
        self.engine_answering("the engine is not ready\n")
        self.assert_refused(self.run_client("status"))

    def test_the_json_answer_carries_the_same_message(self) -> None:
        self.engine_answering("the engine is not ready\n")
        completed = self.run_client("status", "--json")

        self.assert_refused(completed)
        payload = json.loads(completed.stdout)
        self.assertFalse(payload["ok"])
        self.assertIn(MIN_ENGINE_VERSION, payload["error"])
        self.assertIn("install.sh", payload["error"])


class UnusableVersionTest(ConfirmationCase):
    """An answer that carries no usable version is refused actionably."""

    def assert_refused(self, answer: str) -> dict:
        self.engine_answering(json.dumps(answer) + "\n")
        completed = self.run_client("status", "--json")

        self.assertNotEqual(completed.returncode, 0)
        self.assertIn(MIN_ENGINE_VERSION, completed.stderr)
        self.assertIn("could not confirm", completed.stderr)
        self.assertIn(answer.get("version", ""), completed.stderr)
        self.assertIn("install.sh", completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertFalse(payload["ok"])
        return payload

    def test_a_non_numeric_version_is_refused(self) -> None:
        payload = self.assert_refused({"ok": True, "version": "banana"})
        self.assertIn("banana", payload["error"])
        self.assertIn(MIN_ENGINE_VERSION, payload["error"])
        self.assertIn("install.sh", payload["error"])

    def test_a_prerelease_below_the_minimum_is_refused(self) -> None:
        self.engine_answering(
            json.dumps({"ok": True, "version": "0.1.0rc1"}) + "\n"
        )
        completed = self.run_client("status", "--json")

        self.assertNotEqual(completed.returncode, 0)
        self.assertIn(MIN_ENGINE_VERSION, completed.stderr)
        self.assertIn("but the engine reports", completed.stderr)
        self.assertIn("0.1.0rc1", completed.stderr)
        self.assertIn("install.sh", completed.stderr)

    def test_an_answer_without_a_version_is_refused(self) -> None:
        self.engine_without_version()
        completed = self.run_client("status", "--json")

        self.assertNotEqual(completed.returncode, 0)
        self.assertIn(MIN_ENGINE_VERSION, completed.stderr)
        self.assertIn("could not confirm", completed.stderr)
        self.assertIn("install.sh", completed.stderr)


class EngineReportReaderTest(unittest.TestCase):
    """The version is read only from the recorded report form."""

    def test_the_top_level_version_is_the_reported_one(self) -> None:
        self.assertEqual(
            reported_version({"ok": True, "version": "0.1.0"}), "0.1.0"
        )

    def test_a_version_nested_in_another_object_is_not_permitted(self) -> None:
        self.assertIsNone(
            reported_version({"ok": True, "engine": {"version": "0.1.0"}})
        )

    def test_a_refusal_reports_no_version(self) -> None:
        self.assertIsNone(reported_version({"ok": False, "version": "0.1.0"}))

    def test_only_permitted_versions_are_ordered(self) -> None:
        self.assertEqual(numeric_version("v0.1.0.0"), (0, 1))
        self.assertEqual(numeric_version("0.1"), (0, 1))
        self.assertIsNone(numeric_version("0.1.0rc1"))
        self.assertIsNone(numeric_version("banana"))
        self.assertIsNone(numeric_version(None))


class PreReleaseOrderingTest(unittest.TestCase):
    """An internal pre-release is ordered below its final, stage by stage."""

    def test_the_stages_order_alpha_beta_rc_final(self) -> None:
        ordered = [
            "1.2.3-alpha.9",
            "1.2.3-beta.1",
            "1.2.3-rc.1",
            "1.2.3",
        ]
        self.assertEqual(sorted(ordered, key=version_key), ordered)

    def test_prerelease_numbers_order_numerically(self) -> None:
        self.assertLess(
            version_key("1.2.3-alpha.2"), version_key("1.2.3-alpha.10")
        )

    def test_the_pep_440_spellings_are_the_same_versions(self) -> None:
        self.assertEqual(version_key("1.2.3a4"), version_key("1.2.3-alpha.4"))
        self.assertEqual(version_key("1.2.3b2"), version_key("1.2.3-beta.2"))
        self.assertEqual(version_key("1.2.3rc1"), version_key("1.2.3-rc.1"))

    def test_a_prerelease_below_the_minimum_is_not_supported(self) -> None:
        self.assertFalse(supported("0.1.0rc1"))
        self.assertTrue(supported("0.2.0-alpha.1"))
        self.assertTrue(supported("0.5.0-alpha.4"))
        self.assertIsNone(version_key("banana"))


class MissingEngineJsonTest(ConfirmationCase):
    """No engine is actionably reported in the machine-readable answer too."""

    def test_the_json_answer_names_the_minimum_and_the_install(self) -> None:
        self.engine_missing()
        completed = self.run_client("status", "--json")

        self.assertNotEqual(completed.returncode, 0)
        payload = json.loads(completed.stdout)
        self.assertFalse(payload["ok"])
        self.assertIn(MIN_ENGINE_VERSION, payload["error"])
        self.assertIn("could not be started", payload["error"])
        self.assertIn("install.sh", payload["error"])
        self.assertFalse(payload["error"].strip().startswith("engine "))


if __name__ == "__main__":
    unittest.main()
