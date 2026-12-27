"""The screen laid out again after the terminal window changes size.

The client is observed through a terminal whose window changes size, as
dragging its edge does: a cell that no longer fits the window is no longer on
it, and a row the window no longer shows belongs to the terminal's scrollback.
What the client lays out again is its live part — the working-state section,
the question, the commands offered and the framed input window — and the whole
of it is laid out for the size the window has now, with nothing of the previous
layout left anywhere on the screen.
"""

from __future__ import annotations

import fcntl
import os
import pty
import struct
import sys
import tempfile
import termios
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

PROMPT = "forgel> "

# What the agent's answer says, word by word, so a word written twice or lost
# is read from the screen.
ANSWER_WORDS = (
    "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima "
    "mike november oscar papa quebec romeo sierra tango"
)

# The startup identity, small enough to fit the widths the tests use.
IDENTITY = ("F O R G E L", "engine 9.9.9", "forgel-code 9.9.9")

# A question the agent asks, as the session draws it.
QUESTION = {
    "questions": [
        {
            "text": "which database should the service use?",
            "options": [
                {"label": "Postgres", "description": "the managed instance"},
                {"label": "SQLite", "description": "one file beside the code"},
            ],
        }
    ],
    "position": 1,
    "total": 1,
    "choice": 1,
    "checked": [],
    "text": "",
    "required": False,
}

# The commands the engine offers after a slash, as the session draws them.
SUGGESTIONS = {"entries": ["status", "retry"], "index": 1}


class Window(Display):
    """A terminal whose window changes size, as dragging its edge does."""

    def resize(self, columns: int, lines: int) -> None:
        columns, lines = max(1, columns), max(1, lines)
        self.rows = [self._cells(row, columns) for row in self.rows]
        self.columns = columns
        self.column = min(self.column, columns - 1)
        # A window that loses height drops the rows below the cursor first;
        # only when the cursor itself would leave the window do the rows above
        # it go to the terminal's own scrollback.
        while len(self.rows) > lines and self.row >= lines:
            self.history.append("".join(self.rows[0]).rstrip())
            self.rows.pop(0)
            self.row -= 1
        del self.rows[lines:]
        while len(self.rows) < lines:
            self.rows.append([" "] * columns)
        self.lines = lines
        self.row = min(self.row, lines - 1)

    @staticmethod
    def _cells(row: list, columns: int) -> list:
        cells = list(row[:columns])
        cells.extend([" "] * (columns - len(cells)))
        return cells


def labels() -> dict:
    """The session's own wording for the screen."""
    return interactive._screen_labels("en")


def plain(row: str) -> str:
    """One drawn row without the styling that takes no cells of its own."""
    return screen.STYLE.sub("", row)


def rows_of(display: Window) -> list:
    """The rows the screen shows now."""
    return ["".join(row).rstrip() for row in display.rows]


def shown(display: Window) -> list:
    """Every row the terminal holds, the rows that scrolled off above them first."""
    return list(display.history) + rows_of(display)


def marks(rows: list, mark: str) -> list:
    """The rows that open with ``mark``."""
    return [index for index, row in enumerate(rows) if plain(row).startswith(mark)]


def composition(colour: bool = False) -> screen.Composition:
    comp = screen.Composition(labels(), markup.COLOUR if colour else markup.RAW)
    comp.set_work(["state: ready for the next message"], ["project: one"])
    comp.set_section(["in progress: t-2 the resize", "queued 1, next: t-3 more"])
    comp.set_block(
        [
            "project: one · release: 0.9.0 · stage: coding · tasks: 1 of 3 finished",
            "task: t-2 the resize · stage: coding",
        ]
    )
    comp.add_owner("an earlier question")
    comp.add_answer()
    comp.append_text("an answer that was already written out and stays as it is")
    comp.finish(screen.DONE)
    return comp


def painted(comp, columns=56, height=18, text="", caret=0, identity=()):
    """A screen painted once, and the painter that holds it."""
    display = Window(columns, height)
    painter = screen.ScreenPainter(display.write, columns, identity=identity)
    painter.paint(comp, columns, height, text, PROMPT, caret)
    return display, painter


def resized(display, painter, comp, columns, height, text="", caret=0):
    """The window changed size and the session draws its screen again."""
    display.resize(columns, height)
    painter.paint(comp, columns, height, text, PROMPT, caret)


def damaged(display, rows: dict) -> None:
    """Put rows on the screen that a previous layout left behind."""
    for index, text in rows.items():
        display.rows[index] = list((text + " " * display.columns)[:display.columns])


