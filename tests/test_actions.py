"""The agent's actions and tool calls, shown in the session with their results.

The stream of one request carries the actions the agent performs: each one
appears as its own entry in the order it happened, settles into its final
outcome in place, and stays in the scrollback of the turn it belongs to.
"""

from __future__ import annotations

import io
import json
import os
import shlex
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import interactive, screen, stream  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from tests.fake_daemon import close_session, start_daemon  # noqa: E402

STUB = Path(__file__).resolve().parent / "stream_engine.py"

LONG_TARGET = "src/" + "a-rather-deep-directory/" * 6 + "module.py"


def labels(lang: str = "en"):
    """The session's own wording for the screen, as the session composes it."""
    return interactive._screen_labels(lang)


def composition(lang: str = "en") -> screen.Composition:
    comp = screen.Composition(labels(lang))
    comp.set_work(["state: ready for the next message"])
    return comp


class StreamEventTest(unittest.TestCase):
    """What one JSON object of the stream is."""

    def test_a_started_action_is_an_event_of_its_own(self) -> None:
        event = stream.classify(
            {
                "kind": "tool",
                "id": "c-1",
                "tool": "read_file",
                "target": "src/app.py",
                "state": "started",
            }
        )
        self.assertIsNotNone(event)
        self.assertEqual(event.kind, stream.ACTION)
        self.assertEqual(event.data["name"], "read_file")
        self.assertEqual(event.data["target"], "src/app.py")
        self.assertEqual(event.data["id"], "c-1")
        self.assertEqual(event.data["outcome"], screen.ACTION_STARTED)

    def test_a_final_report_of_an_action_carries_its_outcome(self) -> None:
        event = stream.classify(
            {
                "kind": "tool_result",
                "id": "c-1",
                "state": "failed",
                "error": {"code": "missing", "message": "no such file"},
            }
        )
        self.assertIsNotNone(event)
        self.assertEqual(event.kind, stream.ACTION)
        self.assertEqual(event.data["outcome"], screen.ACTION_FAILED)
        self.assertIn("no such file", event.data["reason"])

    def test_a_single_report_is_the_final_outcome(self) -> None:
        event = stream.classify({"kind": "tool", "tool": "run_tests", "target": "tests"})
        self.assertIsNotNone(event)
        self.assertEqual(event.data["outcome"], screen.ACTION_DONE)

    def test_the_answer_text_is_still_text(self) -> None:
        event = stream.classify({"kind": "text", "text": "the answer"})
        self.assertEqual(event.kind, stream.TEXT)
        self.assertEqual(event.data["text"], "the answer")

    def test_the_closing_envelope_is_not_an_event(self) -> None:
        self.assertIsNone(stream.classify({"ok": True, "reply": "the answer"}))


