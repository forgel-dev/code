"""A sent message stays on screen from sending until its output appears.

The message the owner sends is visible at once and without any gap — while it
waits behind an earlier request, while it is handed over and while work on it
starts — until the output produced for that request appears. Several messages
keep their order, a failed or interrupted request keeps its message together
with what happened, a forwarded command keeps its message, and the request the
engine receives is the typed text once with only the turns that came before it.
"""

from __future__ import annotations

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

from forgel_code import interactive, markup, screen  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from forgel_code.terminal import Terminal  # noqa: E402
from tests.display import Display  # noqa: E402
from tests.fake_daemon import close_session, start_daemon  # noqa: E402
from tests.test_in_flight_indicator import Screen, wait_for  # noqa: E402


class VisibilityCase(unittest.TestCase):
    """A session on a real terminal display driven by scripted daemon answers."""

    size = (100, 32)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.engine_path = self._write_engine(self.home / "bin")
        self.store = Session(self.home / "session" / "session.json")
        self.said = []
        self.scripts = []
        self.scripts_lock = threading.Lock()
        saved = dict(os.environ)
        self.addCleanup(self.restore, saved)
        os.environ.clear()
        os.environ["NO_COLOR"] = "1"
        self.daemon = start_daemon(self, self.home / "engine-home", handler=self.handle)
        os.environ["NO_COLOR"] = "1"
        os.environ["FORGEL_CODE_HOME"] = str(self.home / "session")
        os.environ["FORGEL_HOME"] = str(self.daemon.home)
        self.daemon.env = dict(os.environ)

    def restore(self, saved: dict) -> None:
        os.environ.clear()
        os.environ.update(saved)

    @staticmethod
    def _write_engine(directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        script = directory / "visibility_engine.py"
        script.write_text(
            "import json, sys\n"
            "payload = {'ok': True, 'kind': 'version', 'text': '0.5.0', 'version': '0.5.0'}\n"
            "sys.stdout.write(json.dumps(payload) + chr(10))\n",
            encoding="utf-8",
        )
        launcher = directory / "forgel"
        launcher.write_text(
            '#!/bin/sh\nexec %s %s "$@"\n'
            % (shlex.quote(sys.executable), shlex.quote(str(script))),
            encoding="utf-8",
        )
        launcher.chmod(
            launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        )
        return launcher

    # -- scripted daemon -------------------------------------------------

    def script(self, *scripts) -> None:
        with self.scripts_lock:
            self.scripts = [list(steps) for steps in scripts]

    def handle(self, request) -> bool:
        name = request.name
        params = request.params
        if name == "version":
            request.result(
                {"ok": True, "kind": "version", "text": "0.5.0", "version": "0.5.0"}
            )
            return True
        if name == "project-for":
            request.result(
                {
                    "ok": True,
                    "kind": "project_for",
                    "text": "folder",
                    "folder": str(params.get("folder") or ""),
                    "project": None,
                }
            )
            return True
        if name == "active":
            request.result({"ok": True, "text": "active", "project": None})
            return True
        if name == "projects":
            request.result({"ok": True, "kind": "projects", "text": "", "projects": []})
            return True
        if name == "session":
            request.result(
                {
                    "ok": True,
                    "kind": "session",
                    "text": "session",
                    "session": "local",
                    "project": None,
                    "questions": [],
                }
            )
            return True
        if name == "tasks":
            request.result({"ok": True, "tasks": []})
            return True
        if name == "status":
            request.result(
                {"ok": True, "release": {"version": "0.5.0", "state": "open"}}
            )
            return True
        if name == "use":
            key = str(params.get("project") or "")
            request.result(
                {
                    "ok": True,
                    "session": "local",
                    "project": {"id": key, "name": key},
                }
            )
            return True
        if name == "say":
            text = str(params.get("text") or "")
            with self.scripts_lock:
                self.said.append(text)
                index = len(self.said) - 1
                steps = list(self.scripts[index]) if index < len(self.scripts) else []
            for step in steps:
                if "sleep" in step:
                    deadline = time.monotonic() + float(step["sleep"])
                    while time.monotonic() < deadline:
                        if request.interrupted.is_set():
                            request.error("interrupted", "the request was interrupted")
                            return True
                        time.sleep(0.01)
                elif "text" in step:
                    request.output({"kind": "text", "text": step["text"]})
                elif "action" in step:
                    request.output(dict(step["action"]))
                elif "question" in step:
                    request.output(dict(step["question"]))
                elif "error" in step:
                    code, message = step["error"]
                    request.error(str(code), str(message))
                    return True
                elif "final" in step:
                    request.result(dict(step["final"]))
                    return True
            request.result({"ok": True, "reply": ""})
            return True
        if name == "command":
            request.send_frame(
                {
                    "type": "output",
                    "stream": "stdout",
                    "data": json.dumps(
                        {"ok": True, "text": "the command output"},
                        ensure_ascii=False,
                    ),
                }
            )
            request.result({"exit_code": 0})
            return True
        request.result({"ok": True})
        return True

    # -- session helpers -------------------------------------------------

    def open(self) -> None:
        self.screen = Screen(*self.size)
        self.session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            self.store,
            self.screen,
            self.screen,
            terminal=Terminal(self.screen, self.screen, size=self.size),
            place=str(self.home),
        )
        self.addCleanup(close_session, self.session)
        self.session.resolve_active_project()
        self.session.refresh()
        self.session.paint()

    def shown(self) -> str:
        return self.screen.text()

    def owners(self):
        return [
            block.text
            for block in self.session.composition.blocks
            if block.role == "owner"
        ]

    def resize(self, columns: int, lines: int) -> None:
        self.session.terminal.size_override = (columns, lines)
        self.screen.display.resize(columns, lines)
        self.session.paint()