class Painted(unittest.TestCase):
    """A test that reads the window the session drew."""

    def window(self, display, width=None) -> tuple:
        """The screen as one framed window, and the rows of its borders.

        The window has one border above and one below, every row between them
        is a row of the message framed on both sides and exactly as wide as the
        window, and nothing is left on the screen below the closing border.
        """
        width = width if width is not None else display.columns
        rows = rows_of(display)
        tops = marks(rows, screen.INPUT_TOP_LEFT)
        bottoms = marks(rows, screen.INPUT_BOTTOM_LEFT)
        self.assertEqual(
            len(tops), 1, "the window has no single border above:\n%s" % "\n".join(rows)
        )
        self.assertEqual(
            len(bottoms),
            1,
            "the window has no single border below:\n%s" % "\n".join(rows),
        )
        top, bottom = tops[0], bottoms[0]
        self.assertGreater(bottom, top, "the closing border is not below the window")
        for index in range(top, bottom + 1):
            self.assertEqual(
                screen.visible_width(rows[index]),
                width,
                "row %d of the window is not as wide as it:\n%s"
                % (index, "\n".join(rows)),
            )
        for row in rows[top + 1:bottom]:
            self.assertTrue(
                plain(row).startswith(screen.INPUT_SIDE),
                "a row of the window is not framed on its left: %r" % row,
            )
            self.assertTrue(
                plain(row).endswith(screen.INPUT_SIDE),
                "a row of the window is not framed on its right: %r" % row,
            )
        for index, row in enumerate(rows[bottom + 1:]):
            if index >= screen.BLOCK_ROWS:
                self.assertEqual(
                    row.strip(),
                    "",
                    "something is left below the window: %r" % row,
                )
                continue
            # The block keeps its two rows directly below the window: no frame
            # character and no row of a previous layout stands among them.
            self.assertNotIn(
                screen.INPUT_SIDE,
                plain(row),
                "a frame character is left below the window: %r" % row,
            )
            self.assertNotIn(screen.INPUT_BOTTOM_LEFT, row)
            self.assertNotIn(screen.INPUT_TOP_LEFT, row)
        return rows, top, bottom

    def no_residue(self, display) -> tuple:
        """No row of a previous layout is left anywhere on the screen."""
        rows, top, bottom = self.window(display)
        sides = [i for i, row in enumerate(rows) if screen.INPUT_SIDE in plain(row)]
        self.assertEqual(
            sides,
            list(range(top + 1, bottom)),
            "a frame or a row of a previous layout is left on the screen:\n%s"
            % "\n".join(rows),
        )
        return rows, top, bottom

    def message(self, display) -> str:
        """The text in the input window, its frame and its wrap set aside."""
        rows, top, bottom = self.window(display)
        body = " ".join(plain(row)[1:-1] for row in rows[top + 1:bottom])
        body = " ".join(body.split())
        if body.startswith(PROMPT.strip()):
            body = body[len(PROMPT.strip()):].strip()
        return body

    def composed(self, display) -> str:
        """The text in the input window as one line, its wrap set aside."""
        return "".join(self.message(display).split())


