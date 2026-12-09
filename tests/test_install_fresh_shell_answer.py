"""The fresh-login-shell verdict is the answer of the shell the installer started.

Each scenario runs the real ``install.sh`` against the local source with a real
login shell process: one that answers only several seconds after it starts, one
that never answers, and ones that answer with their own failure. The installer
must wait for the shell it started, take the verdict from that answer, record
what the fresh session resolved on the passing and on the failing path, say that
a shell that reached the bound did not answer, and state success only when the
check passed.
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.test_install import (  # noqa: E402  (path set up above)
    CHECK_PREFIX,
    INSTALL_SH,
    _Installation,
    _marker_count,
    _process_exists,
    _run,
    _shell_quote,
)

# How long the slow shell takes before it answers: several seconds, so a check
# that gave up after a short fixed interval could never see this answer.
SLOW_ANSWER_SECONDS = 4

# The bound a scenario configures when the check has to end quickly. It is well
# below the delay of the slow shell on purpose: the scenarios keep the two
# apart, so one run proves the installer waits and another proves it is bounded.
SHORT_LIMIT = "1"

# The statement only a run whose check passed may print.
SUCCESS_STATEMENT = "Forgel Code is installed."

# The two ways the installer reports what the fresh session resolved: the
# location the shell named, or the plain statement that it found nothing.
FOUND_TEMPLATE = "the fresh login shell resolved forgel-code to: %s"
NOT_FOUND_STATEMENT = "the fresh login shell did not find forgel-code on its PATH"


def _answering_shell(
    directory: Path,
    resolved: Optional[Path],
    status: int = 0,
    delay: int = 0,
    pid_file: Optional[Path] = None,
) -> Path:
    """A handled shell name whose login session answers as told.

    It waits ``delay`` seconds before it answers, then prints the report the
    check reads and exits with ``status``. ``resolved`` is the location it
    reports having found, or ``None`` for a shell that reports finding nothing.
    """
    directory.mkdir(parents=True, exist_ok=True)
    stub = directory / "bash"
    body = "#!/bin/sh\n"
    if pid_file is not None:
        body += "echo $$ > " + _shell_quote(pid_file) + "\n"
    if delay:
        body += "sleep %d\n" % delay
    body += "printf 'forgel-fresh-path=%s\\n' '/usr/bin:/bin'\n"
    reported = _shell_quote(resolved) if resolved is not None else "''"
    body += "printf 'forgel-fresh-resolved=%s\\n' " + reported + "\n"
    body += "exit %d\n" % status
    stub.write_text(body, encoding="utf-8")
    stub.chmod(0o755)
    return stub


def _sleeping_shell(directory: Path, pid_file: Path) -> Path:
    """A handled shell name whose login session never answers.

    It records its own pid before it goes quiet, so the test can prove the
    installer ended it at the bound instead of waiting on it.
    """
    directory.mkdir(parents=True, exist_ok=True)
    stub = directory / "bash"
    stub.write_text(
        "#!/bin/sh\n"
        "echo $$ > " + _shell_quote(pid_file) + "\n"
        "exec sleep 300\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return stub


class FreshShellAnswerTest(unittest.TestCase):
    """One verdict per run, taken from the answer of the shell that gave it."""

    def setUp(self) -> None:
        self.installation = _Installation()
        self.addCleanup(self.installation.remove)
        self.base = self.installation.base
        self.home = self.installation.home
        self.prefix = self.installation.prefix
        self.profile = self.installation.profile
        self.launcher = self.installation.launcher
        self.tmp = self.base / "tmp"
        self.tmp.mkdir()
        self.env = dict(self.installation.env)
        self.env["TMPDIR"] = str(self.tmp)

    def install(self, **extra) -> "object":
        env = dict(self.env)
        env.update({name: str(value) for name, value in extra.items()})
        return _run(["sh", str(INSTALL_SH), "--client-only"], self.base, env)

    def check_entries(self):
        """Every temporary entry the bounded check left under the test's TMPDIR."""
        return sorted(
            path.name
            for path in self.tmp.iterdir()
            if path.name.startswith(CHECK_PREFIX)
        )

    def test_a_slow_answer_is_waited_for_and_passes_on_its_own_answer(self) -> None:
        """A shell that answers after several seconds is judged by what it said."""
        stub = _answering_shell(
            self.base / "stubs", self.launcher, delay=SLOW_ANSWER_SECONDS
        )

        started = time.monotonic()
        result = self.install(SHELL=stub)
        elapsed = time.monotonic() - started

        self.assertEqual(
            result.returncode,
            0,
            "install.sh failed a shell that answered inside its bound:\n%s\n%s"
            % (result.stdout, result.stderr),
        )
        self.assertGreaterEqual(
            elapsed,
            SLOW_ANSWER_SECONDS,
            "the installer returned before the shell it started answered",
        )
        self.assertIn(
            "Fresh login shell check: command -v forgel-code -> %s" % self.launcher,
            result.stdout,
            "the installer did not report the location the fresh session resolved:\n%s"
            % result.stdout,
        )
        self.assertNotIn(
            "did not answer",
            result.stderr,
            "a shell that answered inside the bound was reported as a timeout:\n%s"
            % result.stderr,
        )
        self.assertNotIn("stopped after", result.stderr)
        self.assertIn(
            SUCCESS_STATEMENT,
            result.stdout,
            "the run of a passing check did not state the installation succeeded:\n%s"
            % result.stdout,
        )
        # The installation itself is unchanged: the client is where it always
        # was and the configuration change appears exactly once.
        self.assertTrue(self.launcher.is_file(), "no launcher at %s" % self.launcher)
        self.assertEqual(self.launcher, self.installation.bin_dir / "forgel-code")
        self.assertEqual(_marker_count(self.profile), 1)
        self.assertEqual(self.check_entries(), [])

    def test_an_answer_that_does_not_resolve_fails_with_its_own_outcome(self) -> None:
        """A shell that answered "not found" fails with its own status."""
        stub = _answering_shell(self.base / "stubs", None, status=3)

        result = self.install(SHELL=stub)

        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(
            "the fresh login shell exited with status 3",
            result.stderr,
            "the shell's own nonzero outcome was not reported:\n%s" % result.stderr,
        )
        self.assertIn(NOT_FOUND_STATEMENT, result.stderr)
        self.assertIn("<not found>", result.stderr)
        self.assertNotIn(
            "did not answer",
            result.stderr,
            "a shell that answered was reported as a timeout:\n%s" % result.stderr,
        )
        self.assertNotIn("stopped after", result.stderr)
        self.assertNotIn(SUCCESS_STATEMENT, result.stdout)
        self.assertNotIn("PATH block written", result.stdout)

    def test_a_shell_that_never_answers_fails_at_the_bound(self) -> None:
        """Reaching the bound is a failure that says the shell did not answer."""
        pid_file = self.base / "quiet-shell.pid"
        stub = _sleeping_shell(self.base / "stubs", pid_file)

        started = time.monotonic()
        result = self.install(SHELL=stub, FORGEL_CODE_TIMEOUT=SHORT_LIMIT)
        elapsed = time.monotonic() - started

        self.assertNotEqual(
            result.returncode,
            0,
            "install.sh reported success for a shell that never answered:\n%s\n%s"
            % (result.stdout, result.stderr),
        )
        self.assertLess(elapsed, 60, "the check did not honour its bound")
        self.assertIn(
            "did not answer",
            result.stderr,
            "a shell that never answered was not reported as such:\n%s" % result.stderr,
        )
        self.assertIn("stopped after %ss" % SHORT_LIMIT, result.stderr)
        self.assertNotIn(
            "exited with status",
            result.stderr,
            "a shell that never answered was reported with an exit status:\n%s"
            % result.stderr,
        )
        self.assertIn(NOT_FOUND_STATEMENT, result.stderr)
        self.assertNotIn(SUCCESS_STATEMENT, result.stdout)
        self.assertNotIn("PATH block written", result.stdout)

        pid = int(pid_file.read_text(encoding="utf-8").strip())
        self.assertFalse(
            _process_exists(pid),
            "the shell that never answered outlived the check: %d" % pid,
        )
        self.assertEqual(self.check_entries(), [])

    def test_an_answer_naming_another_location_is_a_failure(self) -> None:
        """The verdict follows the location the shell reported, not its exit."""
        elsewhere = self.base / "elsewhere" / "forgel-code"
        stub = _answering_shell(self.base / "stubs", elsewhere, status=0)

        result = self.install(SHELL=stub)

        self.assertNotEqual(
            result.returncode,
            0,
            "install.sh passed a shell that resolved another location:\n%s\n%s"
            % (result.stdout, result.stderr),
        )
        self.assertIn(FOUND_TEMPLATE % elsewhere, result.stderr)
        self.assertNotIn("did not answer", result.stderr)
        self.assertNotIn(SUCCESS_STATEMENT, result.stdout)
        self.assertNotIn("PATH block written", result.stdout)

    def test_a_clean_exit_without_a_resolution_is_not_a_pass(self) -> None:
        """A shell that exits 0 but resolved nothing fails on its answer."""
        stub = _answering_shell(self.base / "stubs", None, status=0)

        result = self.install(SHELL=stub)

        self.assertNotEqual(
            result.returncode,
            0,
            "install.sh passed a shell that resolved nothing:\n%s\n%s"
            % (result.stdout, result.stderr),
        )
        self.assertIn(NOT_FOUND_STATEMENT, result.stderr)
        self.assertIn("<not found>", result.stderr)
        self.assertNotIn("stopped after", result.stderr)
        self.assertNotIn(SUCCESS_STATEMENT, result.stdout)

    def test_a_failure_names_the_change_the_placement_and_the_next_step(self) -> None:
        """The failing report says what the owner has to know to recover."""
        stub = _answering_shell(self.base / "stubs", None, status=1)

        result = self.install(SHELL=stub)

        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(
            "configuration change:",
            result.stderr,
            "the failure did not name the configuration change:\n%s" % result.stderr,
        )
        self.assertIn(str(self.profile), result.stderr)
        self.assertIn(
            "the client was placed in: %s" % self.prefix,
            result.stderr,
            "the failure did not name where the client was placed:\n%s" % result.stderr,
        )
        self.assertIn(str(self.launcher), result.stderr)
        self.assertIn(NOT_FOUND_STATEMENT, result.stderr)
        self.assertIn("next step:", result.stderr)
        self.assertNotIn(SUCCESS_STATEMENT, result.stdout)


if __name__ == "__main__":
    unittest.main()
