"""The two harnesses keep their checks independent and their waits observed.

The slash-command suite ends the session a check opened before the check is
over, on the path where the check passes and on the path where it fails partway,
so nothing a check started is still running when the next one begins and the
suite reaches the same outcomes whatever order its checks run in. The
release-audit session check waits, within a bounded limit, for the question
state it asserts and fails with the state it waited for beside the state it
observed when that state never appears.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests import test_release_audit_session, test_slash  # noqa: E402

# The checks the slash-command suite ran before the harness change: the floor
# its executed checks may not fall below.
CHECKS_BEFORE = 31

# How long the stand-in engine takes to answer, so a request a check started is
# still running when that check fails partway.
IN_FLIGHT = 0.6

# How long a state that is already there may take to be taken: a prompt state
# costs no visible delay, so it is read well inside this.
PROMPT_WAIT = 0.5

# How far past its own bound a wait may end: it ends at the limit, not later.
PAST_THE_LIMIT = 5.0


def running(session) -> list:
    """Everything the session still has running, as an observer sees it.

    A request the session runs waits for its engine child process, so a request
    thread that is no longer alive means no child of that request is left
    either.
    """
    running_now = []
    thread = getattr(session, "worker_thread", None)
    if thread is not None and thread.is_alive():
        running_now.append("the request thread %r" % (thread.name,))
    if getattr(session, "active", False):
        running_now.append("the session still counts a request as running")
    reader = getattr(session, "state_reader", None)
    if reader is not None and reader.is_alive():
        running_now.append("the state read %r" % (reader.name,))
    return running_now


def check_that_fails_partway() -> type:
    """A slash-command check that starts a request and then fails partway."""

    class CheckThatFailsPartway(test_slash.SessionCase):
        """The check a failing request is observed from."""

        def test_a_request_is_running_when_the_check_fails(self) -> None:
            self.open()
            # The stand-in engine answers only after a while, so the request this
            # check starts is still running when the check gives up.
            os.environ["FORGEL_STUB_SLEEP"] = str(IN_FLIGHT)
            self.daemon.env["FORGEL_STUB_SLEEP"] = str(IN_FLIGHT)
            self.type("/status")
            self.press("enter")
            self.assertTrue(
                test_slash.wait_for(lambda: self.forwarded() != []),
                "the request the check started never reached the engine",
            )
            self.started_running = running(self.session)
            raise AssertionError("this check fails partway on purpose")

    return CheckThatFailsPartway


def cases_of(module) -> list:
    """Every check of a module, in the order the test loader found it."""
    collected = []

    def collect(item):
        for child in item:
            if isinstance(child, unittest.TestSuite):
                collect(child)
            else:
                collected.append(child)

    collect(unittest.TestLoader().loadTestsFromModule(module))
    return collected


def run_cases(cases) -> unittest.TestResult:
    result = unittest.TestResult()
    unittest.TestSuite(cases).run(result)
    return result


class SlashSuiteIsolationTest(unittest.TestCase):
    """A slash-command check leaves nothing behind for the check after it."""

    def assert_normal_outcomes(self, result, expected: int, where: str) -> None:
        """The run executed every check and reached the outcomes it owns."""
        self.assertEqual(
            result.testsRun,
            expected,
            "the checks %s did not all run" % where,
        )
        self.assertEqual(
            ["%s: %s" % (case.id(), report) for case, report in result.failures],
            [],
            "the checks did not keep their outcomes %s" % where,
        )
        self.assertEqual(
            ["%s: %s" % (case.id(), report) for case, report in result.errors],
            [],
            "the checks did not end cleanly %s" % where,
        )
        self.assertEqual(
            [case.id() for case, _reason in result.skipped],
            [],
            "a check was skipped %s" % where,
        )
        self.assertEqual(
            [case.id() for case, _reason in result.expectedFailures],
            [],
            "a check was declared as an expected failure %s" % where,
        )

    def test_a_check_that_fails_partway_ends_what_it_started(self) -> None:
        before = set(threading.enumerate())
        check = check_that_fails_partway()(
            "test_a_request_is_running_when_the_check_fails"
        )
        result = run_cases([check])

        self.assertEqual(
            len(result.failures),
            1,
            "the check that fails partway did not fail: %r" % (result.errors,),
        )
        self.assertIn(
            "this check fails partway on purpose",
            result.failures[0][1],
            "the check did not fail at the point it gave up",
        )
        # What the check had started when it failed.
        self.assertTrue(
            getattr(check, "started_running", None),
            "no request was running when the check failed partway",
        )
        # Nothing the check started outlives it, and its own threads are gone.
        self.assertEqual(
            running(check.session),
            [],
            "the failing check left work running",
        )
        self.assertEqual(
            [thread.name for thread in threading.enumerate() if thread not in before],
            [],
            "the failing check left a thread of its own running",
        )
        self.assertTrue(
            check.session.stopped, "the failing check left its session open"
        )
        # Nothing the check created is left for the check that follows.
        self.assertFalse(
            check.home.exists(),
            "the failing check left the home it wrote in behind",
        )

        # The check after it reaches its own outcome.
        after = run_cases(
            [
                test_slash.AcceptTest(
                    "test_enter_runs_the_highlighted_command_in_the_engine"
                )
            ]
        )
        self.assert_normal_outcomes(after, 1, "after the failing check")

    def test_the_checks_reach_the_same_outcomes_in_another_order_and_again(
        self,
    ) -> None:
        own = cases_of(test_slash)
        self.assertGreaterEqual(
            len(own),
            CHECKS_BEFORE,
            "the suite runs fewer checks than it did before the harness change",
        )

        reversed_run = run_cases(list(reversed(own)))
        self.assert_normal_outcomes(
            reversed_run, len(own), "in an order of their own"
        )

        again = cases_of(test_slash)
        self.assertEqual(
            len(again), len(own), "the suite no longer holds its checks"
        )
        own_run = run_cases(again)
        self.assert_normal_outcomes(own_run, len(again), "run again in their own order")


class QuestionStateWaitTest(unittest.TestCase):
    """The release-audit check asserts the question state it observed."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.states_path = Path(self.tmp.name) / "questions.json"

    def keep(self, *states: str) -> None:
        """The questions the engine keeps, with the states given here."""
        self.states_path.write_text(
            json.dumps(
                [
                    {"id": "q-%d" % position, "state": state}
                    for position, state in enumerate(states)
                ]
            ),
            encoding="utf-8",
        )

    def states(self) -> list:
        return [
            question.get("state")
            for question in json.loads(self.states_path.read_text(encoding="utf-8"))
        ]

    def test_the_state_that_arrives_after_a_delay_is_observed(self) -> None:
        self.keep("pending")
        later = threading.Timer(0.2, self.keep, args=("answered",))
        later.start()
        self.addCleanup(later.cancel)

        observed = test_release_audit_session.wait_for_question_states(
            self.states,
            ["answered"],
            "the engine still waited for the question the owner had answered",
        )

        self.assertEqual(
            observed,
            ["answered"],
            "the state the check observed was not the one that had appeared",
        )

    def test_the_state_is_observed_when_the_file_is_empty_at_first_read(self) -> None:
        self.states_path.write_text("", encoding="utf-8")
        later = threading.Timer(0.2, self.keep, args=("answered",))
        later.start()
        self.addCleanup(later.cancel)

        observed = test_release_audit_session.wait_for_question_states(
            self.states,
            ["answered"],
            "the engine still waited for the question the owner had answered",
        )

        self.assertEqual(
            observed,
            ["answered"],
            "the state that arrived was not observed after an empty first read",
        )

    def test_the_state_is_observed_when_the_file_is_not_yet_written(self) -> None:
        later = threading.Timer(0.2, self.keep, args=("answered",))
        later.start()
        self.addCleanup(later.cancel)

        observed = test_release_audit_session.wait_for_question_states(
            self.states,
            ["answered"],
            "the engine still waited for the question the owner had answered",
        )

        self.assertEqual(
            observed,
            ["answered"],
            "the state that arrived was not observed when the file was not yet written",
        )

    def test_the_state_that_is_already_there_is_taken_without_a_wait(self) -> None:
        self.keep("answered")
        started = time.monotonic()

        observed = test_release_audit_session.wait_for_question_states(
            self.states,
            ["answered"],
            "the engine still waited for the question the owner had answered",
        )

        self.assertEqual(
            observed, ["answered"], "the state already there was not taken"
        )
        self.assertLess(
            time.monotonic() - started,
            PROMPT_WAIT,
            "a state that was already there was waited for",
        )

    def test_the_state_that_never_appears_fails_at_the_limit_with_both_states(
        self,
    ) -> None:
        self.keep("pending")
        bound = 0.3
        started = time.monotonic()

        with self.assertRaises(AssertionError) as caught:
            test_release_audit_session.wait_for_question_states(
                self.states,
                ["answered"],
                "the engine still waited for the question the owner had answered",
                timeout=bound,
            )
        elapsed = time.monotonic() - started

        report = str(caught.exception)
        self.assertIn("['answered']", report, "the waiting state was not reported")
        self.assertIn("['pending']", report, "the observed state was not reported")
        self.assertIn(
            "the engine still waited for the question the owner had answered",
            report,
            "the check did not say what it was waiting for",
        )
        self.assertGreaterEqual(
            elapsed, bound, "the check gave up before its bounded limit"
        )
        self.assertLess(
            elapsed,
            bound + PAST_THE_LIMIT,
            "the check did not end at its bounded limit",
        )

    def test_an_empty_or_missing_state_is_not_taken_as_the_expected_state(
        self,
    ) -> None:
        for prepare in ("missing", "empty"):
            with self.subTest(state=prepare):
                if prepare == "empty":
                    self.states_path.write_text("", encoding="utf-8")
                elif self.states_path.exists():
                    self.states_path.unlink()
                bound = 0.3
                started = time.monotonic()

                with self.assertRaises(AssertionError) as caught:
                    test_release_audit_session.wait_for_question_states(
                        self.states,
                        ["answered"],
                        "the engine still waited for the question the owner "
                        "had answered",
                        timeout=bound,
                    )
                elapsed = time.monotonic() - started

                report = str(caught.exception)
                self.assertIn(
                    "['answered']", report, "the waiting state was not reported"
                )
                self.assertIn(
                    "None", report, "the missing observed state was not reported"
                )
                self.assertGreaterEqual(
                    elapsed, bound, "the check gave up before its bounded limit"
                )
                self.assertLess(
                    elapsed,
                    bound + PAST_THE_LIMIT,
                    "the check did not end at its bounded limit",
                )


if __name__ == "__main__":
    unittest.main()