class NewSizeTest(Painted):
    """Work package 1: the screen is laid out again for the size it now has."""

    def test_a_narrower_window_is_laid_out_for_its_width(self) -> None:
        comp = composition()
        display, painter = painted(comp, 56, 18, "half a sentence", 14)
        resized(display, painter, comp, 30, 18, "half a sentence", 14)

        self.no_residue(display)
        self.assertEqual(self.composed(display), "halfasentence")

    def test_a_wider_window_is_laid_out_for_its_width(self) -> None:
        comp = composition()
        display, painter = painted(comp, 30, 18, "half a sentence", 14)
        resized(display, painter, comp, 64, 18, "half a sentence", 14)

        self.no_residue(display)
        self.assertEqual(self.composed(display), "halfasentence")

    def test_a_taller_window_is_laid_out_for_its_height(self) -> None:
        comp = composition()
        display, painter = painted(comp, 56, 18, "typed", 5)
        resized(display, painter, comp, 56, 30, "typed", 5)

        rows, top, bottom = self.no_residue(display)
        self.assertLess(bottom, 30)
        # The window stands under the dialogue: no empty band between them.
        self.assertTrue(rows[top - 1].strip(), "a band was left above the window")

    def test_a_shorter_window_is_laid_out_for_its_height(self) -> None:
        comp = composition()
        display, painter = painted(comp, 56, 18, "typed", 5)
        resized(display, painter, comp, 56, 12, "typed", 5)

        rows, top, bottom = self.no_residue(display)
        self.assertLess(bottom, 12, "the window is not drawn inside the new height")
        self.assertTrue(rows[top - 1].strip(), "a band was left above the window")

    def test_a_resize_draws_the_window_again_even_when_its_text_is_the_same(self) -> None:
        comp = composition()
        display, painter = painted(comp, 40, 18, "typed", 5)
        _rows, top, bottom = self.window(display)
        # The window's own rows as the terminal held them before the resize:
        # the client has to lay them out again at the size the window has now.
        damaged(display, {top: screen.INPUT_RULE * 40, bottom: "┌" + "─" * 39})
        resized(display, painter, comp, 40, 22, "typed", 5)

        self.window(display)
        self.assertEqual(self.composed(display), "typed")

    def test_a_resize_clears_what_a_previous_layout_left_below_the_window(self) -> None:
        comp = composition()
        display, painter = painted(comp, 40, 18, "typed", 5)
        _rows, _top, bottom = self.window(display)
        # An earlier layout left its frame under the window.
        damaged(
            display,
            {
                bottom + 1: "│ forgel> an earlier row │",
                bottom + 2: screen.INPUT_BOTTOM_LEFT + "─" * 24 + "┘",
            },
        )
        resized(display, painter, comp, 40, 20, "typed", 5)

        self.no_residue(display)
        self.assertEqual(self.composed(display), "typed")

    def test_a_shorter_window_lays_out_an_answer_that_is_still_arriving(self) -> None:
        comp = screen.Composition(labels())
        display = Window(40, 20)
        painter = screen.ScreenPainter(display.write, 40)
        comp.set_work(["state: the agent is working"])
        comp.add_answer()
        comp.append_text("the answer is arriving word by word and stays on the line")
        painter.paint(comp, 40, 20, "", PROMPT, 0)

        # The window loses height while the answer is still being written.
        resized(display, painter, comp, 40, 16, "", 0)
        comp.append_text(" and it goes on after the window became shorter")
        painter.paint(comp, 40, 16, "", PROMPT, 0)

        self.no_residue(display)
        words = " ".join(shown(display)).split()
        for word in ("arriving", "shorter"):
            self.assertEqual(words.count(word), 1, words)
        self.assertLess(words.index("stays"), words.index("shorter"))

    def test_a_resize_while_an_answer_arrives_writes_no_row_twice(self) -> None:
        words = ANSWER_WORDS.split()
        comp = screen.Composition(labels())
        display = Window(40, 20)
        written: list = []
        painter = screen.ScreenPainter(
            lambda text: (written.append(text), display.write(text))[1], 40
        )
        comp.set_work(["state: the agent is working"])
        comp.add_answer()
        comp.append_text(" ".join(words[:8]))
        painter.paint(comp, 40, 20, "", PROMPT, 0)

        written.clear()
        display.resize(26, 20)
        painter.paint(comp, 26, 20, "", PROMPT, 0)
        resized_writes = " ".join("".join(written).split())
        for word in words[:8]:
            self.assertNotIn(
                word,
                resized_writes,
                "a row the answer had written was written again: %r\n%s"
                % (word, resized_writes),
            )

        comp.append_text(" " + " ".join(words[8:]))
        written.clear()
        painter.paint(comp, 26, 20, "", PROMPT, 0)
        self.no_residue(display)
        later = " ".join("".join(written).split())
        # What the answer already said before the resize is not written again;
        # what it says next is written at the new width, once.
        for word in words[:8]:
            self.assertNotIn(word, later, "a written word came again: %r\n%s"
                             % (word, later))
        self.assertIn("romeo sierra tango", later)

        on_screen = " ".join(shown(display)).split()
        for word in words:
            self.assertLessEqual(
                on_screen.count(word), 1, "a word is shown twice: %r" % word
            )
        order = [on_screen.index(word) for word in words if word in on_screen]
        self.assertEqual(order, sorted(order), on_screen)

    def test_a_resize_while_waiting_for_input_keeps_the_window_usable(self) -> None:
        comp = composition()
        text = "a message being composed"
        display, painter = painted(comp, 56, 18, text, len(text))
        resized(display, painter, comp, 34, 18, text, len(text))

        self.no_residue(display)
        self.assertEqual(self.composed(display), "".join(text.split()))
        # The caret stands inside the window, after the text being composed.
        _rows, top, bottom = self.window(display)
        self.assertGreater(display.row, top)
        self.assertLess(display.row, bottom)