class EntryTest(unittest.TestCase):
    """The entries of one turn, as they are drawn."""

    def test_each_action_is_one_entry_in_the_order_it_happened(self) -> None:
        comp = composition()
        comp.add_owner("look at the project")
        comp.add_answer()
        for index, name in enumerate(("read_file", "write_file", "run_tests"), 1):
            comp.report_action(
                {
                    "id": "c-%d" % index,
                    "name": name,
                    "target": "src/%d.py" % index,
                    "outcome": screen.ACTION_DONE,
                }
            )
        block = comp.blocks[-1]
        self.assertEqual(
            [item.data["name"] for item in block.items if item.kind == screen.ACTION],
            ["read_file", "write_file", "run_tests"],
        )
        drawn = "\n".join(comp.conversation(80))
        self.assertLess(drawn.index("read_file"), drawn.index("write_file"))
        self.assertLess(drawn.index("write_file"), drawn.index("run_tests"))

    def test_a_started_entry_settles_in_place(self) -> None:
        comp = composition()
        comp.add_answer()
        comp.report_action(
            {
                "id": "c-1",
                "name": "read_file",
                "target": "src/app.py",
                "outcome": screen.ACTION_STARTED,
            }
        )
        started = "\n".join(comp.conversation(80))
        self.assertIn("read_file", started)
        self.assertIn("running", started)

        comp.report_action(
            {"id": "c-1", "outcome": screen.ACTION_FAILED, "reason": "no such file"}
        )
        items = [item for item in comp.blocks[-1].items if item.kind == screen.ACTION]
        self.assertEqual(len(items), 1)
        conversation = comp.conversation(80)
        lines = [line for line in conversation if "src/app.py" in line]
        self.assertEqual(len(lines), 1)
        self.assertIn("read_file", lines[0])
        self.assertTrue(lines[0].rstrip().endswith("failed"), lines[0])
        self.assertNotIn("no such file", lines[0])
        beneath = conversation[conversation.index(lines[0]) + 1:]
        beneath = [line for line in beneath if line.startswith("    ")]
        self.assertTrue(
            any("no such file" in line for line in beneath), conversation
        )
        self.assertNotIn("running", "\n".join(conversation))

    def test_a_request_without_actions_shows_no_entry(self) -> None:
        comp = composition()
        comp.add_owner("look at the project")
        comp.add_answer()
        comp.append_text("the answer")
        comp.finish(screen.DONE)
        drawn = "\n".join(comp.conversation(80))
        self.assertNotIn(screen.ACTION_MARKER, drawn)
        self.assertFalse(
            [item for item in comp.blocks[-1].items if item.kind == screen.ACTION]
        )

    def test_an_entry_reads_as_its_own_kind_of_content(self) -> None:
        comp = composition()
        comp.add_owner("look at the project")
        comp.add_answer()
        comp.report_action(
            {
                "id": "c-1",
                "name": "read_file",
                "target": "src/app.py",
                "outcome": screen.ACTION_DONE,
            }
        )
        comp.append_text("the answer")
        comp.finish(screen.DONE)
        lines = comp.conversation(80)
        entry = [line for line in lines if "src/app.py" in line][0]
        self.assertTrue(entry.startswith(screen.ACTION_MARKER))
        owner = [line for line in lines if "look at the project" in line][0]
        self.assertFalse(owner.startswith(screen.ACTION_MARKER))
        self.assertIn("read_file", entry)
        self.assertIn("done", entry)

    def test_a_long_target_is_shortened_and_stays_reachable(self) -> None:
        comp = composition()
        comp.add_answer()
        comp.report_action(
            {
                "id": "c-1",
                "name": "read_file",
                "target": LONG_TARGET,
                "outcome": screen.ACTION_DONE,
            }
        )
        compact = "\n".join(comp.conversation(60))
        self.assertNotIn(LONG_TARGET, compact)
        self.assertIn("…", compact)
        entry = [line for line in comp.conversation(60) if "read_file" in line][0]
        self.assertLessEqual(screen.cell_width(entry), 60)

        # The whole target is still in the session, one key away.
        item = comp.details_item()
        self.assertIsNotNone(item)
        comp.add(item)
        expanded = "".join("\n".join(comp.conversation(60)).split())
        self.assertIn("".join(LONG_TARGET.split()), expanded)

    def test_a_started_entry_never_stays_started_for_ever(self) -> None:
        comp = composition()
        comp.add_answer()
        comp.report_action(
            {
                "id": "c-1",
                "name": "run_tests",
                "target": "tests",
                "outcome": screen.ACTION_STARTED,
            }
        )
        self.assertTrue(comp.abandon_actions())
        drawn = "\n".join(comp.conversation(80))
        self.assertIn("not completed", drawn)
        self.assertNotIn("running", drawn)
        # Nothing is left to abandon a second time.
        self.assertFalse(comp.abandon_actions())

    def test_the_session_labelling_follows_the_owner_language(self) -> None:
        comp = composition("ru")
        comp.add_answer()
        comp.report_action(
            {
                "id": "c-1",
                "name": "read_file",
                "target": "src/app.py",
                "outcome": screen.ACTION_FAILED,
                "reason": "no such file",
            }
        )
        drawn = "\n".join(comp.conversation(80))
        self.assertIn("ошибка", drawn)
        # The action, its target and its result stay as the run reported them.
        for reported in ("read_file", "src/app.py", "no such file"):
            self.assertIn(reported, drawn)

    def test_an_incoming_entry_does_not_move_a_scrolled_back_view(self) -> None:
        comp = composition()
        written: list = []
        painter = screen.LogPainter(written.append, 40)
        for index in range(30):
            comp.add_owner("message %d" % index)
        painter.paint(comp)
        before = "".join(written)
        self.assertIn("message 0", before)
        self.assertIn("message 29", before)
        written.clear()
        # A view scrolled back reads rows the session already wrote; an entry
        # that arrives later is written below them and rewrites none of them,
        # so that view keeps what it holds.
        comp.add_owner("a later message")
        painter.paint(comp)
        after = "".join(written)
        self.assertIn("a later message", after)
        self.assertNotIn("message 0", after)
        self.assertNotIn("message 29", after)
        self.assertEqual(before.count("message 29"), 1)


