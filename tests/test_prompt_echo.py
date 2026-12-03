"""Typed characters appear at the keystroke, before the session does anything else."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import interactive, screen  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from forgel_code.terminal import Terminal  # noqa: E402
from tests.display import Display  # noqa: E402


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
            Engine("forgel", 30),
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
        self.assertIn("forgel> line 34", shown)
        for index in range(35, 40):
            self.assertIn(" " * len(interactive.PROMPT) + "line %d" % index, shown)
        for line in shown.split("\n"):
            self.assertLessEqual(screen.cell_width(line), 40)

    def test_a_long_line_is_accepted_whole_and_stays_in_view(self) -> None:
        text = "x" * 5000
        self.session.dispatch(Key("paste", text))
        self.assertEqual(self.session.composer.text(), text)
        shown = self.screen.text()
        self.assertTrue(
            any(line.startswith(interactive.PROMPT + "xxx") for line in shown.split("\n"))
        )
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
            return ["state: the engine answered"]

        self.session.read_state = slow_read
        self.session.start_refreshing()
        self.addCleanup(self.session.stop_refreshing)
        self.assertTrue(entered.wait(5), "the state read never started")

        self.session.dispatch(Key("char", "a"))
        self.assertIn("forgel> a", self.screen.text())
        release.set()
        self.session.stop_refreshing()

    def test_a_settled_screen_is_not_written_again_while_the_owner_waits(self) -> None:
        settled = ["project: acme", "state: idle"]
        self.session.show_state(settled)
        self.session.paint()
        before = self.screen.getvalue()

        # A refresh beside the input that finds the same state, however often
        # it runs, adds nothing to the display.
        self.session.read_state = lambda: list(settled)
        for _ in range(5):
            self.session.idle_refresh()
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


if __name__ == "__main__":
    unittest.main()