class NoResidueTest(Painted):
    """Work package 2: a resize leaves nothing of the previous layout behind."""

    def test_the_bottom_of_the_screen_holds_the_closing_border_and_the_block(
        self,
    ) -> None:
        comp = composition()
        for columns, height in ((40, 16), (64, 24), (40, 12), (56, 18)):
            display, painter = painted(comp, 56, 18, "typed", 5)
            resized(display, painter, comp, columns, height, "typed", 5)

            rows, _top, bottom = self.no_residue(display)
            self.assertTrue(
                plain(rows[bottom]).startswith(screen.INPUT_BOTTOM_LEFT),
                "the closing border is not under the window: %r" % (rows[bottom],),
            )
            below = [row for row in rows[bottom + 1:] if row.strip()]
            self.assertEqual(
                len(below),
                screen.BLOCK_ROWS,
                "the last rows of the screen are not the block's two rows:\n%s"
                % "\n".join(rows),
            )
            self.assertTrue(plain(below[0]).startswith("project: "), below[0])
            self.assertTrue(plain(below[-1]).startswith("task: "), below[-1])

    def test_no_row_of_the_previous_layout_survives_a_resize(self) -> None:
        comp = composition()
        display, painter = painted(comp, 64, 20, "typed", 5)
        before = set(rows_of(display))

        resized(display, painter, comp, 26, 20, "typed", 5)
        rows, _top, _bottom = self.no_residue(display)
        # Rows that only the previous width could hold are gone, not kept
        # beside the window of the new width.
        stayed = [row for row in set(rows) & before if screen.visible_width(row) > 26]
        self.assertEqual(stayed, [], "a row of the previous layout stayed:\n%s"
                         % "\n".join(rows))

    def test_the_caret_rests_inside_the_input_window(self) -> None:
        comp = composition()
        text = "the words being composed"
        display, painter = painted(comp, 56, 18, text, 10)
        for columns, height in ((30, 18), (70, 22), (36, 16)):
            resized(display, painter, comp, columns, height, text, 10)

            _rows, top, bottom = self.no_residue(display)
            self.assertGreater(display.row, top, "the caret is not in the window")
            self.assertLess(display.row, bottom, "the caret is not in the window")
            self.assertGreaterEqual(display.column, 2)
            self.assertLessEqual(display.column, columns - 2)


class PresentationTest(Painted):
    """Work package 3: what the screen showed before a resize it still shows."""

    def test_the_regions_keep_their_colours_and_the_window_its_border(self) -> None:
        comp = composition(colour=True)
        display = Window(56, 18)
        drawn: list = []
        painter = screen.ScreenPainter(
            lambda text: (drawn.append(text), display.write(text))[1], 56
        )
        painter.paint(comp, 56, 18, "typed", PROMPT, 5)
        showing = "".join(drawn)

        drawn.clear()
        resized(display, painter, comp, 44, 18, "typed", 5)

        self.no_residue(display)
        paint = "".join(drawn)
        # The rows written once keep their region's colour on the screen.
        for region, line in (
            (screen.PROJECT_REGION, "project: one"),
            (screen.WORK_REGION, "state: ready for the next message"),
        ):
            self.assertIn(
                "\x1b[%sm%s" % (screen.REGION_CODES[region], line),
                showing,
                "the screen does not carry %r in the colour of its region" % line,
            )
        # The rows the resize draws again carry their own region's colour too.
        for region, line in (
            (screen.TASKS_REGION, "in progress: t-2 the resize"),
            (screen.INPUT_REGION, screen.INPUT_TOP_LEFT),
            (screen.INPUT_REGION, screen.INPUT_BOTTOM_LEFT),
        ):
            self.assertIn(
                "\x1b[%sm%s" % (screen.REGION_CODES[region], line),
                paint,
                "the resize drew %r without the colour of its region" % line,
            )

    def test_the_working_state_section_stays_within_two_rows(self) -> None:
        comp = composition()
        display, painter = painted(comp, 56, 18, "", 0)
        resized(display, painter, comp, 32, 18, "", 0)

        rows, _top, _bottom = self.no_residue(display)
        text = "\n".join(rows)
        self.assertEqual(text.count("in progress: t-2 the resize"), 1, text)
        self.assertIn("queued 1, next: t-3 more", text)
        section = [row for row in rows if "in progress" in row or "queued 1," in row]
        self.assertEqual(len(section), 2, "the section took more than two rows")

    def test_a_screen_with_no_project_still_says_so_after_a_resize(self) -> None:
        comp = screen.Composition(labels())
        comp.set_section(["no project selected"])
        display, painter = painted(comp, 60, 18, "", 0)
        resized(display, painter, comp, 32, 18, "", 0)

        rows, _top, _bottom = self.no_residue(display)
        self.assertIn("no project selected", "\n".join(rows))

    def test_the_completed_and_queued_counts_survive_a_resize(self) -> None:
        comp = screen.Composition(labels())
        comp.set_section(
            [
                "in progress: t-2 the resize",
                "completed 3, last: t-1 done; queued 2, next: t-3 more",
            ]
        )
        display, painter = painted(comp, 68, 22, "", 0)
        resized(display, painter, comp, 68, 14, "", 0)

        rows, _top, _bottom = self.no_residue(display)
        text = "\n".join(rows)
        for fragment in (
            "in progress: t-2",
            "completed 3",
            "t-1 done",
            "queued 2",
            "t-3 more",
        ):
            self.assertEqual(text.count(fragment), 1, (fragment, text))

    def test_the_startup_identity_is_shown_once_and_intact(self) -> None:
        comp = composition()
        display, painter = painted(comp, 60, 20, "", 0, identity=IDENTITY)
        for columns, height in ((48, 20), (60, 14), (52, 22)):
            resized(display, painter, comp, columns, height, "", 0)

        rows = shown(display)
        for line in IDENTITY:
            self.assertEqual(rows.count(line), 1, "the identity is not shown once:\n%s"
                             % "\n".join(rows))

    def test_typed_text_and_its_caret_survive_a_resize(self) -> None:
        comp = composition()
        text = "the words already typed"
        display, painter = painted(comp, 56, 18, text, 6)
        resized(display, painter, comp, 34, 18, text, 6)

        rows, _top, _bottom = self.no_residue(display)
        self.assertEqual(self.composed(display), "".join(text.split()))
        # The caret is where the owner left it: after the first six characters.
        self.assertEqual(display.column, 2 + screen.cell_width(PROMPT) + 6)
        # The resize sent nothing: the dialogue still holds the one answer.
        self.assertEqual(
            len([row for row in rows if "an answer that was already written" in row]),
            1,
        )


