"""The fresh-login-shell step ends at its limit and stops everything it started.

Every scenario runs the real ``install.sh``. The login shell it starts is a real
shell whose behaviour is written into the shell it is given: a session that
refuses an ordinary stop and answers anyway, one that refuses it and never
answers, one that leaves no usable record of itself, and one whose own answer is
unsuccessful. The step must end inside the limit it declares — not a grace
period after it — must keep the answer of a session that answered inside that
limit, and must leave neither a process nor a working area behind, whatever the
session did.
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
    _process_exists,
    _run,
    _shell_quote,
)

# The bound every scenario configures. It is below the product default, so each
# case waits for its own bound, and it leaves the session the room to start and
# to answer: the session is started through an interpreter, so a bound of one
# second would measure that start rather than the session.
STEP_LIMIT = 3

# How far past the declared limit the last mark of the process the session
# started may be: the process marks itself twice a second, so its last mark is
# within half a second of the moment the step stopped it.
BEAT_TOLERANCE = 0.75

# How far short of the declared limit the step may end, measured from the moment
# the session itself started: the step's own clock starts before the interpreter
# that starts the session does.
START_SLACK = 1.5

# How long a test waits for a process to disappear after the installer returned.
GONE_WAIT = 10.0

# The report a session prints when it resolved the launcher the installer wrote.
PASSING_REPORT = (
    "printf 'forgel-fresh-path=%s\\n' '/usr/bin:/bin'\n"
    "printf 'forgel-fresh-resolved=%s\\n' "
)

def _background_loop(beat: Path) -> str:
    """A process the probed session starts and refuses to stop on request.

    It marks its own moment twice a second, so the test can read how long the
    step let it live, and it bounds its own life, so a leak cannot outlive the
    test run by long.
    """
    return (
        "sh -c 'trap \"\" TERM; i=0; "
        "while [ \"$i\" -lt 240 ]; do : > " + _shell_quote(beat)
        + "; sleep 0.5; i=$((i + 1)); done' "
        "< /dev/null > /dev/null 2>&1 &\n"
    )


def _record_line(record: Path) -> str:
    """The shell line recording what the probed session started.

    All of it on one line: the process it started, its own pid and the process
    group it leads. The moment the session began is the moment the marker file
    the shell touches first was created, so the test times the step with the
    same clock it reads the run with and no interpreter has to start inside the
    session for it.
    """
    return (
        'printf \'%s %s %s\\n\' "$!" "$$" '
        '"$(ps -o pgid= -p $$ | tr -d \' \')" > {record}\n'.format(
            record=_shell_quote(record)
        )
    )


def _session_shell(
    directory: Path, record: Path, began: Path, beat: Path, body: str
) -> Path:
    """A real shell named as a login shell, running ``body`` as its session."""
    directory.mkdir(parents=True, exist_ok=True)
    stub = directory / "bash"
    stub.write_text(
        "#!/bin/sh\n"
        "trap '' TERM\n"
        ": > " + _shell_quote(began) + "\n" + _background_loop(beat)
        + _record_line(record) + body,
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return stub


def _answered_shell(
    directory: Path, record: Path, began: Path, beat: Path, launcher: Path
) -> Path:
    """A shell that refuses the ordinary stop, leaves a process and answers."""
    return _session_shell(
        directory,
        record,
        began,
        beat,
        PASSING_REPORT + _shell_quote(launcher) + "\n" + "exit 0\n",
    )


def _unanswered_shell(directory: Path, record: Path, began: Path, beat: Path) -> Path:
    """A shell that refuses the ordinary stop and never answers."""
    return _session_shell(
        directory, record, began, beat, "while :; do sleep 1; done\n"
    )


def _untraceable_shell(
    directory: Path, record: Path, began: Path, beat: Path, launcher: Path
) -> Path:
    """A shell that leaves no usable record of the step it runs in.

    It takes the write permission of the private directory the step works in
    before it answers, so nothing the step may want to record can be written
    there. Its answer is the one a passing check prints.
    """
    return _session_shell(
        directory,
        record,
        began,
        beat,
        'for candidate in "$(dirname "$HOME")/tmp"/%s.*; do\n' % CHECK_PREFIX
        + '    [ -d "$candidate" ] || continue\n'
        + '    chmod 500 "$candidate" 2>/dev/null || true\n'
        + "done\n"
        + PASSING_REPORT
        + _shell_quote(launcher)
        + "\n"
        + "exit 0\n",
    )


def _unsuccessful_shell(
    directory: Path, record: Path, began: Path, beat: Path
) -> Path:
    """A shell that refuses the ordinary stop, leaves a process and fails."""
    return _session_shell(directory, record, began, beat, "exit 3\n")


def _wait_until_gone(pid: int, timeout: float = GONE_WAIT) -> bool:
    """Whether the process is gone within ``timeout`` seconds."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _process_exists(pid):
            return True
        time.sleep(0.05)
    return not _process_exists(pid)