class SentMessageVisibilityTest(VisibilityCase):
    """WP1: the sent message is on screen from sending until its output."""

    def test_a_sent_message_is_visible_from_sending_until_its_output(self) -> None:
        message = "show this message at once and keep it there"
        self.script(
            [
                {"sleep": 0.8},
                {"text": "the delayed output"},
                {"final": {"ok": True}},
            ]
        )
        self.open()
        self.session.submit(message)

        self.assertEqual(self.session.composer.text(), "")
        self.assertIn(message, self.shown())
        self.assertNotIn("the delayed output", self.shown())

        saw_output = False
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            shown = self.shown()
            self.assertIn(message, shown, shown)
            if "the delayed output" in shown:
                saw_output = True
                break
            time.sleep(0.01)
        self.assertTrue(saw_output, self.shown())
        self.assertTrue(self.session.wait_for_idle(20))
        self.assertIn(message, self.shown())

    def test_a_waiting_message_stays_visible_through_every_screen_activity(
        self,
    ) -> None:
        first = "the first request"
        second = "the message waiting behind it"
        self.script(
            [
                {"sleep": 0.6},
                {
                    "action": {
                        "kind": "action",
                        "id": "call-1",
                        "tool": "read_file",
                        "target": "src/app.py",
                        "state": "started",
                    }
                },
                {"sleep": 0.8},
                {"text": "the first answer"},
                {"final": {"ok": True}},
            ],
            [
                {"sleep": 0.4},
                {"text": "the second output"},
                {"final": {"ok": True}},
            ],
        )
        self.open()
        self.session.submit(first)
        self.assertTrue(wait_for(lambda: self.session.active))
        self.session.submit(second)

        self.assertIn(second, self.shown())
        self.assertNotIn("the second output", self.shown())

        # A redraw of the working state.
        self.session.sync_work()
        self.session.paint()
        self.assertIn(second, self.shown())

        # A periodic state read.
        self.session.refresh()
        self.assertIn(second, self.shown())

        # An update of the current-action indicator.
        self.assertTrue(
            wait_for(lambda: "read_file src/app.py" in self.shown()),
            self.shown(),
        )
        self.assertIn(second, self.shown())

        # A question arriving and leaving.
        self.session.keep_question(
            {
                "kind": "question",
                "id": "q-1",
                "text": "which database should the service use?",
                "options": [{"id": "sqlite", "label": "SQLite"}],
            },
            owner=None,
        )
        self.session.paint()
        self.assertIn(second, self.shown())
        self.assertIn("which database", self.shown())

        # Opening and closing the task list.
        self.session.composition.set_task_view(
            {
                "mode": "list",
                "entries": [],
                "index": 0,
                "empty": "task_list_empty",
                "detail_scroll": 0,
            }
        )
        self.session.paint()
        self.assertIn(second, self.shown())
        self.session.composition.set_task_view(None)
        self.session.clear_questions()
        self.session.paint()
        self.assertIn(second, self.shown())

        # Resizing the window and back.
        self.resize(70, 26)
        self.assertIn(second, self.shown())
        self.resize(*self.size)
        self.assertIn(second, self.shown())

        # Typing the next message into the input window.
        for character in "next":
            self.session.dispatch(Key("char", character))
        self.assertEqual(self.session.composer.text(), "next")
        self.assertIn(second, self.shown())

        saw_first = False
        saw_second = False
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            shown = self.shown()
            self.assertIn(second, shown, shown)
            if "the first answer" in shown:
                saw_first = True
            if "the second output" in shown:
                saw_second = True
                break
            time.sleep(0.01)
        self.assertTrue(saw_first, self.shown())
        self.assertTrue(saw_second, self.shown())
        self.assertTrue(self.session.wait_for_idle(20))
        self.assertIn(second, self.shown())
        self.assertEqual(self.owners(), [first, second])


