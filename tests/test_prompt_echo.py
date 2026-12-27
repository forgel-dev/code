"""Typed characters appear at the keystroke, before the session does anything else."""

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

from forgel_code import interactive, screen  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from tests.fake_daemon import close_session, start_daemon  # noqa: E402
from forgel_code.terminal import Terminal  # noqa: E402
from tests.display import Display  # noqa: E402

# The stand-in engine that answers while it works, run as a child process
# exactly like the real executable.
STREAM_ENGINE = Path(__file__).resolve().parent / "stream_engine.py"


class Screen(io.StringIO):
    """Output that is a terminal: what is written is drawn on its display."""

    def __init__(self, columns: int = 40, lines: int = 12) -> None:
        super().__init__()
        self.display = Display(columns, lines)

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.display.write(text)
        return len(text)

    def text(self) -> str:
        return self.display.text()


def wait_for(predicate, timeout: float = 30.0, interval: float = 0.02) -> bool:
    """Wait until ``predicate`` holds; the engine calls are real processes."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class PromptEchoTest(unittest.TestCase):
    """A session on a terminal, with the engine reachable for nothing else."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = Path(self.tmp.name)
        saved = dict(os.environ)
        self.addCleanup(self.restore, saved)
        os.environ["NO_COLOR"] = "1"
        self.screen = Screen()
        self.session = interactive.InteractiveSession(
            Engine("forgel"),
            Session(home / "session.json"),
            self.screen,
            self.screen,
            terminal=Terminal(self.screen, self.screen, size=(40, 12)),
        )

    def restore(self, saved: dict) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def type(self, text: str) -> None:
        for character in text:
            self.session.dispatch(Key("char", character))

    def status(self) -> str:
        return [
            line
            for line in self.screen.text().split("\n")
            if line.startswith("state: ")
        ][0]

    def test_a_typed_character_is_on_the_screen_at_the_keystroke(self) -> None:
        # Nothing is asked of the engine between the key and the screen: the
        # character is drawn by the call that takes the key, so it cannot lag.
        self.session.dispatch(Key("char", "a"))
        self.assertIn("forgel> a", self.screen.text())

    def test_every_character_of_a_sentence_is_shown_as_it_is_pressed(self) -> None:
        sentence = "hello there"
        for index, character in enumerate(sentence, 1):
            self.session.dispatch(Key("char", character))
            self.assertIn(
                "forgel> " + sentence[:index],
                self.screen.text(),
                "the character %r was not shown at its keystroke" % character,
            )

    def test_characters_typed_in_quick_succession_keep_their_order(self) -> None:
        # A sequence with repeated characters: a dropped, duplicated or
        # reordered keystroke changes what the line holds.
        self.type("abcaab")
        self.assertEqual(self.session.composer.text(), "abcaab")
        self.assertIn("forgel> abcaab", self.screen.text())

    def test_editing_keys_change_the_visible_input_at_once(self) -> None:
        self.type("hello world")
        self.assertIn("forgel> hello world", self.screen.text())

        for _ in range(5):
            self.session.dispatch(Key("left"))
        self.assertEqual(self.session.composer.caret(), 6)

        self.session.dispatch(Key("backspace"))
        self.assertEqual(self.session.composer.text(), "helloworld")
        self.assertIn("forgel> helloworld", self.screen.text())

        self.session.dispatch(Key("paste", " and more"))
        self.assertEqual(self.session.composer.text(), "hello and moreworld")
        self.assertIn("forgel> hello and moreworld", self.screen.text())

        self.session.composer.remember("an earlier message")
        self.session.dispatch(Key("up"))
        self.assertEqual(self.session.composer.text(), "an earlier message")
        self.assertIn("forgel> an earlier message", self.screen.text())

    def test_typing_does_not_copy_the_session_state_again(self) -> None:
        self.session.dispatch(Key("char", "h"))
        status = self.status()
        self.assertEqual(self.screen.text().count(status), 1)

        self.type("ello")
        self.assertIn("forgel> hello", self.screen.text())
        self.assertEqual(self.screen.text().count(status), 1)

    def test_a_multi_line_paste_is_kept_whole_and_in_order(self) -> None:
        block = "\n".join("line %d" % index for index in range(40))
        self.session.dispatch(Key("paste", block))
        self.assertEqual(
            self.session.composer.text().split("\n"),
            ["line %d" % index for index in range(40)],
        )

        shown = self.screen.text()
        # The window shows the rows nearest the caret: the last lines of the
        # message, the first of them opening with the prompt.
        numbered = [
            int(row.split("line ", 1)[1].split()[0])
            for row in shown.split("\n")
            if row.startswith(screen.INPUT_SIDE) and "line " in row
        ]
        self.assertTrue(numbered, shown)
        self.assertEqual(numbered, list(range(numbered[0], 40)), shown)
        self.assertIn("forgel> line %d" % numbered[0], shown)
        for index in numbered[1:]:
            self.assertIn(" " * len(interactive.PROMPT) + "line %d" % index, shown)
        for line in shown.split("\n"):
            self.assertLessEqual(screen.cell_width(line), 40)

    def test_a_long_line_is_accepted_whole_and_stays_in_view(self) -> None:
        text = "x" * 5000
        self.session.dispatch(Key("paste", text))
        self.assertEqual(self.session.composer.text(), text)
        shown = self.screen.text()
        self.assertIn(screen.INPUT_SIDE + " " + interactive.PROMPT + "xxx", shown)
        for line in shown.split("\n"):
            self.assertLessEqual(screen.cell_width(line), 40)

    def test_typing_during_an_answer_is_shown_at_once(self) -> None:
        self.session.composition.add_owner("ask")
        self.session.composition.add_answer()
        self.session.composition.append_text("an answer that is still arriving")
        self.session.paint()

        self.session.dispatch(Key("char", "a"))
        shown = self.screen.text()
        self.assertIn("forgel> a", shown)
        self.assertIn("an answer that is still arriving", shown)

    def test_typing_is_not_held_back_by_a_state_read(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        def slow_read():
            entered.set()
            release.wait(10)
            return (["state: the engine answered"], [], [])

        self.session.read_work = slow_read
        reader = threading.Thread(target=self.session.refresh, daemon=True)
        self.addCleanup(release.set)
        reader.start()
        self.assertTrue(entered.wait(5), "the state read never started")

        self.session.dispatch(Key("char", "a"))
        self.assertIn("forgel> a", self.screen.text())
        release.set()
        reader.join(10)

    def test_a_state_read_that_finds_the_same_state_writes_nothing(self) -> None:
        settled = ["project: acme", "state: idle"]
        journal = ["project: acme", "state: idle"]
        self.session.show_state(settled, journal)
        self.session.paint()
        before = self.screen.getvalue()

        # A read that finds the state the session already shows, however often
        # it runs, adds nothing to the display.
        self.session.read_work = lambda: (list(settled), list(journal), [])
        for _ in range(5):
            self.session.refresh()
        self.session.paint()
        self.assertEqual(self.screen.getvalue(), before)
        self.assertEqual(self.screen.text().count("state: idle"), 1)

    def test_a_running_answer_adds_only_what_the_work_reports(self) -> None:
        self.session.composition.add_answer()
        self.session.composition.append_text("the first part")
        self.session.paint()
        before = self.screen.getvalue()

        # Nothing was reported, so nothing is added while the request runs.
        self.session.paint()
        self.assertEqual(self.screen.getvalue(), before)

        self.session.composition.append_text(" and the second part")
        self.session.paint()
        self.assertIn("the first part and the second part", self.screen.text())
        self.assertEqual(self.screen.text().count("the first part"), 1)


class TypingWhileTheEngineWorksTest(unittest.TestCase):
    """A session on a terminal, with a stand-in engine that answers in steps."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.script_path = self.home / "script.json"
        self.say_log = self.home / "say.log"
        saved = dict(os.environ)
        self.addCleanup(self.restore, saved)
        os.environ.clear()
        self.daemon = start_daemon(self, self.home / "engine-home")
        os.environ.update(
            {
                "NO_COLOR": "1",
                "FORGEL_HOME": str(self.daemon.home),
                "FORGEL_CODE_HOME": str(self.home / "config"),
                "STREAM_SCRIPT": str(self.script_path),
                "STREAM_SAY_LOG": str(self.say_log),
            }
        )
        self.daemon.env = dict(os.environ)
        self.screen = Screen()
        self.session = interactive.InteractiveSession(
            Engine(str(self.launcher())),
            Session(self.home / "config" / "session.json"),
            self.screen,
            self.screen,
            terminal=Terminal(self.screen, self.screen, size=(40, 12)),
        )
        self.addCleanup(close_session, self.session)

    def restore(self, saved: dict) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def launcher(self) -> Path:
        """The stand-in engine, reachable under the name the client asks for."""
        directory = self.home / "bin"
        directory.mkdir()
        launcher = directory / "forgel"
        launcher.write_text(
            '#!/bin/sh\nexec %s %s "$@"\n'
            % (shlex.quote(sys.executable), shlex.quote(str(STREAM_ENGINE))),
            encoding="utf-8",
        )
        launcher.chmod(
            launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        )
        return launcher

    def script(self, steps) -> None:
        self.script_path.write_text(json.dumps(steps), encoding="utf-8")

    def said(self):
        if not self.say_log.exists():
            return []
        return [
            json.loads(line)["text"]
            for line in self.say_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def type(self, text: str) -> None:
        """Type one character at a time, checking each is on the screen."""
        typed = ""
        for character in text:
            typed += character
            self.session.dispatch(Key("char", character))
            self.assertIn(
                "forgel> " + typed,
                self.screen.text(),
                "the character %r was not shown at its keystroke" % character,
            )

    def test_a_sentence_typed_while_an_answer_arrives_is_sent_whole(self) -> None:
        self.script(
            [
                {"text": "the answer begins "},
                {"sleep": 2.0},
                {"text": "and ends"},
                {"final": {"ok": True}},
            ]
        )
        self.session.submit("go")
        self.assertTrue(wait_for(lambda: "the answer begins" in self.screen.text()))

        self.type("hello there")
        self.assertIn("the answer begins", self.screen.text())

        self.assertTrue(self.session.wait_for_idle(30))
        # The answer went on arriving, and the sentence stayed as it was typed.
        self.assertIn("the answer begins and ends", self.screen.text())
        self.assertEqual(self.session.composer.text(), "hello there")
        self.assertIn("forgel> hello there", self.screen.text())

        self.session.dispatch(Key("enter"))
        self.assertTrue(self.session.wait_for_idle(30))
        self.assertEqual(self.said()[1].split("\n")[0], "hello there")

    def test_typing_appears_at_typing_speed_while_the_engine_is_slow(self) -> None:
        self.script([{"sleep": 4.0}, {"text": "a late answer"}, {"final": {"ok": True}}])
        self.session.submit("a slow request")
        self.assertTrue(wait_for(lambda: "a slow request" in self.screen.text()))

        self.type("while it thinks")
        self.session.dispatch(Key("enter"))

        self.assertTrue(self.session.wait_for_idle(30))
        self.assertEqual(self.said()[1].split("\n")[0], "while it thinks")
        self.assertIn("a late answer", self.screen.text())

    def test_a_failing_engine_states_the_failure_and_keeps_the_keyboard(self) -> None:
        self.script([{"sleep": 1.0}, {"exit": 1, "stderr": "the engine broke"}])
        self.session.submit("please answer")
        self.assertTrue(wait_for(lambda: "please answer" in self.screen.text()))

        self.type("still typing")
        self.assertTrue(self.session.wait_for_idle(30))

        shown = self.screen.text()
        self.assertIn("failed:", shown)
        self.assertIn("the engine broke", " ".join(shown.split()))
        self.assertIn("next step:", shown)
        self.assertEqual(self.session.composer.text(), "still typing")
        self.assertIn("forgel> still typing", shown)
        self.assertFalse(self.session.stopped, "the session ended on a failure")

        # The sentence typed while the engine failed is still sendable.
        self.session.dispatch(Key("enter"))
        self.assertTrue(self.session.wait_for_idle(30))
        self.assertEqual(self.said()[1].split("\n")[0], "still typing")

    def test_an_interrupted_answer_keeps_the_typed_input(self) -> None:
        self.script(
            [
                {"text": "the shown part "},
                {"sleep": 5.0},
                {"text": "the rest"},
                {"final": {"ok": True}},
            ]
        )
        self.session.submit("write it")
        self.assertTrue(wait_for(lambda: "the shown part" in self.screen.text()))

        self.type("kept")
        self.session.dispatch(Key("interrupt"))
        self.assertTrue(self.session.wait_for_idle(30))

        shown = self.screen.text()
        self.assertIn("(interrupted", shown)
        self.assertNotIn("the rest", shown)
        self.assertIn("forgel> kept", shown)
        self.assertFalse(self.session.stopped, "the session ended on an interrupt")

        self.script([{"text": "the next answer"}, {"final": {"ok": True}}])
        self.session.dispatch(Key("enter"))
        self.assertTrue(self.session.wait_for_idle(30))
        self.assertEqual(self.said()[1].split("\n")[0], "kept")
        self.assertIn("the next answer", self.screen.text())


if __name__ == "__main__":
    unittest.main()
