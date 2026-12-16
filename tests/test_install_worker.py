"""The combined installation replaces a running background worker.

Every scenario runs the real ``install.sh`` against the deterministic engine
stand-in in ``tests/stub_engine/install.sh``. The stand-in engine carries the
recorded worker interface: it reports whether its background worker runs and
which engine copy and version that worker was started from, ends the worker on
request, and starts one from its own installed copy when none is running.

The worker itself is a real process started by the engine stand-in. Its pid,
engine copy and version are recorded in the worker state file, and a worker
that refuses an ordinary stop is ended forcibly by the engine's stop action.
"""

from __future__ import annotations

import os
import signal
import time
import unittest
from pathlib import Path

from tests.test_install import _process_exists, _run
from tests.test_install_engine import EngineCase


class WorkerCase(EngineCase):
    """A combined installation whose engine worker can be observed."""

    def setUp(self) -> None:
        super().setUp()
        self.worker_state = Path(self.env["FORGEL_STUB_WORKER_STATE"])
        self.worker_events = Path(self.env["FORGEL_STUB_WORKER_LOG"])
        self.addCleanup(self.end_all_workers)

    def end_all_workers(self) -> None:
        """End every worker this scenario started, so no process outlives it."""
        pids = set()
        state = self.worker()
        if state is not None:
            pids.add(state["pid"])
        for event in self.events():
            if len(event) > 1:
                pids.add(int(event[1]))
        for pid in pids:
            if _process_exists(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass

    def worker(self):
        """The recorded worker: its pid, engine copy and version, or None."""
        if not self.worker_state.is_file():
            return None
        lines = self.worker_state.read_text(encoding="utf-8").splitlines()
        if len(lines) < 3:
            return None
        return {
            "pid": int(lines[0]),
            "engine": lines[1],
            "version": lines[2],
        }

    def events(self):
        """Every recorded worker start and stop, as lists of fields."""
        if not self.worker_events.is_file():
            return []
        return [
            line.split("\t")
            for line in self.worker_events.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def starts(self):
        return [event for event in self.events() if event and event[0] == "start"]

    def live_workers(self):
        """The recorded workers whose process is still running."""
        alive = []
        for event in self.starts():
            if len(event) > 1:
                pid = int(event[1])
                if _process_exists(pid):
                    alive.append(pid)
        return alive

    def start_worker(self) -> dict:
        """Start the stub engine's worker as an earlier run would have left it."""
        result = _run(
            [self.env["FORGEL_ENGINE"], "daemon", "--ensure", "--json"],
            self.base,
            self.env,
        )
        self.assertEqual(result.returncode, 0, self.report(result))
        state = self.worker()
        if state is None:
            raise AssertionError("the engine started no observable worker")
        return state

    def assert_no_success(self, result) -> None:
        """A failed run states no installation success and no worker success."""
        self.assertNotIn("Forgel Code is installed.", result.stdout)
        self.assertNotIn("Worker:", result.stdout)
        self.assertNotIn("Engine: forgel", result.stdout)

    def assert_failure_next_action(self, result) -> None:
        self.assertNotEqual(result.returncode, 0, self.report(result))
        self.assertIn("what you can do:", result.stderr)
        self.assertIn("install.sh", result.stderr)
        self.assert_no_success(result)


class RunningWorkerReplacedTest(WorkerCase):
    """A running worker is replaced by one started from the installed copy."""

    def test_a_strictly_newer_engine_replaces_the_worker_on_the_new_version(
        self,
    ) -> None:
        self.offer("0.2.0")
        self.preinstall("0.1.0")
        before = self.start_worker()

        result = self.install()

        self.assertEqual(result.returncode, 0, self.report(result))
        self.assertEqual(self.engine_version(), "0.2.0")
        self.assertFalse(
            _process_exists(before["pid"]),
            "the previously running worker %d still runs" % before["pid"],
        )
        after = self.worker()
        self.assertIsNotNone(after, "no worker runs after the combined run")
        self.assertNotEqual(after["pid"], before["pid"])
        self.assertTrue(_process_exists(after["pid"]))
        self.assertEqual(after["version"], "0.2.0")
        self.assertEqual(after["engine"], self.env["FORGEL_ENGINE"])
        self.assertEqual(self.live_workers(), [after["pid"]])
        self.assertIn(
            "Worker: running worker replaced on engine 0.2.0.", result.stdout
        )
        self.assertIn("Forgel Code is installed.", result.stdout)

    def test_an_absent_engine_still_replaces_the_earlier_workers_copy(self) -> None:
        self.offer("0.2.0")
        self.preinstall("0.1.0")
        before = self.start_worker()
        os.remove(self.env["FORGEL_ENGINE"])

        result = self.install()

        self.assertEqual(result.returncode, 0, self.report(result))
        self.assertEqual(self.engine_version(), "0.2.0")
        self.assertFalse(
            _process_exists(before["pid"]),
            "the worker of the earlier engine copy still runs",
        )
        after = self.worker()
        self.assertIsNotNone(after)
        self.assertNotEqual(after["pid"], before["pid"])
        self.assertTrue(_process_exists(after["pid"]))
        self.assertEqual(after["version"], "0.2.0")
        self.assertEqual(after["engine"], self.env["FORGEL_ENGINE"])
        self.assertEqual(self.live_workers(), [after["pid"]])
        self.assertIn(
            "Worker: running worker replaced on engine 0.2.0.", result.stdout
        )

    def test_a_kept_engine_still_replaces_the_worker_for_a_client_change(self) -> None:
        self.offer("0.2.0")
        self.preinstall("0.2.0")
        before = self.start_worker()

        result = self.install()

        self.assertEqual(result.returncode, 0, self.report(result))
        self.assertIn("Engine: forgel 0.2.0 kept", result.stdout)
        self.assertEqual(self.install_calls(), [])
        self.assertFalse(_process_exists(before["pid"]))
        after = self.worker()
        self.assertIsNotNone(after)
        self.assertNotEqual(after["pid"], before["pid"])
        self.assertTrue(_process_exists(after["pid"]))
        self.assertEqual(after["version"], "0.2.0")
        self.assertEqual(after["engine"], self.env["FORGEL_ENGINE"])
        self.assertEqual(self.live_workers(), [after["pid"]])
        self.assertIn(
            "Worker: running worker replaced on engine 0.2.0.", result.stdout
        )


class StubbornWorkerTest(WorkerCase):
    """An unresponsive worker is ended forcibly within a bounded time."""

    def test_a_worker_that_ignores_a_polite_stop_is_replaced_in_time(self) -> None:
        self.env["FORGEL_STUB_WORKER_IGNORE_TERM"] = "1"
        self.offer("0.2.0")
        self.preinstall("0.1.0")
        before = self.start_worker()

        started = time.monotonic()
        result = self.install()
        elapsed = time.monotonic() - started

        self.assertEqual(result.returncode, 0, self.report(result))
        self.assertLess(elapsed, 30, "the worker replacement was not bounded")
        self.assertFalse(
            _process_exists(before["pid"]),
            "the worker that ignored the stop request still runs",
        )
        after = self.worker()
        self.assertIsNotNone(after)
        self.assertNotEqual(after["pid"], before["pid"])
        self.assertTrue(_process_exists(after["pid"]))
        self.assertEqual(after["version"], "0.2.0")
        self.assertEqual(self.live_workers(), [after["pid"]])
        self.assertIn(
            "Worker: running worker replaced on engine 0.2.0.", result.stdout
        )

    def test_a_worker_that_cannot_be_ended_fails_with_the_next_action(self) -> None:
        self.offer("0.2.0")
        self.preinstall("0.1.0")
        before = self.start_worker()
        self.env["FORGEL_STUB_WORKER_STOP_EXIT"] = "1"

        result = self.install()

        self.assert_failure_next_action(result)
        self.assertIn("could not be ended", result.stderr)
        self.assertIn("the background worker could not be ended", result.stderr)
        self.assertTrue(
            _process_exists(before["pid"]),
            "the failed run ended a worker it reported as unendable",
        )

    def test_a_stop_that_leaves_the_worker_running_fails_the_run(self) -> None:
        self.offer("0.2.0")
        self.preinstall("0.1.0")
        before = self.start_worker()
        self.env["FORGEL_STUB_WORKER_STOP_NOOP"] = "1"

        result = self.install()

        self.assert_failure_next_action(result)
        self.assertIn("did not end after it was asked to stop", result.stderr)
        self.assertTrue(_process_exists(before["pid"]))


class NoWorkerTest(WorkerCase):
    """No worker is started when none was running before the run."""

    def test_no_worker_running_leaves_none_and_reports_it(self) -> None:
        self.offer("0.2.0")

        result = self.install()

        self.assertEqual(result.returncode, 0, self.report(result))
        self.assertEqual(self.engine_version(), "0.2.0")
        self.assertIsNone(self.worker(), "a worker was started when none ran")
        self.assertEqual(self.live_workers(), [])
        self.assertEqual(self.starts(), [])
        self.assertIn(
            "Worker: no worker was running on engine 0.2.0.", result.stdout
        )
        self.assertIn("Forgel Code is installed.", result.stdout)


class ClientOnlyWorkerTest(WorkerCase):
    """A client-only run leaves a running worker untouched."""

    def test_client_only_leaves_the_worker_and_engine_unchanged(self) -> None:
        self.offer("0.2.0")
        self.preinstall("0.1.0")
        before = self.start_worker()
        events_before = self.events()

        result = self.install("--client-only")

        self.assertEqual(result.returncode, 0, self.report(result))
        self.assertEqual(self.engine_version(), "0.1.0")
        self.assertTrue(_process_exists(before["pid"]))
        self.assertEqual(self.worker(), before)
        self.assertEqual(self.events(), events_before)
        self.assertNotIn("Worker:", result.stdout)
        self.assertIn("--client-only", result.stdout)


class RepeatedWorkerTest(WorkerCase):
    """Repeated combined runs leave exactly one worker on the installed copy."""

    def test_two_identical_runs_replace_the_worker_each_time(self) -> None:
        self.offer("0.2.0")
        self.preinstall("0.2.0")
        before = self.start_worker()

        first = self.install()
        self.assertEqual(first.returncode, 0, self.report(first))
        after_first = self.worker()
        self.assertIsNotNone(after_first)
        self.assertNotEqual(after_first["pid"], before["pid"])
        self.assertFalse(_process_exists(before["pid"]))
        self.assertEqual(self.live_workers(), [after_first["pid"]])

        second = self.install()
        self.assertEqual(second.returncode, 0, self.report(second))
        after_second = self.worker()
        self.assertIsNotNone(after_second)
        self.assertNotEqual(after_second["pid"], after_first["pid"])
        self.assertFalse(_process_exists(after_first["pid"]))
        self.assertFalse(_process_exists(before["pid"]))
        self.assertEqual(after_second["version"], "0.2.0")
        self.assertEqual(self.live_workers(), [after_second["pid"]])
        self.assertEqual(self.install_calls(), [])
        self.assertIn(
            "Worker: running worker replaced on engine 0.2.0.", first.stdout
        )
        self.assertIn(
            "Worker: running worker replaced on engine 0.2.0.", second.stdout
        )


class ImpossibleReplacementTest(WorkerCase):
    """A worker that cannot be replaced fails the run with a clear cause."""

    def test_an_engine_that_cannot_report_its_worker_fails_the_run(self) -> None:
        self.offer("0.2.0")
        self.preinstall("0.1.0")
        before = self.start_worker()
        self.env["FORGEL_STUB_WORKER_STATUS_EXIT"] = "1"

        result = self.install()

        self.assert_failure_next_action(result)
        self.assertIn("cannot determine whether", result.stderr)
        self.assertTrue(_process_exists(before["pid"]))

    def test_an_engine_that_cannot_start_the_replacement_worker_fails_the_run(
        self,
    ) -> None:
        self.offer("0.2.0")
        self.preinstall("0.1.0")
        before = self.start_worker()
        self.env["FORGEL_STUB_WORKER_ENSURE_EXIT"] = "1"

        result = self.install()

        self.assert_failure_next_action(result)
        self.assertIn("could not start its background worker", result.stderr)
        self.assertFalse(_process_exists(before["pid"]))
        self.assertEqual(self.live_workers(), [])


if __name__ == "__main__":
    unittest.main()