class QueuedFailureAndCommandTest(VisibilityCase):
    """WP2: ordering, bad endings and forwarded commands keep the message."""

    def test_two_messages_sent_before_the_first_answer_are_visible_in_order(
        self,
    ) -> None:
        first = "the first message of the pair"
        second = "the second message of the pair"
        self.script(
            [
                {"sleep": 1.0},
                {"text": "answer one"},
                {"final": {"ok": True}},
            ],
            [
                {"sleep": 0.4},
                {"text": "answer two"},
                {"final": {"ok": True}},
            ],
        )
        self.open()
        self.session.submit(first)
        self.assertTrue(wait_for(lambda: self.session.active))
        self.session.submit(second)

        shown = self.shown()
        self.assertIn(first, shown)
        self.assertIn(second, shown)
        self.assertLess(shown.index(first), shown.index(second))

        saw_one = False
        saw_two = False
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            shown = self.shown()
            self.assertIn(first, shown, shown)
            self.assertIn(second, shown, shown)
            if "answer one" in shown:
                saw_one = True
            if "answer two" in shown:
                saw_two = True
                break
            time.sleep(0.01)
        self.assertTrue(saw_one, self.shown())
        self.assertTrue(saw_two, self.shown())
        self.assertTrue(self.session.wait_for_idle(20))

        self.assertEqual(self.owners(), [first, second])
        text = self.shown()
        self.assertEqual(text.count("you " + first), 1, text)
        self.assertEqual(text.count("you " + second), 1, text)

        self.assertEqual(len(self.said), 2)
        self.assertEqual(self.said[0], first)
        self.assertEqual(self.said[1].split("\n\n", 1)[0], second)
        self.assertIn("you: " + first, self.said[1])
        self.assertNotIn("you: " + second, self.said[1])

    def test_a_failed_request_keeps_its_message_with_the_failure(self) -> None:
        message = "a message the model cannot answer"
        self.script(
            [
                {
                    "error": (
                        "operation_failed",
                        "the model is unavailable",
                    )
                }
            ]
        )
        self.open()
        self.session.submit(message)
        self.assertTrue(self.session.wait_for_idle(20))
        shown = self.shown()
        self.assertIn(message, shown)
        self.assertIn("failed:", shown)
        self.assertIn("the model is unavailable", shown)
        self.assertEqual(self.owners(), [message])

    def test_a_refused_request_keeps_its_message_with_the_refusal(self) -> None:
        message = "a message the engine refuses"
        self.script([{"error": ("unknown_project", "no such project")}])
        self.open()
        self.session.submit(message)
        self.assertTrue(self.session.wait_for_idle(20))
        shown = self.shown()
        self.assertIn(message, shown)
        self.assertIn("failed:", shown)
        self.assertIn("no such project", shown)
        self.assertEqual(self.owners(), [message])

    def test_an_interrupted_request_keeps_its_message_with_the_interruption(
        self,
    ) -> None:
        message = "a message interrupted before any output"
        self.script(
            [
                {"sleep": 5.0},
                {"text": "never shown"},
                {"final": {"ok": True}},
            ]
        )
        self.open()
        self.session.submit(message)
        self.assertTrue(wait_for(lambda: self.session.active))
        self.assertIn(message, self.shown())
        self.session.interrupt()
        self.assertTrue(self.session.wait_for_idle(20))
        shown = self.shown()
        self.assertIn(message, shown)
        self.assertIn("(interrupted", shown)
        self.assertNotIn("never shown", shown)
        self.assertEqual(self.owners(), [message])

    def test_a_forwarded_command_stays_visible_until_its_output_appears(self) -> None:
        first = "the earlier request"
        self.script(
            [
                {"sleep": 1.0},
                {"text": "the first answer"},
                {"final": {"ok": True}},
            ]
        )
        self.open()
        self.session.submit(first)
        self.assertTrue(wait_for(lambda: self.session.active))
        for character in "/pause":
            self.session.dispatch(Key("char", character))
        self.session.dispatch(Key("enter"))
        self.assertEqual(self.session.composer.text(), "")
        self.assertIn("/pause", self.shown())

        saw_command_output = False
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            shown = self.shown()
            self.assertIn("/pause", shown, shown)
            if "the command output" in shown:
                saw_command_output = True
                break
            time.sleep(0.01)
        self.assertTrue(saw_command_output, self.shown())
        self.assertTrue(self.session.wait_for_idle(20))
        shown = self.shown()
        self.assertIn("you /pause", shown)
        self.assertIn("the command output", shown)
        self.assertEqual(shown.count("you /pause"), 1, shown)
        self.assertEqual(self.owners(), [first, "/pause"])


