"""The fresh-login-shell verdict is the answer of the shell the installer started.

Every scenario runs the real ``install.sh`` against the local source with the real
login shell ``/bin/sh``. What that shell does is decided by its own startup file,
never by a stand-in that prints the check's report lines: the file makes the real
shell answer only after several seconds, stay silent, end with its own nonzero
status, resolve another location, or never see the file the installer edited.
The installer must wait for the shell it started, take the verdict from what that
shell reports, say that a shell which reached the bound did not answer, record
what the fresh session resolved on the passing and on the failing path, and
state success only when the check passed.
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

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

# The real shell the installer starts. ``/bin/sh`` is a shell the installer
# handles, its login session reads ``$HOME/.profile``, and it is the shell every
# host running the suite has.
LOGIN_SHELL = "/bin/sh"

# How long the slow shell takes before it answers. It is several seconds, so a
# check that gave up after a short fixed interval could never see this answer.
SLOW_ANSWER_SECONDS = 4

# The bound a scenario configures when the check has to end quickly; the silent
# shell cannot meet it, so the run proves the bound is enforced. It is large
# enough that the shell starts inside it, because the bound covers the whole
# step: the shell records its own pid before it stops answering.
SHORT_LIMIT = "3"

# The statement only a run whose check passed may print.
SUCCESS_STATEMENT = "Forgel Code is installed."

# The two ways the installer reports what the fresh session resolved: the
# location the shell named, or the plain statement that it found nothing.
FOUND_TEMPLATE = "the fresh login shell resolved forgel-code to: %s"
NOT_FOUND_STATEMENT = "the fresh login shell did not find forgel-code on its PATH"

# A line of the owner's own configuration that no run may disturb.
UNCHANGED_LINE = "export EDITOR=vi"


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

    def start_with(self, body: str) -> None:
        """Give the real login shell its own startup file.

        The installer appends its block to this same file, so the shell reads
        the owner's lines first and the block afterwards, exactly as it would
        on a real account.
        """
        self.profile.parent.mkdir(parents=True, exist_ok=True)
        self.profile.write_text(body, encoding="utf-8")

    def install(self, **extra) -> "object":
        env = dict(self.env)
        env["SHELL"] = LOGIN_SHELL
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
        self.start_with("sleep %d\n" % SLOW_ANSWER_SECONDS)

        started = time.monotonic()
        result = self.install()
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
            "the installer returned before the shell it started answered:\n%s\n%s"
            % (result.stdout, result.stderr),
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
        """A real shell that ends with its own failure inside the bound."""
        # The owner's startup file gives up with its own status before the
        # block is reached, so the shell answers by not resolving anything and
        # by ending with a nonzero status of its own.
        self.start_with("exit 3\n")

        result = self.install()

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
        # The failing report says what the owner has to know to recover.
        self.assertIn(
            "configuration change:",
            result.stderr,
            "the failure did not name the configuration change:\n%s" % result.stderr,
        )
        self.assertIn(str(self.profile), result.stderr)
        self.assertIn(
            "the client was placed in: %s" % (self.prefix / "venv"),
            result.stderr,
            "the failure did not name where the client was placed:\n%s" % result.stderr,
        )
        self.assertIn(str(self.launcher), result.stderr)
        self.assertIn("next step:", result.stderr)

    def test_a_failure_names_the_change_the_placement_and_the_next_step(self) -> None:
        """A failing check explains what was done, where it went and what to do."""
        # The shell ends inside the bound without the block ever reaching it, so
        # the run fails and has to explain itself to the owner.
        self.start_with("exit 3\n")

        result = self.install()

        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(
            "configuration change: the PATH block below was added to %s" % self.profile,
            result.stderr,
            "the failure did not name the configuration change it made:\n%s"
            % result.stderr,
        )
        self.assertIn(
            "the client was placed in: %s" % (self.prefix / "venv"),
            result.stderr,
            "the failure did not name where the client was placed:\n%s" % result.stderr,
        )
        self.assertIn("launcher: %s" % self.launcher, result.stderr)
        self.assertIn(NOT_FOUND_STATEMENT, result.stderr)
        self.assertIn("forgel-code resolves to: <not found>", result.stderr)
        self.assertIn(
            "next step: check that %s reads %s" % (LOGIN_SHELL, self.profile),
            result.stderr,
            "the failure did not give the owner a concrete next step:\n%s"
            % result.stderr,
        )
        self.assertIn("open a new terminal and run 'forgel-code'", result.stderr)
        self.assertNotIn(SUCCESS_STATEMENT, result.stdout)

    def test_a_shell_that_never_answers_fails_at_the_bound(self) -> None:
        """Reaching the bound is a failure that says the shell did not answer."""
        pid_file = self.base / "quiet-shell.pid"
        self.start_with(
            "echo $$ > " + _shell_quote(pid_file) + "\nexec sleep 300\n"
        )

        started = time.monotonic()
        result = self.install(FORGEL_CODE_TIMEOUT=SHORT_LIMIT)
        elapsed = time.monotonic() - started

        self.assertNotEqual(
            result.returncode,
            0,
            "install.sh reported success for a shell that never answered:\n%s\n%s"
            % (result.stdout, result.stderr),
        )
        self.assertGreaterEqual(elapsed, int(SHORT_LIMIT), "the check did not run")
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
        self.assertIn("<not found>", result.stderr)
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
        shadow = self.base / "shadow"
        shadow.mkdir()
        elsewhere = shadow / "forgel-code"
        elsewhere.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        elsewhere.chmod(0o755)
        # The shell starts with the launcher directory already on its PATH, so
        # the block's guard leaves PATH as it is and the shell resolves the
        # forgel-code that comes first, which is not the launcher just written.
        self.start_with(
            'PATH="%s:%s:/usr/bin:/bin"\nexport PATH\n'
            % (shadow, self.installation.bin_dir)
        )

        result = self.install()

        self.assertNotEqual(
            result.returncode,
            0,
            "install.sh passed a shell that resolved another location:\n%s\n%s"
            % (result.stdout, result.stderr),
        )
        self.assertIn(FOUND_TEMPLATE % elsewhere, result.stderr)
        self.assertNotIn("did not answer", result.stderr)
        self.assertNotIn("stopped after", result.stderr)
        self.assertNotIn(SUCCESS_STATEMENT, result.stdout)
        self.assertNotIn("PATH block written", result.stdout)
        self.assertEqual(_marker_count(self.profile), 1)

    def test_a_clean_exit_without_a_resolution_is_not_a_pass(self) -> None:
        """A shell that ends cleanly having resolved nothing fails on its answer."""
        unread = self.base / "unread-profile"

        result = self.install(FORGEL_CODE_PROFILE=unread)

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
        self.assertNotIn("PATH block written", result.stdout)
        # The edit is still made once, in the file the run was pointed at.
        self.assertEqual(_marker_count(unread), 1)
        self.assertEqual(_marker_count(self.profile), 0)

    def test_a_passing_run_is_repeatable_without_touching_the_rest(self) -> None:
        """A second run keeps the placement and the rest of the configuration."""
        self.start_with(UNCHANGED_LINE + "\n")
        other = self.home / ".bashrc"
        other.write_text("export HISTSIZE=5000\n", encoding="utf-8")

        first = self.install()
        self.assertEqual(
            first.returncode,
            0,
            "the first run failed:\n%s\n%s" % (first.stdout, first.stderr),
        )
        after_first = self.profile.read_bytes()
        other_after_first = other.read_bytes()

        second = self.install()

        self.assertEqual(
            second.returncode,
            0,
            "the repeat run failed:\n%s\n%s" % (second.stdout, second.stderr),
        )
        self.assertIn(SUCCESS_STATEMENT, second.stdout)
        self.assertTrue(self.launcher.is_file(), "no launcher at %s" % self.launcher)
        self.assertEqual(self.launcher, self.installation.bin_dir / "forgel-code")
        self.assertEqual(_marker_count(self.profile), 1)
        self.assertEqual(
            self.profile.read_bytes(),
            after_first,
            "the repeat run changed the profile beyond its own block",
        )
        self.assertTrue(
            self.profile.read_text(encoding="utf-8").startswith(UNCHANGED_LINE + "\n"),
            "the repeat run disturbed the owner's own lines",
        )
        self.assertEqual(
            other.read_bytes(),
            other_after_first,
            "the repeat run changed a configuration file it does not own",
        )


if __name__ == "__main__":
    unittest.main()