class BoundedStopTest(unittest.TestCase):
    """One real installation per scenario, and what it left behind."""

    def setUp(self) -> None:
        self.installation = _Installation()
        self.addCleanup(self.installation.remove)
        self.base = self.installation.base
        self.home = self.installation.home
        self.launcher = self.installation.launcher
        self.record = self.base / "checked.pid"
        self.began = self.base / "checked.began"
        self.beat = self.base / "checked.beat"
        self.tmp = self.base / "tmp"
        self.tmp.mkdir()
        self.env = dict(self.installation.env)
        # The stub login shell defines the check, not the profile it reads.
        self.env.pop("FORGEL_CODE_PROFILE", None)
        self.env["TMPDIR"] = str(self.tmp)

    def install(self, shell: Path, **extra) -> object:
        env = dict(self.env)
        env["SHELL"] = str(shell)
        env.update({name: str(value) for name, value in extra.items()})
        return _run(["sh", str(INSTALL_SH), "--client-only"], self.base, env)

    def recorded(self, result=None):
        """The started pid, the session's pid and the group it leads."""
        if not self.record.exists():
            raise AssertionError(
                "the probed session recorded nothing at %s; install.sh said:\n%s\n%s"
                % (
                    self.record,
                    getattr(result, "stdout", ""),
                    getattr(result, "stderr", ""),
                )
            )
        fields = self.record.read_text(encoding="utf-8").split()
        self.assertEqual(
            len(fields),
            3,
            "the probed session recorded no process identity: %r" % (fields,),
        )
        return int(fields[0]), int(fields[1]), int(fields[2])

    def session_began(self, result=None) -> float:
        """The moment the probed session started, on the test's own clock."""
        if not self.began.exists():
            raise AssertionError(
                "the probed session never started; install.sh said:\n%s\n%s"
                % (
                    getattr(result, "stdout", ""),
                    getattr(result, "stderr", ""),
                )
            )
        return self.began.stat().st_mtime

    def last_beat(self, result=None) -> float:
        """The last moment the process the session started was still running."""
        if not self.beat.exists():
            raise AssertionError(
                "the process the probed session started never ran; install.sh "
                "said:\n%s\n%s"
                % (
                    getattr(result, "stdout", ""),
                    getattr(result, "stderr", ""),
                )
            )
        return self.beat.stat().st_mtime

    def check_entries(self):
        """Every temporary entry the step left under the test's TMPDIR."""
        return sorted(
            path.name
            for path in self.tmp.iterdir()
            if path.name.startswith(CHECK_PREFIX)
        )

    def assert_nothing_started_survives(self, result) -> None:
        started, shell_pid, group = self.recorded(result)
        self.assertEqual(
            group,
            shell_pid,
            "the probed session %d was not given a group of its own" % shell_pid,
        )
        self.assertTrue(
            _wait_until_gone(started),
            "the step left the process %d it started running" % started,
        )
        self.assertFalse(
            _process_exists(shell_pid),
            "the probed session %d outlived the step" % shell_pid,
        )

    def test_a_session_that_refuses_the_stop_but_answers_keeps_its_outcome(
        self,
    ) -> None:
        """A session answering inside the limit is judged by its own answer."""
        stub = _answered_shell(
            self.base / "stubs", self.record, self.began, self.beat, self.launcher
        )

        result = self.install(stub, FORGEL_CODE_TIMEOUT=STEP_LIMIT)

        self.assertEqual(
            result.returncode,
            0,
            "install.sh failed a session that answered inside its limit:\n%s\n%s"
            % (result.stdout, result.stderr),
        )
        self.assertIn("Forgel Code is installed.", result.stdout)
        self.assertIn(
            "Fresh login shell check: command -v forgel-code -> %s" % self.launcher,
            result.stdout,
            "the installer did not report what the fresh session resolved:\n%s"
            % result.stdout,
        )
        self.assertNotIn("stopped after", result.stderr)
        self.assertNotIn("did not answer", result.stderr)
        self.assert_nothing_started_survives(result)
        self.assertEqual(
            self.check_entries(),
            [],
            "the answered check left its working area behind",
        )

    def test_a_session_that_never_answers_ends_inside_the_limit(self) -> None:
        """Never answering and refusing the stop is still over at the limit."""
        stub = _unanswered_shell(
            self.base / "stubs", self.record, self.began, self.beat
        )

        result = self.install(stub, FORGEL_CODE_TIMEOUT=STEP_LIMIT)

        self.assertNotEqual(
            result.returncode,
            0,
            "install.sh reported success for a session that never answered:\n%s\n%s"
            % (result.stdout, result.stderr),
        )
        self.assertIn("stopped after %ss" % STEP_LIMIT, result.stderr)
        self.assertIn("did not put forgel-code on PATH", result.stderr)
        self.assertIn("did not answer", result.stderr)
        self.assertNotIn("Forgel Code is installed.", result.stdout)

        # How long the process the session started kept running is read from the
        # moment it last marked, which is the moment the step stopped it. Nothing
        # the run does after the stop is part of that time.
        alive = self.last_beat(result) - self.session_began(result)
        self.assertGreaterEqual(
            alive,
            STEP_LIMIT - START_SLACK,
            "the step ended before the session it probed had waited out its limit",
        )
        self.assertLess(
            alive,
            STEP_LIMIT + BEAT_TOLERANCE,
            "the step let what the session started run %.2fs, past the %ss limit "
            "it declares" % (alive, STEP_LIMIT),
        )
        self.assert_nothing_started_survives(result)
        self.assertEqual(
            self.check_entries(),
            [],
            "the session that never answered left its working area behind",
        )

    def test_a_session_leaving_no_usable_record_still_stops_what_it_started(
        self,
    ) -> None:
        """A record the step cannot write never prevents the stop or the answer."""
        stub = _untraceable_shell(
            self.base / "stubs", self.record, self.began, self.beat, self.launcher
        )

        result = self.install(stub, FORGEL_CODE_TIMEOUT=STEP_LIMIT)

        self.assertEqual(
            result.returncode,
            0,
            "install.sh failed a session whose own record could not be written:\n%s\n%s"
            % (result.stdout, result.stderr),
        )
        self.assertIn("Forgel Code is installed.", result.stdout)
        self.assertIn(
            "Fresh login shell check: command -v forgel-code -> %s" % self.launcher,
            result.stdout,
        )
        self.assert_nothing_started_survives(result)
        self.assertEqual(
            self.check_entries(),
            [],
            "the step left the working area it could no longer write into",
        )

    def test_an_unsuccessful_answer_leaves_nothing_the_step_started_running(
        self,
    ) -> None:
        """The session's own failure is kept and its processes are still stopped."""
        stub = _unsuccessful_shell(
            self.base / "stubs", self.record, self.began, self.beat
        )

        result = self.install(stub, FORGEL_CODE_TIMEOUT=STEP_LIMIT)

        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("the fresh login shell exited with status 3", result.stderr)
        self.assertNotIn("stopped after", result.stderr)
        self.assertNotIn("Forgel Code is installed.", result.stdout)
        self.assert_nothing_started_survives(result)
        self.assertEqual(
            self.check_entries(),
            [],
            "the failed check left its working area behind",
        )


if __name__ == "__main__":
    unittest.main()