class RecordingOutput(io.StringIO):
    """Output a test can read while the session keeps writing to it."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()

    def write(self, text: str) -> int:
        with self._lock:
            return super().write(text)

    def getvalue(self) -> str:
        with self._lock:
            return super().getvalue()


def wait_for(predicate, timeout: float = 20.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class StreamCase(unittest.TestCase):
    """A session against a stand-in engine that reports actions as it works."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin_dir = self.home / "bin"
        self.bin_dir.mkdir()
        self.engine_path = self._launcher()
        self.say_log = self.home / "say.log"
        self.script_path = self.home / "script.json"
        self.daemon = start_daemon(self, self.home / "engine-home")
        self.env = dict(os.environ)
        self.env.update(
            {
                "STREAM_SCRIPT": str(self.script_path),
                "STREAM_SAY_LOG": str(self.say_log),
                "FORGEL_CODE_HOME": str(self.home / "config"),
                "FORGEL_ENGINE": str(self.engine_path),
                "FORGEL_HOME": str(self.daemon.home),
            }
        )
        self.daemon.env = self.env
        self.previous = None

    def _launcher(self) -> Path:
        launcher = self.bin_dir / "forgel"
        launcher.write_text(
            '#!/bin/sh\nexec %s %s "$@"\n'
            % (shlex.quote(sys.executable), shlex.quote(str(STUB))),
            encoding="utf-8",
        )
        launcher.chmod(
            launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        )
        return launcher

    def tearDown(self) -> None:
        if self.previous is not None:
            os.environ.clear()
            os.environ.update(self.previous)

    def script(self, steps) -> None:
        self.script_path.write_text(json.dumps(steps), encoding="utf-8")

    def session(self):
        if self.previous is None:
            self.previous = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.env)
        self.out = RecordingOutput()
        session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            Session(self.home / "config" / "session.json"),
            self.out,
            io.StringIO(""),
            size=(80, 24),
        )
        self.addCleanup(close_session, session)
        return session

    def output(self) -> str:
        return self.out.getvalue()

    def screen(self, session: interactive.InteractiveSession) -> str:
        """What the session draws right now, as a terminal session shows it."""
        lines, _cursor = session.composition.frame(
            80, 24, session.composer.text(), interactive.PROMPT, session.composer.caret()
        )
        return "\n".join(lines)

    def said(self):
        if not self.say_log.exists():
            return []
        return [
            json.loads(line)["text"]
            for line in self.say_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]