class OneMessagePerSendTest(VisibilityCase):
    """WP3: one owner message per send and an unchanged request."""

    def test_one_sent_message_appears_once_and_remains_after_the_output(
        self,
    ) -> None:
        message = "exactly this text, unchanged  two spaces"
        self.script(
            [
                {"sleep": 0.4},
                {"text": "the answer"},
                {"final": {"ok": True}},
            ]
        )
        self.open()
        self.session.submit(message)
        self.assertEqual(self.session.composer.text(), "")
        self.assertEqual(self.owners(), [message])
        self.assertEqual(self.shown().count(message), 1, self.shown())

        self.assertTrue(self.session.wait_for_idle(20))
        self.assertEqual(self.said, [message])
        self.assertEqual(self.owners(), [message])
        shown = self.shown()
        self.assertIn(message, shown)
        self.assertIn("the answer", shown)
        self.assertEqual(shown.count(message), 1, shown)


class InterleavedEntryTest(VisibilityCase):
    """Entries written between sending and starting never strand the answer."""

    def test_the_placed_answer_survives_an_entry_written_after_the_message(
        self,
    ) -> None:
        self.open()
        composition = self.session.composition
        composition.add_owner("the sent message")
        composition.add_activity(["reported before the answer started"])
        answer = composition.add_answer(interactive.LIVE)
        composition.append_text("the answer text")
        composition.finish(interactive.DONE)
        agents = [block for block in composition.blocks if block.role == "agent"]
        self.assertEqual(agents, [answer])
        self.assertEqual(answer.state, interactive.DONE)
        self.assertIs(composition.last_block(), answer)
        self.assertIsNone(composition.live())

    def test_a_waiting_message_keeps_its_answer_after_interleaved_entries(
        self,
    ) -> None:
        self.open()
        composition = self.session.composition
        waiting = composition.add_owner("the waiting message", waiting=True)
        composition.add_activity(["reported while the message waited"])
        waiting.waiting = False
        answer = composition.add_answer(interactive.LIVE)
        composition.append_text("the queued answer")
        composition.finish(interactive.DONE)
        self.assertEqual(
            [block.role for block in composition.blocks],
            ["activity", "owner", "agent"],
        )
        self.assertEqual(answer.state, interactive.DONE)
        self.assertIs(composition.last_block(), answer)

    def test_an_entry_written_before_the_request_starts_keeps_the_session_live(
        self,
    ) -> None:
        message = "the message while an entry arrives"
        self.script(
            [
                {"sleep": 0.3},
                {"text": "the answer after the entry"},
                {"final": {"ok": True}},
            ]
        )
        self.open()
        with self.session.state_lock:
            self.session.submit(message)
            self.session.composition.add_activity(["an entry before work starts"])
        self.assertTrue(self.session.wait_for_idle(20))
        agents = [
            block for block in self.session.composition.blocks if block.role == "agent"
        ]
        self.assertEqual(len(agents), 1)
        self.assertEqual(agents[0].state, interactive.DONE)
        self.assertIsNone(self.session.composition.live())
        shown = self.shown()
        self.assertIn(message, shown)
        self.assertIn("the answer after the entry", shown)
        self.assertEqual(shown.count(message), 1, shown)