class RepeatedResizesTest(Painted):
    """Work package 4: resizing many times stays clean."""

    def test_a_long_series_of_resizes_leaves_one_correct_screen(self) -> None:
        comp = composition()
        display, painter = painted(comp, 56, 18, "typed words", 5)
        for columns, height in (
            (56, 12),
            (30, 12),
            (64, 24),
            (26, 14),
            (48, 16),
            (40, 18),
        ):
            resized(display, painter, comp, columns, height, "typed words", 5)

        rows, top, bottom = self.no_residue(display)
        resized_window = [plain(row) for row in rows[top:bottom + 1]]

        # The same window drawn once at that size, holding the same text, is
        # the same screen: a series of resizes converges instead of collecting.
        fresh, _painter = painted(comp, 40, 18, "typed words", 5)
        fresh_rows, fresh_top, fresh_bottom = self.no_residue(fresh)
        self.assertEqual(
            resized_window,
            [plain(row) for row in fresh_rows[fresh_top:fresh_bottom + 1]],
        )
        text = "\n".join(shown(display))
        self.assertEqual(text.count("an earlier question"), 1, text)
        self.assertEqual(text.count("in progress: t-2 the resize"), 1, text)

    def test_a_resize_writes_no_finished_row_of_the_dialogue_again(self) -> None:
        comp = composition()
        display = Window(56, 18)
        written: list = []
        painter = screen.ScreenPainter(
            lambda text: (written.append(text), display.write(text))[1], 56
        )
        painter.paint(comp, 56, 18, "typed", PROMPT, 5)
        written.clear()

        resized(display, painter, comp, 34, 18, "typed", 5)

        paint = "".join(written)
        for line in ("an earlier question", "an answer that was already written"):
            self.assertNotIn(
                line,
                paint,
                "the resize wrote a row the session had finished again:\n%s" % paint,
            )
        # Every finished row is still held exactly once, in its own order.
        rows = shown(display)
        asked = [index for index, row in enumerate(rows)
                 if "an earlier question" in row]
        answered = [index for index, row in enumerate(rows)
                    if "an answer that was already written" in row]
        self.assertEqual(len(asked), 1)
        self.assertEqual(len(answered), 1)
        self.assertLess(asked[0], answered[0])

    def test_the_earlier_dialogue_stays_in_the_scrollback(self) -> None:
        comp = screen.Composition(labels())
        comp.set_work(["state: ready for the next message"])
        for index in range(8):
            comp.add_owner("message %d" % index)
            comp.add_answer()
            comp.append_text("answer %d" % index)
            comp.finish(screen.DONE)
        display, painter = painted(comp, 56, 12, "typed", 5)
        for columns, height in ((44, 12), (60, 10), (40, 12)):
            resized(display, painter, comp, columns, height, "typed", 5)

        self.no_residue(display)
        scrollback = "\n".join(display.history)
        for index in range(3):
            self.assertIn("message %d" % index, scrollback)
        rows = shown(display)
        for index in range(8):
            self.assertEqual(
                "\n".join(rows).count("message %d" % index), 1, "message %d" % index
            )


class InteractionTest(Painted):
    """Work package 5: the redrawn screen keeps behaving as it did."""

    def test_an_open_question_and_an_open_list_survive_a_resize(self) -> None:
        comp = composition()
        comp.set_question(QUESTION)
        comp.set_suggestions(SUGGESTIONS)
        display, painter = painted(comp, 60, 24, "", 0)
        resized(display, painter, comp, 48, 24, "", 0)

        rows, _top, _bottom = self.no_residue(display)
        text = "\n".join(rows)
        self.assertIn("Postgres", text)
        self.assertIn("SQLite", text)
        # The option the owner is on is still the marked one.
        picked = [row for row in rows if "SQLite" in row][0]
        self.assertTrue(picked.startswith(screen.QUESTION_PICK), picked)
        self.assertIn("status", text)
        highlighted = [row for row in rows if "retry" in row][0]
        self.assertTrue(highlighted.startswith(screen.SUGGEST_PICK), highlighted)

    def test_typing_lands_in_the_window_after_a_resize(self) -> None:
        comp = composition()
        display, painter = painted(comp, 56, 18, "", 0)
        resized(display, painter, comp, 34, 18, "a", 1)

        self.assertIn(PROMPT + "a", "\n".join(rows_of(display)))
        self.assertEqual(display.column, 2 + screen.cell_width(PROMPT) + 1)