class LiveActionTest(StreamCase):
    def test_a_started_action_shows_before_the_request_ends(self) -> None:
        self.script(
            [
                {
                    "action": {
                        "kind": "tool",
                        "id": "c-1",
                        "tool": "read_file",
                        "target": "src/app.py",
                        "state": "started",
                    }
                },
                {"sleep": 1.5},
                {"action": {"kind": "tool_result", "id": "c-1", "state": "done"}},
                {"text": "the-finished-answer"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("look at my project")

        self.assertTrue(
            wait_for(lambda: "src/app.py" in self.screen(session)),
            "the action never appeared while the request ran: %r"
            % self.screen(session),
        )
        shown = self.screen(session)
        self.assertIn("running", shown)
        self.assertNotIn("the-finished-answer", shown)

        self.assertTrue(session.wait_for_idle(20))
        final = self.screen(session)
        entries = [line for line in final.split("\n") if "src/app.py" in line]
        self.assertEqual(len(entries), 1, final)
        self.assertIn("read_file", entries[0])
        self.assertIn("done", entries[0])
        self.assertNotIn("running", final)
        self.assertIn("the-finished-answer", final)

        # The captured stream carries the entry once, in its final state.
        captured = self.output()
        self.assertEqual(captured.count("src/app.py"), 1, captured)
        self.assertNotIn("running", captured)

    def test_an_action_reported_once_appears_once_as_its_outcome(self) -> None:
        self.script(
            [
                {"action": {"kind": "tool", "tool": "run_tests", "target": "tests/"}},
                {"text": "the answer"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("run the checks")
        self.assertTrue(session.wait_for_idle(20))

        drawn = self.screen(session)
        entries = [
            line
            for line in drawn.split("\n")
            if line.startswith(screen.ACTION_MARKER)
        ]
        # One report is one entry, shown as its final outcome, and nothing the
        # engine did not report appears beside it.
        self.assertEqual(len(entries), 1, drawn)
        self.assertIn("run_tests", entries[0])
        self.assertIn("tests/", entries[0])
        self.assertIn("done", entries[0])
        self.assertNotIn("running", drawn)
        self.assertIn("the answer", drawn)

    def test_a_request_of_many_actions_shows_all_of_them_in_order(self) -> None:
        self.script(
            [
                {
                    "action": {
                        "kind": "tool_call",
                        "id": "c-1",
                        "tool": "read_file",
                        "target": "first.py",
                        "state": "started",
                    }
                },
                {"action": {"kind": "tool_result", "id": "c-1", "state": "done"}},
                {
                    "action": {
                        "kind": "tool_call",
                        "id": "c-2",
                        "tool": "write_file",
                        "target": "second.py",
                        "state": "started",
                    }
                },
                {
                    "action": {
                        "kind": "tool_result",
                        "id": "c-2",
                        "state": "failed",
                        "reason": "permission denied",
                    }
                },
                {
                    "action": {
                        "kind": "tool_call",
                        "id": "c-3",
                        "tool": "run_tests",
                        "target": "the whole suite",
                        "state": "started",
                    }
                },
                {"action": {"kind": "tool_result", "id": "c-3", "state": "done"}},
                {"text": "the answer"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("do the work")
        self.assertTrue(session.wait_for_idle(20))
        drawn = self.screen(session)
        self.assertLess(drawn.index("first.py"), drawn.index("second.py"))
        self.assertLess(drawn.index("second.py"), drawn.index("the whole suite"))
        for target in ("first.py", "second.py", "the whole suite"):
            self.assertEqual(drawn.count(target), 1, drawn)
        rows = drawn.split("\n")
        failed_index = [index for index, row in enumerate(rows) if "second.py" in row][0]
        failed = rows[failed_index]
        self.assertTrue(failed.rstrip().endswith("failed"), failed)
        self.assertNotIn("permission denied", failed)
        self.assertIn("permission denied", rows[failed_index + 1])

    def test_a_failed_action_leaves_the_session_usable(self) -> None:
        self.script(
            [
                {"action": {
                    "kind": "tool",
                    "id": "c-1",
                    "tool": "write_file",
                    "target": "second.py",
                    "state": "started",
                }},
                {"action": {
                    "kind": "tool_result",
                    "id": "c-1",
                    "state": "refused",
                    "reason": "the file is protected",
                }},
                {"text": "the first answer"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("do the work")
        self.assertTrue(session.wait_for_idle(20))
        self.assertIn("the file is protected", self.screen(session))

        self.script([{"text": "the next answer"}, {"final": {"ok": True}}])
        session.submit("try something else")
        self.assertTrue(session.wait_for_idle(20))
        self.assertIn("the next answer", self.screen(session))
        first, second = self.said()
        self.assertEqual(first, "do the work")
        self.assertTrue(second.startswith("try something else\n\n"))
        self.assertIn("you: do the work", second)

    def test_the_entries_stay_with_their_turn(self) -> None:
        self.script(
            [
                {
                    "action": {
                        "kind": "tool",
                        "id": "c-1",
                        "tool": "read_file",
                        "target": "first.py",
                        "state": "started",
                    }
                },
                {"action": {"kind": "tool_result", "id": "c-1", "state": "done"}},
                {"text": "the first answer"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("the first request")
        self.assertTrue(session.wait_for_idle(20))

        self.script([{"text": "the second answer"}, {"final": {"ok": True}}])
        session.submit("the second request")
        self.assertTrue(session.wait_for_idle(20))

        drawn = "\n".join(session.composition.conversation(80))
        self.assertLess(drawn.index("the first request"), drawn.index("first.py"))
        self.assertLess(drawn.index("first.py"), drawn.index("the first answer"))
        self.assertLess(drawn.index("the first answer"), drawn.index("the second request"))
        self.assertLess(drawn.index("the second request"), drawn.index("the second answer"))

    def test_a_request_without_actions_shows_no_entry(self) -> None:
        self.script([{"text": "the answer"}, {"final": {"ok": True}}])
        session = self.session()
        session.submit("look at my project")
        self.assertTrue(session.wait_for_idle(20))
        self.assertNotIn(screen.ACTION_MARKER, self.screen(session))


class UnfinishedActionTest(StreamCase):
    def test_an_interrupted_request_marks_its_actions_not_completed(self) -> None:
        self.script(
            [
                {
                    "action": {
                        "kind": "tool",
                        "id": "c-1",
                        "tool": "run_tests",
                        "target": "tests",
                        "state": "started",
                    }
                },
                {"sleep": 5.0},
                {"text": "never shown"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("run the checks")
        self.assertTrue(wait_for(lambda: "run_tests" in self.screen(session)))

        session.interrupt()
        self.assertTrue(session.wait_for_idle(20))
        drawn = self.screen(session)
        self.assertIn("not completed", drawn)
        self.assertNotIn("running", drawn)
        self.assertIn("did not complete", drawn)

        self.script([{"text": "the next answer"}, {"final": {"ok": True}}])
        session.submit("try again")
        self.assertTrue(session.wait_for_idle(20))
        self.assertIn("the next answer", self.screen(session))

    def test_an_engine_failure_marks_its_actions_not_completed(self) -> None:
        self.script(
            [
                {
                    "action": {
                        "kind": "tool",
                        "id": "c-1",
                        "tool": "run_tests",
                        "target": "tests",
                        "state": "started",
                    }
                },
                {"exit": 3, "stderr": "the engine is down"},
            ]
        )
        session = self.session()
        session.submit("run the checks")
        self.assertTrue(session.wait_for_idle(20))
        drawn = self.screen(session)
        self.assertIn("not completed", drawn)
        self.assertIn("the engine is down", " ".join(drawn.split()))
        self.assertIn("next step", drawn)
        self.assertFalse(session.leave_requested)


class NonInterferenceTest(StreamCase):
    def test_entries_arrive_without_touching_the_input_or_the_scroll(self) -> None:
        self.script(
            [
                {"text": "the beginning "},
                {"action": {
                    "kind": "tool",
                    "id": "c-1",
                    "tool": "read_file",
                    "target": "src/app.py",
                    "state": "started",
                }},
                {"sleep": 1.0},
                {"action": {"kind": "tool_result", "id": "c-1", "state": "done"}},
                {"text": "and the end"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("look at my project")
        self.assertTrue(wait_for(lambda: "the beginning" in self.screen(session)))

        for character in "next":
            session.dispatch(Key("char", character))
        self.assertEqual(session.composer.text(), "next")
        before = self.screen(session)
        self.assertIn("forgel> next", before)

        # The entry settles while the owner types on.
        self.assertTrue(wait_for(lambda: "src/app.py" in self.output()))
        self.assertEqual(session.composer.text(), "next")
        after = self.screen(session)
        self.assertIn("forgel> next", after)

        self.assertTrue(session.wait_for_idle(20))
        self.assertIn("and the end", self.screen(session))

        # Moving through what was already shown is the terminal's own
        # scrolling: the keys write nothing and change nothing the session
        # holds, so the rows the view is scrolled over stay as they were.
        written = self.output()
        drawn = self.screen(session)
        for name in ("page-up", "dialog-top", "page-down", "dialog-bottom"):
            session.dispatch(Key(name))
        self.assertEqual(self.output(), written)
        self.assertEqual(self.screen(session), drawn)
        self.assertEqual(session.composer.text(), "next")

    def test_the_whole_target_is_one_key_away(self) -> None:
        self.script(
            [
                {
                    "action": {
                        "kind": "tool",
                        "id": "c-1",
                        "tool": "read_file",
                        "target": LONG_TARGET,
                        "state": "started",
                    }
                },
                {"action": {"kind": "tool_result", "id": "c-1", "state": "done"}},
                {"text": "the answer"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("look at my project")
        self.assertTrue(session.wait_for_idle(20))
        compact = "\n".join(session.composition.conversation(60))
        self.assertNotIn(LONG_TARGET, compact)
        self.assertIn("…", compact)

        session.dispatch(Key("action-details"))
        expanded = "".join("\n".join(session.composition.conversation(60)).split())
        self.assertIn("".join(LONG_TARGET.split()), expanded)
        self.assertIn("done", expanded)


if __name__ == "__main__":
    unittest.main()
