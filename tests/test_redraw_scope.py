"""Only the input line is drawn again; every finished row is written once.

The client is observed through a terminal that keeps every row it has shown,
including the rows that scrolled off the top, and that records the row each
erase of the screen starts on. A finished row that is erased or written over
shows up as a row whose content changed, and an erase that starts above the
input line shows where the session rewrote something it had finished.
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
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

PROMPT = "forgel> "

LABELS = {
    "dialog": "dialog",
    "answer": "answer",
    "state": "state",
    "you": "you",
    "interrupted": "(interrupted)",
    "above": "… %d earlier lines",
    "failed": "(the answer failed)",
}


class Watched(Display):
    """A terminal that keeps the row each erase of the screen starts on."""

    def __init__(self, columns: int = 40, lines: int = 16) -> None:
        super().__init__(columns, lines)
        self.erased: list = []
        self.cleared: list = []
        self.written: list = []

    def _control(self, parameters: str, final: str) -> None:
        if final == "J":
            self.erased.append(self.row)
        elif final == "K":
            self.cleared.append(self.row)
        super()._control(parameters, final)

    def _put(self, character: str) -> None:
        self.written.append(len(self.history) + self.row)
        super()._put(character)

    # -- reading --------------------------------------------------------

    def _rows(self) -> list:
        return list(self.history) + ["".join(row).rstrip() for row in self.rows]

    def input_top(self) -> int:
        """The row the input window starts on, among the rows shown now."""
        rows = ["".join(row).rstrip() for row in self.rows]
        starts = [
            index
            for index, row in enumerate(rows)
            if row.startswith(screen.INPUT_TOP_LEFT)
        ]
        return starts[-1] if starts else len(rows)

    def finished(self) -> list:
        """Every row the session finished writing, in the order it wrote them."""
        cut = len(self.history) + self.input_top()
        return [row for row in self._rows()[:cut] if row.strip()]


class Painted(unittest.TestCase):
    """A test that draws the session and watches what stays as it was."""

    def draw(self, display, painter, comp, width, height, text="", caret=0, growing=False) -> list:
        """One drawing step, asserting that no finished row was taken away.

        ``growing`` says the last row the session has written is the row of the
        answer still arriving: it may be added to, but what it held stays.
        """
        before = display.finished()
        tail = ""
        if growing and before:
            before, tail = before[:-1], before[-1]
        display.erased.clear()
        painter.paint(comp, width, height, text, PROMPT, caret)
        after = display.finished()
        self.assertEqual(
            after[: len(before)],
            before,
            "a row the session had finished writing was rewritten:\n%s"
            % "\n".join(after),
        )
        if tail:
            rest = "".join(after[len(before):])
            self.assertTrue(
                rest.startswith(tail.rstrip()),
                "what the row still being written held was taken away: %r in %r"
                % (tail, rest),
            )
        return display.erased


def composition() -> screen.Composition:
    return screen.Composition(dict(LABELS))


class FinishedRowsTest(Painted):
    """Work package 1: what the session has written stays as it was written."""

    def test_a_finished_answer_keeps_the_rows_it_was_first_shown_with(self) -> None:
        comp = composition()
        display = Watched(40, 16)
        painter = screen.ScreenPainter(display.write, 40)
        comp.add_owner("look at the entry point")
        comp.add_answer()
        comp.append_text("the answer is written once and stays")
        comp.finish(screen.DONE)
        comp.set_work(["state: ready for the next message"])
        self.draw(display, painter, comp, 40, 16)
        self.assertIn("the answer is written once and stays", "\n".join(display.finished()))

        # The session goes on: another message, another state, typed text.
        comp.add_owner("and another question")
        comp.add_answer()
        comp.append_text("a second answer")
        comp.set_work(["state: the agent is working"])
        self.draw(display, painter, comp, 40, 16, "a word", 6)

        lines = display.finished()
        self.assertEqual(lines.count("the answer is written once and stays"), 1)
        self.assertLess(
            lines.index("the answer is written once and stays"),
            lines.index("a second answer"),
            lines,
        )

    def test_an_answer_that_arrives_in_parts_appears_in_order_once(self) -> None:
        comp = composition()
        display = Watched(40, 16)
        painter = screen.ScreenPainter(display.write, 40)
        comp.add_answer()
        for piece in (
            "The entry point opens ",
            "the settings file ",
            "and hands it to the session. ",
            "The tests around it still need work.",
        ):
            comp.append_text(piece)
            self.draw(display, painter, comp, 40, 16, growing=True)

        words = " ".join(display.finished()).split()
        for word in ("opens", "settings", "hands", "session.", "tests", "work."):
            self.assertEqual(words.count(word), 1, (word, words))
        order = [words.index(word) for word in ("opens", "settings", "session.", "work.")]
        self.assertEqual(order, sorted(order), words)

    def test_every_line_of_a_session_appears_once_in_the_order_produced(self) -> None:
        comp = composition()
        display = Watched(40, 16)
        painter = screen.ScreenPainter(display.write, 40)
        comp.set_work(["state: ready for the next message"])
        for index in range(6):
            comp.add_owner("message %d" % index)
            comp.add_answer()
            comp.append_text("answer %d" % index)
            comp.finish(screen.DONE)
            self.draw(display, painter, comp, 40, 16)

        lines = display.finished()
        for index in range(6):
            self.assertEqual(lines.count("you message %d" % index), 1, lines)
            self.assertEqual(lines.count("answer %d" % index), 1, lines)
        asked = [lines.index("you message %d" % index) for index in range(6)]
        self.assertEqual(asked, sorted(asked), lines)
        answered = [lines.index("answer %d" % index) for index in range(6)]
        self.assertEqual(answered, sorted(answered), lines)


class RedrawScopeTest(Painted):
    """Work package 2: only the rows of the input line are ever rewritten."""

    def test_a_keystroke_rewrites_only_the_input_line(self) -> None:
        comp = composition()
        display = Watched(40, 16)
        painter = screen.ScreenPainter(display.write, 40)
        comp.add_owner("an earlier question")
        comp.add_answer()
        comp.append_text("an answer already written")
        comp.finish(screen.DONE)
        comp.set_work(["state: ready for the next message"])
        self.draw(display, painter, comp, 40, 16)

        top = display.input_top()
        display.written.clear()
        erased = self.draw(display, painter, comp, 40, 16, "a", 1)
        self.assertTrue(display.written, "the typed character was never drawn")
        self.assertTrue(
            all(row >= top for row in display.written),
            "a row above the input line was rewritten: %r" % (display.written,),
        )
        self.assertTrue(
            all(row >= top for row in erased),
            "a row above the input line was erased: %r" % (erased,),
        )
        self.assertIn("forgel> a", "\n".join(display._rows()))

    def test_an_input_of_several_rows_rewrites_only_its_own_rows(self) -> None:
        comp = composition()
        display = Watched(40, 24)
        painter = screen.ScreenPainter(display.write, 40)
        comp.add_owner("an earlier question")
        comp.add_answer()
        comp.append_text("an answer that is on the screen")
        comp.finish(screen.DONE)
        comp.set_work(["state: ready for the next message"])
        self.draw(display, painter, comp, 40, 24)

        text = "\n".join(
            "line %d of the message being written" % index for index in range(4)
        )
        for size in range(1, len(text) + 1, 7):
            display.cleared.clear()
            erased = self.draw(display, painter, comp, 40, 24, text[:size], size)
            top = display.input_top()
            touched = erased + display.cleared
            self.assertTrue(
                all(row >= top for row in touched),
                "a row above the input line was rewritten: %r" % (touched,),
            )
        self.assertIn("line 3 of the message", "\n".join(display._rows()))

    def test_a_growing_answer_touches_no_row_above_the_input_line(self) -> None:
        comp = composition()
        display = Watched(40, 16)
        painter = screen.ScreenPainter(display.write, 40)
        comp.add_owner("write it")
        comp.add_answer()
        comp.set_work(["state: ready for the next message"])
        self.draw(display, painter, comp, 40, 16)
        top = display.input_top()

        for piece in (
            "The entry point opens ",
            "the settings file and hands it to the session. ",
            "The tests around it still need work.",
        ):
            comp.append_text(piece)
            erased = self.draw(display, painter, comp, 40, 16, growing=True)
            self.assertTrue(
                all(row >= top for row in erased),
                "a finished row was rewritten: %r" % (erased,),
            )

    def test_an_idle_session_writes_nothing_at_all(self) -> None:
        comp = composition()
        display = Watched(40, 16)
        painter = screen.ScreenPainter(display.write, 40)
        comp.add_owner("hello")
        comp.add_answer()
        comp.append_text("an answer")
        comp.finish(screen.DONE)
        comp.set_work(["state: ready for the next message"])
        self.draw(display, painter, comp, 40, 16)

        before = display._rows()
        display.erased.clear()
        painter.paint(comp, 40, 16, "", PROMPT, 0)
        self.assertEqual(display.erased, [])
        self.assertEqual(display._rows(), before)

    def test_the_state_of_the_work_is_written_once_per_change(self) -> None:
        comp = composition()
        display = Watched(40, 16)
        painter = screen.ScreenPainter(display.write, 40)
        comp.set_work(["state: ready for the next message"])
        self.draw(display, painter, comp, 40, 16)
        self.draw(display, painter, comp, 40, 16)
        shown = "\n".join(display.finished())
        self.assertEqual(shown.count("state: ready for the next message"), 1)

        comp.set_work(["state: the agent is working"])
        self.draw(display, painter, comp, 40, 16)
        self.draw(display, painter, comp, 40, 16)
        shown = "\n".join(display.finished())
        self.assertEqual(shown.count("state: ready for the next message"), 1, shown)
        self.assertEqual(shown.count("state: the agent is working"), 1, shown)


class TerminalActionsTest(Painted):
    """Work package 3: terminal actions leave the written rows untouched."""

    def test_a_resize_rewrites_no_finished_row(self) -> None:
        comp = composition()
        display = Watched(50, 20)
        painter = screen.ScreenPainter(display.write, 50)
        comp.add_owner("an earlier question")
        comp.add_answer()
        comp.append_text("an answer that was already written out")
        comp.finish(screen.DONE)
        comp.set_work(["state: ready for the next message"])
        self.draw(display, painter, comp, 50, 20)

        display.columns = 30
        top = display.input_top()
        erased = self.draw(display, painter, comp, 30, 20, "a longer message", 16)
        self.assertTrue(
            all(row >= top for row in erased),
            "a finished row was rewritten on a resize: %r" % (erased,),
        )
        shown = "\n".join(display._rows())
        self.assertEqual(shown.count("an earlier question"), 1, shown)
        self.assertIn("forgel> a longer message", shown)

    def test_a_session_left_alone_keeps_every_row_it_shows(self) -> None:
        comp = composition()
        display = Watched(40, 16)
        painter = screen.ScreenPainter(display.write, 40)
        comp.add_owner("an earlier question")
        comp.add_answer()
        comp.append_text("an answer")
        comp.finish(screen.DONE)
        comp.set_work(["state: ready for the next message"])
        self.draw(display, painter, comp, 40, 16)
        before = display._rows()

        display.erased.clear()
        for _ in range(3):
            painter.paint(comp, 40, 16, "", PROMPT, 0)
            self.assertEqual(display.erased, [], "an idle session rewrote the screen")
        self.assertEqual(display._rows(), before)


class _Screen(io.StringIO):
    """Output that is a terminal: what is written is drawn on its display."""

    def __init__(self, display: Watched) -> None:
        super().__init__()
        self.display = display

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.display.write(text)
        return len(text)


class SessionRedrawTest(unittest.TestCase):
    """The same discipline through the session the owner actually runs."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = Path(self.tmp.name)
        saved = dict(os.environ)
        self.addCleanup(self.restore, saved)
        os.environ["NO_COLOR"] = "1"
        self.display = Watched(40, 14)
        self.screen = _Screen(self.display)
        self.session = interactive.InteractiveSession(
            Engine("forgel"),
            Session(home / "session.json"),
            self.screen,
            self.screen,
            terminal=Terminal(self.screen, self.screen, size=(40, 14)),
        )

    def restore(self, saved: dict) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def test_typing_rewrites_only_the_input_line(self) -> None:
        self.session.composition.add_owner("ask")
        self.session.composition.add_answer()
        self.session.composition.append_text("an answer that was already written")
        self.session.paint()
        top = self.display.input_top()

        self.display.erased.clear()
        self.display.written.clear()
        self.session.dispatch(Key("char", "a"))
        self.assertTrue(self.display.written, "the typed character was never drawn")
        self.assertTrue(
            all(row >= top for row in self.display.written),
            "a row above the input line was rewritten: %r"
            % (self.display.written,),
        )
        self.assertTrue(
            all(row >= top for row in self.display.erased),
            "a finished row was rewritten: %r" % (self.display.erased,),
        )
        shown = "\n".join(self.display._rows())
        self.assertIn("forgel> a", shown)
        self.assertEqual(shown.count("an answer that was already written"), 1, shown)


if __name__ == "__main__":
    unittest.main()