class TightWindowTest(Painted):
    """The live part stays inside a narrow or short screen."""

    def test_a_narrow_window_keeps_the_window_inside_the_screen(self) -> None:
        comp = composition()
        text = "the words already typed"
        for columns, height in ((18, 16), (14, 14), (12, 12), (10, 12), (8, 10), (6, 10)):
            display, painter = painted(comp, 56, 18, text, len(text))
            resized(display, painter, comp, columns, height, text, len(text))

            rows, top, bottom = self.no_residue(display)
            self.assertLess(bottom, height, "the window is drawn past the screen")
            # The frame stands whole and the text nearest the caret is inside it.
            body = "".join(
                "".join(plain(row)[1:-1].split()) for row in rows[top + 1:bottom]
            )
            self.assertTrue(body.endswith("typed"), body)
            self.assertGreater(display.row, top)
            self.assertLess(display.row, bottom)

    def test_a_window_too_narrow_for_the_prompt_keeps_its_border_and_text(self) -> None:
        comp = composition()
        text = "half a sentence"
        display, painter = painted(comp, 56, 18, text, len(text))
        resized(display, painter, comp, 12, 12, text, len(text))

        rows, top, bottom = self.no_residue(display)
        # The prompt gives way to the message, which keeps the border around it.
        self.assertNotIn(PROMPT, "\n".join(rows[top:bottom + 1]))
        body = "".join(
            "".join(plain(row)[1:-1].split()) for row in rows[top + 1:bottom]
        )
        self.assertTrue(body.endswith("sentence"), body)
        self.assertGreater(display.row, top)
        self.assertLess(display.row, bottom)

    def test_a_short_window_keeps_the_live_part_inside_the_screen(self) -> None:
        comp = composition()
        for columns, height in ((40, 10), (40, 8), (40, 6), (40, 5)):
            display, painter = painted(comp, 56, 18, "typed", 5)
            resized(display, painter, comp, columns, height, "typed", 5)

            self.no_residue(display)
            rows = rows_of(display)
            self.assertEqual(len(rows), height)
            for row in rows:
                self.assertLessEqual(screen.visible_width(row), columns, row)
            # The block keeps its two rows under the window at every height.
            self.assertIn("project: one", "\n".join(rows))

    def test_a_screen_too_short_for_the_frame_keeps_the_live_part_inside(self) -> None:
        comp = composition()
        for height in (4, 3, 2):
            display, painter = painted(comp, 40, 18, "typed", 5)
            resized(display, painter, comp, 40, height, "typed", 5)

            rows = rows_of(display)
            self.assertEqual(len(rows), height)
            for row in rows:
                self.assertLessEqual(screen.visible_width(row), 40, row)
            # The block keeps its two rows at the bottom of the screen and no
            # row of a previous layout is left anywhere on it.
            self.assertIn("project: one", "\n".join(rows))
            self.assertEqual(
                [row for row in rows if screen.INPUT_SIDE in plain(row)], []
            )

    def test_the_shortest_screen_that_holds_the_frame_keeps_it(self) -> None:
        comp = composition()
        display, painter = painted(comp, 40, 18, "typed", 5)
        resized(display, painter, comp, 24, 6, "typed", 5)

        rows = rows_of(display)
        tops = marks(rows, screen.INPUT_TOP_LEFT)
        bottoms = marks(rows, screen.INPUT_BOTTOM_LEFT)
        self.assertEqual(len(tops), 1, "\n".join(rows))
        self.assertEqual(len(bottoms), 1, "\n".join(rows))
        self.assertLess(tops[0], bottoms[0])
        for row in rows:
            self.assertLessEqual(screen.visible_width(row), 24, row)
        # No row of the previous layout is left anywhere on the screen, and
        # the block keeps its two rows under the frame.
        self.assertEqual(
            [index for index, row in enumerate(rows) if screen.INPUT_SIDE in plain(row)],
            [index for index in range(tops[0] + 1, bottoms[0])],
        )
        self.assertEqual(
            len([row for row in rows[bottoms[0] + 1:] if row.strip()]),
            screen.BLOCK_ROWS,
            "\n".join(rows),
        )
        self.assertIn("project: one", "\n".join(rows))

    def test_resizing_between_narrow_and_wide_sizes_settles_cleanly(self) -> None:
        comp = composition()
        display, painter = painted(comp, 56, 18, "typed words", 5)
        for columns, height in ((10, 8), (60, 20), (12, 6), (40, 10), (8, 12), (30, 16)):
            resized(display, painter, comp, columns, height, "typed words", 5)

        self.no_residue(display)
        self.assertEqual(self.composed(display), "typedwords")