class BoundedWaitingRowsTest(unittest.TestCase):
    """Waiting messages never push the input frame or the block off the screen."""

    LABELS = {
        "dialog": "dialog",
        "answer": "answer",
        "state": "state",
        "you": "you",
        "interrupted": "(interrupted)",
        "above": "… %d earlier lines",
        "failed": "(the answer failed)",
    }
    WIDTH = 40
    HEIGHT = 12

    def composition(self) -> screen.Composition:
        comp = screen.Composition(dict(self.LABELS), markup.RAW)
        comp.set_block(
            [
                "project: acme · release: 0.16.0 · stage: coding · tasks: 1 of 3 finished",
                "task: t-2 write the docs · stage: coding",
            ]
        )
        return comp

    def paint(self, comp: screen.Composition):
        display = Display(self.WIDTH, self.HEIGHT)
        painter = screen.ScreenPainter(display.write, self.WIDTH)
        painter.paint(comp, self.WIDTH, self.HEIGHT, "typed", "forgel> ", 6)
        return painter, display

    def waiting_room(self) -> int:
        return self.HEIGHT - 1 - screen.BLOCK_ROWS - screen.INPUT_MIN_ROWS

    def assert_frame_keeps_its_place(self, painter, comp) -> None:
        region = painter.region
        self.assertLessEqual(len(region), self.HEIGHT, region)
        block = comp.block_lines(self.WIDTH)
        self.assertEqual(len(block), screen.BLOCK_ROWS)
        self.assertEqual(region[-screen.BLOCK_ROWS:], block)
        bottom_index = len(region) - screen.BLOCK_ROWS - 1
        bottom = region[bottom_index]
        self.assertTrue(bottom.startswith(screen.INPUT_BOTTOM_LEFT), bottom)
        self.assertTrue(bottom.endswith(screen.INPUT_BOTTOM_RIGHT), bottom)
        tops = [
            index
            for index, row in enumerate(region)
            if row.startswith(screen.INPUT_TOP_LEFT)
        ]
        self.assertEqual(len(tops), 1, region)
        self.assertGreaterEqual(bottom_index - tops[0] + 1, screen.INPUT_MIN_ROWS)
        row, _column = painter.caret
        self.assertGreater(row, tops[0])
        self.assertLess(row, bottom_index)

    def assert_display_shows_the_frame(self, display, comp) -> None:
        self.assertEqual(display.history, [])
        rows = [
            screen.STYLE.sub("", "".join(row)).rstrip()
            for row in display.rows
        ]
        block = [
            screen.STYLE.sub("", row).rstrip()
            for row in comp.block_lines(self.WIDTH)
        ]
        bottoms = [
            index
            for index, row in enumerate(rows)
            if row.startswith(screen.INPUT_BOTTOM_LEFT)
            and row.endswith(screen.INPUT_BOTTOM_RIGHT)
        ]
        self.assertEqual(len(bottoms), 1, rows)
        bottom = bottoms[0]
        self.assertEqual(
            rows[bottom + 1:bottom + 1 + screen.BLOCK_ROWS],
            block,
            rows,
        )
        for row in rows[bottom + 1 + screen.BLOCK_ROWS:]:
            self.assertEqual(row, "", rows)

    def test_a_queued_message_longer_than_the_window_keeps_the_frame_and_block(
        self,
    ) -> None:
        comp = self.composition()
        message = " ".join("word%d" % index for index in range(120))
        comp.add_owner(message, waiting=True)
        full = comp.waiting_lines(self.WIDTH)
        self.assertGreater(len(full), self.HEIGHT)

        painter, display = self.paint(comp)
        self.assert_frame_keeps_its_place(painter, comp)
        self.assert_display_shows_the_frame(display, comp)
        waiting_room = self.waiting_room()
        self.assertEqual(painter.region[:waiting_room], full[-waiting_room:])

    def test_several_queued_messages_longer_than_the_window_keep_the_frame_and_block(
        self,
    ) -> None:
        comp = self.composition()
        messages = [
            "queued message %d " % index
            + " ".join("part%d_%d" % (index, part) for part in range(40))
            for index in range(3)
        ]
        for message in messages:
            comp.add_owner(message, waiting=True)
        full = comp.waiting_lines(self.WIDTH)
        self.assertGreater(len(full), self.HEIGHT)

        painter, display = self.paint(comp)
        self.assert_frame_keeps_its_place(painter, comp)
        self.assert_display_shows_the_frame(display, comp)
        waiting_room = self.waiting_room()
        self.assertEqual(painter.region[:waiting_room], full[-waiting_room:])
        self.assertIn(
            "part2_39",
            "".join(row.strip() for row in painter.region),
        )


if __name__ == "__main__":
    unittest.main()