class _Screen:
    """Output that is a terminal: what is written is drawn on its window."""

    def __init__(self, display: Window, descriptor=None) -> None:
        self.display = display
        self.written: list = []
        self.descriptor = descriptor

    def isatty(self) -> bool:
        return True

    def fileno(self) -> int:
        if self.descriptor is None:
            raise OSError("this screen has no descriptor")
        return self.descriptor

    def write(self, text: str) -> int:
        self.written.append(text)
        self.display.write(text)
        return len(text)

    def flush(self) -> None:
        pass


class SessionResizeTest(unittest.TestCase):
    """The same behaviour through the session the owner actually runs."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        saved = dict(os.environ)
        self.addCleanup(self.restore, saved)
        os.environ["NO_COLOR"] = "1"
        self.window = Window(44, 16)
        self.out = _Screen(self.window)
        self.session = interactive.InteractiveSession(
            Engine("forgel"),
            Session(Path(self.tmp.name) / "session.json"),
            self.out,
            self.out,
            terminal=Terminal(self.out, self.out, size=(44, 16)),
        )
        self.session.composition.add_owner("ask")
        self.session.composition.add_answer()
        self.session.composition.append_text("an answer that was already written")
        self.session.paint()

    def restore(self, saved: dict) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def resize(self, columns, height) -> None:
        """The window changed size and the session draws its screen again."""
        self.session.terminal.size_override = (columns, height)
        self.window.resize(columns, height)
        self.session.paint()

    def window_rows(self) -> list:
        return rows_of(self.window)

    def window_message(self) -> str:
        """The text in the input window, its frame and its wrap set aside."""
        rows = self.window_rows()
        top = marks(rows, screen.INPUT_TOP_LEFT)[0]
        bottom = marks(rows, screen.INPUT_BOTTOM_LEFT)[0]
        body = " ".join(plain(row)[1:-1] for row in rows[top + 1:bottom])
        body = " ".join(body.split())
        if body.startswith(PROMPT.strip()):
            body = body[len(PROMPT.strip()):].strip()
        return "".join(body.split())

    def test_typed_text_is_kept_and_unsent_across_a_resize(self) -> None:
        asked = len(self.session.composition.blocks)
        for key in "keep me":
            self.session.dispatch(Key("char", key))
        self.resize(30, 16)

        self.assertEqual(self.window_message(), "keepme")
        self.assertEqual(self.session.composer.text(), "keep me")
        # The resize sends nothing and adds no turn to the dialogue.
        self.assertEqual(len(self.session.composition.blocks), asked)
        rows = self.window_rows()
        self.assertEqual(len(marks(rows, screen.INPUT_TOP_LEFT)), 1, "\n".join(rows))
        self.assertEqual(len(marks(rows, screen.INPUT_BOTTOM_LEFT)), 1, "\n".join(rows))

    def test_typing_after_a_resize_lands_in_the_window(self) -> None:
        self.resize(30, 16)
        self.session.dispatch(Key("char", "a"))
        self.session.dispatch(Key("char", "b"))

        self.assertEqual(self.window_message(), "ab")
        self.assertEqual(self.session.composer.text(), "ab")

    def test_the_arrows_still_move_the_caret_inside_the_window(self) -> None:
        long = "a message long enough to take more than one row of the window"
        for key in long:
            self.session.dispatch(Key("char", key))
        self.resize(30, 16)
        rows = self.window_rows()
        top = marks(rows, screen.INPUT_TOP_LEFT)[0]
        bottom = marks(rows, screen.INPUT_BOTTOM_LEFT)[0]
        before = self.window.row

        self.session.dispatch(Key("up"))
        self.assertLess(self.window.row, before)
        self.assertGreater(self.window.row, top)
        self.session.dispatch(Key("down"))
        self.assertEqual(self.window.row, before)
        self.assertLess(self.window.row, bottom)

    def test_enter_after_a_resize_sends_the_typed_text(self) -> None:
        self.resize(30, 16)
        for key in "send this":
            self.session.dispatch(Key("char", key))

        # The request the resize left untouched runs as soon as the session
        # takes it; the test only watches what the session accepted.
        started: list = []
        self.session.start_worker = lambda: started.append(True)
        self.session.dispatch(Key("enter"))

        with self.session.queue_lock:
            queued = list(self.session.queued)
        self.assertEqual([intent.get("owner") for intent in queued], ["send this"])
        self.assertEqual(started, [True])
        self.assertEqual(self.session.composer.text(), "")
        self.assertEqual(self.window_message(), "")

    def test_scrolling_and_redrawing_after_a_resize_write_nothing(self) -> None:
        self.resize(30, 16)
        before = self.window.text()
        self.out.written.clear()

        for name in ("page-up", "page-down", "dialog-top", "dialog-bottom", "redraw"):
            self.session.dispatch(Key(name))

        # The terminal keeps its scrollback and its selection: the client
        # writes nothing for an action that is the terminal's own.
        self.assertEqual(self.out.written, [])
        self.assertEqual(self.window.text(), before)

    def test_a_resize_writes_no_finished_row_of_the_dialogue(self) -> None:
        self.out.written.clear()
        self.resize(30, 16)

        paint = "".join(self.out.written)
        self.assertNotIn("you ask", screen.STYLE.sub("", paint))
        self.assertNotIn("an answer", paint)
        rows = "\n".join(self.window_rows())
        self.assertEqual(rows.count("you ask"), 1, rows)
        self.assertEqual(rows.count("an answer that was already"), 1, rows)

    def test_an_answer_that_arrives_across_a_resize_continues_in_the_journal(self) -> None:
        self.resize(30, 16)
        self.session.composition.append_text(" and then it goes on")
        self.session.paint()

        rows = self.window_rows()
        top = marks(rows, screen.INPUT_TOP_LEFT)[0]
        earlier = [row for row in rows if "already" in row]
        later = [row for row in rows if "goes on" in row]
        self.assertEqual(len(earlier), 1, "\n".join(rows))
        self.assertEqual(len(later), 1, "\n".join(rows))
        # The answer continues above the live part, at the width it now has,
        # once, in order and without the earlier part being written again.
        self.assertLess(rows.index(earlier[0]), rows.index(later[0]))
        self.assertLess(rows.index(later[0]), top)
        self.assertLessEqual(screen.visible_width(later[0]), 30)

    def test_a_narrow_window_keeps_the_input_usable(self) -> None:
        for key in "the words already typed":
            self.session.dispatch(Key("char", key))
        self.resize(12, 12)

        rows = self.window_rows()
        top = marks(rows, screen.INPUT_TOP_LEFT)[0]
        bottom = marks(rows, screen.INPUT_BOTTOM_LEFT)[0]
        self.assertLess(bottom, 12)
        self.assertGreater(self.window.row, top)
        self.assertLess(self.window.row, bottom)
        self.assertTrue(self.window_message().endswith("typed"),
                        "\n".join(rows))

        self.session.dispatch(Key("char", "!"))
        self.assertEqual(self.session.composer.text(), "the words already typed!")
        self.assertTrue(self.window_message().endswith("typed!"),
                        "\n".join(self.window_rows()))


class RealWindowSizeTest(Painted):
    """The session follows the size the real terminal reports, at every size."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        saved = dict(os.environ)
        self.addCleanup(self.restore, saved)
        os.environ["NO_COLOR"] = "1"
        self.master, self.slave = pty.openpty()
        self.addCleanup(os.close, self.master)
        self.addCleanup(os.close, self.slave)
        self.display = Window(44, 16)
        self.set_size(44, 16)
        self.out = _Screen(self.display, self.slave)
        self.session = interactive.InteractiveSession(
            Engine("forgel"),
            Session(Path(self.tmp.name) / "session.json"),
            self.out,
            self.out,
            terminal=Terminal(self.out, self.out),
        )
        self.session.composition.add_owner("ask")
        self.session.composition.add_answer()
        self.session.composition.append_text("an answer that was already written")
        self.session.paint()

    def restore(self, saved: dict) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def set_size(self, columns: int, height: int) -> None:
        fcntl.ioctl(
            self.slave,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", height, columns, 0, 0),
        )
        self.display.resize(columns, height)

    def resize(self, columns: int, height: int) -> None:
        self.set_size(columns, height)
        self.session.paint()

    def test_the_real_terminal_size_is_not_raised_to_a_minimum(self) -> None:
        for columns, height in ((12, 8), (6, 3), (40, 16), (2, 1)):
            self.set_size(columns, height)
            self.assertEqual(self.session.terminal.size(), (columns, height))

    def test_narrow_and_short_windows_keep_one_complete_frame(self) -> None:
        text = "the words already typed"
        for key in text:
            self.session.dispatch(Key("char", key))
        expected = "".join(text.split())

        for columns, height in ((12, 8), (8, 6), (6, 5), (16, 6), (40, 16)):
            self.resize(columns, height)
            rows, top, bottom = self.no_residue(self.display)
            self.assertTrue(
                plain(rows[top]).startswith(screen.INPUT_TOP_LEFT),
                "\n".join(rows),
            )
            self.assertTrue(
                plain(rows[bottom]).startswith(screen.INPUT_BOTTOM_LEFT),
                "\n".join(rows),
            )
            for row in rows:
                self.assertLessEqual(screen.visible_width(row), columns, row)
            if height >= 10 or columns >= 40:
                self.assertEqual(self.composed(self.display), expected)
            self.assertEqual(self.session.composer.text(), text)


if __name__ == "__main__":
    unittest.main()
