"""The screen's regions: a colour of its own for each, and a framed input window.

The interactive screen is drawn in four regions — the current project, the task
list, the current work and the input window. Each carries a colour of its own,
the colours are there on every drawing of the screen including the empty states,
the input window is enclosed by a border on every side, and a surface that shows
no colour keeps every region apart by its labels, its separators and the frame.
What the session says is unchanged: the journal is still written once, typing is
still drawn at the keystroke and scripted output stays plain.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import markup, screen  # noqa: E402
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

PROJECT = "project: acme"
WORK = ["release: 0.6.0", "state: ready for the next message"]
TASKS = [
    "in progress: t-1 add a login screen",
    "completed 2, last: t-2 write the docs",
]
NO_PROJECT = "project: none (neither the startup folder nor the engine names a project)"
EMPTY_TASKS = "no task in progress, nothing completed and nothing queued"
NO_PROJECT_TASKS = "no project selected"

# The escape that opens a line, so a drawn row's colour can be read back.
OPENS = re.compile(r"\A\x1b\[([0-9;]+)m")

CHANGE = "\n".join(
    [
        "diff --git a/src/app.py b/src/app.py",
        "--- a/src/app.py",
        "+++ b/src/app.py",
        "@@ -1,3 +1,3 @@",
        " import os",
        "-print('goodbye')",
        "+print('hello')",
    ]
)


def coloured() -> screen.Composition:
    """A composition drawn on a surface that shows colour."""
    return screen.Composition(dict(LABELS), markup.COLOUR)


def plain() -> screen.Composition:
    """A composition drawn on a surface that shows no colour."""
    return screen.Composition(dict(LABELS), markup.MARKUP)


def code(row: str) -> str:
    """The colour code a drawn row carries, or ``""`` when it carries none."""
    found = OPENS.match(row)
    return found.group(1) if found else ""


def drawn(comp: screen.Composition, width: int, height: int, text: str = "",
          caret: int = 0) -> list:
    """The live part of the screen as the session draws it."""
    lines, _cursor = comp.frame(width, height, text, PROMPT, caret)
    return lines


class RegionColourTest(unittest.TestCase):
    """Work package 1: every region is drawn in a colour of its own."""

    def test_the_four_regions_carry_four_different_colours(self) -> None:
        comp = coloured()
        comp.set_work(list(WORK), [PROJECT])
        comp.set_section(list(TASKS))
        lines = drawn(comp, 60, 20)
        project = [row for row in lines if PROJECT in row]
        work = [row for row in lines if "state: ready" in row]
        tasks = [row for row in lines if "in progress:" in row]
        window = [row for row in lines if PROMPT in row or row.startswith(
            screen.INPUT_TOP_LEFT)]
        for region in (project, work, tasks, window):
            self.assertTrue(region, "\n".join(lines))
        colours = {
            code(project[0]),
            code(work[0]),
            code(tasks[0]),
            code(window[0]),
        }
        self.assertEqual(len(colours), 4, "\n".join(lines))
        self.assertNotIn("", colours, "a region fell back to the default colour")

    def test_every_row_of_a_region_carries_that_regions_colour(self) -> None:
        comp = coloured()
        comp.set_work(list(WORK), [PROJECT])
        comp.set_section(list(TASKS))
        lines = drawn(comp, 60, 20)
        self.assertEqual(code([row for row in lines if PROJECT in row][0]), "36")
        self.assertEqual(code([row for row in lines if "release:" in row][0]), "35")
        self.assertEqual(code([row for row in lines if "state: ready" in row][0]), "35")
        self.assertEqual(code([row for row in lines if "in progress:" in row][0]), "32")
        self.assertEqual(code([row for row in lines if "completed 2" in row][0]), "32")
        for row in lines:
            if row.startswith((screen.INPUT_TOP_LEFT, screen.INPUT_BOTTOM_LEFT)) or (
                "forgel>" in row
            ):
                self.assertEqual(code(row), "33", row)

    def test_the_colours_are_still_there_after_the_work_moves(self) -> None:
        comp = coloured()
        comp.set_work(list(WORK), [PROJECT])
        comp.set_section(list(TASKS))
        before = drawn(comp, 60, 20)
        comp.set_section(
            [
                "in progress: t-3 review the release",
                "completed 2, last: t-1 add a login screen",
            ]
        )
        after = drawn(comp, 60, 20)
        moved = [row for row in after if "in progress: t-3" in row][0]
        self.assertEqual(code(moved), "32")
        self.assertNotIn("in progress: t-1", "\n".join(after))
        # Every region still shows the colour it had, none of them reverted.
        self.assertEqual(
            {code(row) for row in before if code(row) and "in progress" in row},
            {code(moved)},
        )
        self.assertEqual(
            len({code(row) for row in after if code(row)} & {"36", "32", "35", "33"}),
            4,
            "\n".join(after),
        )

    def test_the_colours_are_still_there_after_a_resize(self) -> None:
        comp = coloured()
        comp.set_work(list(WORK), [PROJECT])
        comp.set_section(list(TASKS))
        drawn(comp, 60, 20)
        narrow = drawn(comp, 40, 20)
        self.assertEqual(
            len({code(row) for row in narrow if code(row)} & {"36", "32", "35", "33"}),
            4,
            "\n".join(narrow),
        )
        for row in narrow:
            self.assertLessEqual(screen.visible_width(row), 40, row)

    def test_the_empty_states_are_drawn_in_their_own_regions_colour(self) -> None:
        comp = coloured()
        comp.set_work(list(WORK), [NO_PROJECT])
        comp.set_section([NO_PROJECT_TASKS])
        lines = drawn(comp, 60, 20)
        project = [row for row in lines if "project: none" in row]
        tasks = [row for row in lines if NO_PROJECT_TASKS in row]
        self.assertTrue(project, "\n".join(lines))
        self.assertTrue(tasks, "\n".join(lines))
        self.assertEqual(code(project[0]), "36")
        self.assertEqual(code(tasks[0]), "32")
        self.assertEqual(code([row for row in lines if "state: ready" in row][0]), "35")

    def test_an_empty_task_list_is_drawn_in_the_task_lists_colour(self) -> None:
        comp = coloured()
        comp.set_work(list(WORK), [PROJECT])
        comp.set_section([EMPTY_TASKS])
        lines = drawn(comp, 60, 20)
        self.assertEqual(code([row for row in lines if EMPTY_TASKS in row][0]), "32")

    def test_a_drawn_colour_takes_no_cells_of_its_own(self) -> None:
        comp = coloured()
        marked = comp.region_lines(screen.PROJECT_REGION, [PROJECT])
        self.assertEqual(screen.visible_width(marked[0]), len(PROJECT))
        self.assertEqual(screen.visible_width(marked[0]), screen.cell_width(PROJECT))


class FramedInputTest(unittest.TestCase):
    """Work package 2: the input window is enclosed by a visible border."""

    def test_the_input_window_is_framed_before_anything_is_typed(self) -> None:
        comp = plain()
        lines, cursor = comp.input_lines(40, "", PROMPT, 0)
        self.assertTrue(lines[0].startswith(screen.INPUT_TOP_LEFT), lines[0])
        self.assertTrue(lines[-1].startswith(screen.INPUT_BOTTOM_LEFT), lines[-1])
        self.assertTrue(lines[-1].endswith(screen.INPUT_BOTTOM_RIGHT), lines[-1])
        self.assertTrue(lines[0].endswith(screen.INPUT_TOP_RIGHT), lines[0])
        typed = lines[1:-1]
        self.assertEqual(len(typed), 1)
        for row in typed:
            self.assertTrue(row.startswith(screen.INPUT_SIDE), row)
            self.assertTrue(row.endswith(screen.INPUT_SIDE), row)
        self.assertIn(PROMPT, typed[0])
        self.assertEqual(cursor[0], 1)

    def test_the_frame_surrounds_the_text_being_typed(self) -> None:
        comp = plain()
        lines, cursor = comp.input_lines(30, "a longer message", PROMPT, 6)
        self.assertEqual(cursor[0], 1)
        self.assertIn("a longer message", lines[cursor[0]])
        self.assertTrue(lines[cursor[0] - 1].startswith(screen.INPUT_TOP_LEFT))
        self.assertTrue(lines[cursor[0] + 1].startswith(screen.INPUT_BOTTOM_LEFT))
        self.assertEqual(cursor[1], 2 + len(PROMPT) + 6)

    def test_a_message_of_several_rows_stays_inside_the_frame(self) -> None:
        comp = plain()
        text = "\n".join("line %d of the message" % index for index in range(4))
        lines, cursor = comp.input_lines(40, text, PROMPT, len(text))
        self.assertEqual(lines[0][0], screen.INPUT_TOP_LEFT)
        self.assertEqual(lines[-1][0], screen.INPUT_BOTTOM_LEFT)
        inner = lines[1:-1]
        self.assertEqual(len(inner), 4)
        for row in lines:
            self.assertEqual(screen.cell_width(row), 40, row)
        for row in inner:
            self.assertTrue(row.startswith(screen.INPUT_SIDE), row)
            self.assertTrue(row.endswith(screen.INPUT_SIDE), row)
        self.assertIn("line 0 of the message", inner[0])
        self.assertIn("line 3 of the message", inner[-1])
        self.assertLess(cursor[0], len(lines) - 1)

    def test_a_narrow_window_wraps_the_text_inside_the_frame(self) -> None:
        comp = plain()
        text = "a message wider than the window it is written in"
        lines, cursor = comp.input_lines(24, text, PROMPT, len(text))
        kept = []
        for row in lines[1:-1]:
            self.assertTrue(row.startswith(screen.INPUT_SIDE), row)
            self.assertTrue(row.endswith(screen.INPUT_SIDE), row)
            self.assertLessEqual(screen.cell_width(row), 24, row)
            kept.append(row[1:-1])
        # Every character of the message is inside the frame, in its order; only
        # the spaces a wrap drops and the prompt's own column are not shown.
        self.assertEqual(
            "".join("".join(kept).split()), "".join((PROMPT + text).split())
        )
        self.assertIn(lines[cursor[0]][1:-1].strip()[-1], text)

    def test_a_display_too_short_for_the_message_still_shows_the_frame(self) -> None:
        comp = plain()
        text = "\n".join("line %d" % index for index in range(30))
        lines, cursor = comp.frame(30, 6, text, PROMPT, len(text))
        top = [index for index, row in enumerate(lines)
               if row.startswith(screen.INPUT_TOP_LEFT)]
        bottom = [index for index, row in enumerate(lines)
                  if row.startswith(screen.INPUT_BOTTOM_LEFT)]
        self.assertTrue(top, "\n".join(lines))
        self.assertTrue(bottom, "\n".join(lines))
        self.assertLessEqual(len(lines), 6)
        self.assertGreater(bottom[0], top[0])
        self.assertIn("line 29", lines[cursor[0]])

    def test_the_typed_text_is_never_drawn_outside_the_frame(self) -> None:
        comp = plain()
        for text in ("", "a", "one\ntwo\nthree", "x" * 400):
            lines, _cursor = comp.input_lines(40, text, PROMPT, len(text))
            self.assertTrue(lines[0].startswith(screen.INPUT_TOP_LEFT))
            self.assertTrue(lines[1].startswith(screen.INPUT_SIDE))
            self.assertTrue(lines[-2].startswith(screen.INPUT_SIDE))
            self.assertTrue(lines[-1].startswith(screen.INPUT_BOTTOM_LEFT))
            for row in lines:
                self.assertEqual(screen.cell_width(row), 40, row)


class NoColourTest(unittest.TestCase):
    """Work package 3: the regions read apart with no colour at all."""

    def test_nothing_the_screen_draws_carries_a_colour_escape(self) -> None:
        comp = plain()
        comp.set_work(list(WORK), [PROJECT])
        comp.set_section(list(TASKS))
        lines = drawn(comp, 60, 20, "typed")
        for row in lines:
            self.assertNotIn("\x1b", row, row)

    def test_the_regions_stay_apart_by_their_labels_and_frame(self) -> None:
        comp = plain()
        comp.set_work(list(WORK), [PROJECT])
        comp.set_section(list(TASKS))
        lines = drawn(comp, 60, 20)
        text = "\n".join(lines)
        # The state area is separated and titled, every row of it names what it
        # states, the task list names the tasks, and the input is framed.
        self.assertIn("── state", text)
        self.assertIn(PROJECT, text)
        self.assertIn("release:", text)
        self.assertIn("state: ready", text)
        self.assertIn("in progress:", text)
        self.assertTrue(lines[-1 - screen.BLOCK_ROWS].startswith(
            screen.INPUT_BOTTOM_LEFT
        ))
        self.assertTrue(any("forgel>" in row for row in lines))

    def test_the_empty_states_read_as_words_with_no_marking(self) -> None:
        comp = plain()
        comp.set_work(list(WORK), [NO_PROJECT])
        comp.set_section([NO_PROJECT_TASKS])
        text = "\n".join(drawn(comp, 60, 20))
        self.assertIn("project: none", text)
        self.assertIn(NO_PROJECT_TASKS, text)
        self.assertNotIn("\x1b", text)


class SurfaceTest(unittest.TestCase):
    """Work package 4: the terminal behaviour is preserved with the new look."""

    def test_a_typed_character_is_drawn_at_the_keystroke_and_nothing_else_is(self) -> None:
        comp = coloured()
        comp.set_work(list(WORK), [PROJECT])
        comp.set_section(list(TASKS))
        display = Display(40, 20)
        written = []

        def write(text: str) -> None:
            written.append(text)
            display.write(text)

        painter = screen.ScreenPainter(write, 40)
        painter.paint(comp, 40, 20, "", PROMPT, 0)
        first = "".join(written)
        written.clear()
        painter.paint(comp, 40, 20, "a", PROMPT, 1)
        raw = "".join(written)
        self.assertIn(PROMPT + "a", display.text())
        # Every region was drawn in its own colour with the frame in place...
        for region in ("\x1b[36m", "\x1b[32m", "\x1b[35m", "\x1b[33m"):
            self.assertIn(region, first)
        # ...and the keystroke drew the row being typed inside that frame
        # without touching the journal above it.
        self.assertIn("\x1b[33m" + screen.INPUT_SIDE, raw)
        self.assertIn(PROMPT + "a", raw)
        self.assertNotIn(PROJECT, raw)
        self.assertNotIn("release: 0.6.0", raw)

    def test_a_screen_that_did_not_change_writes_nothing(self) -> None:
        comp = coloured()
        comp.set_work(list(WORK), [PROJECT])
        comp.set_section(list(TASKS))
        display = Display(60, 20)
        written = []
        painter = screen.ScreenPainter(
            lambda text: (written.append(text), display.write(text))[1], 60
        )
        painter.paint(comp, 60, 20, "typed", PROMPT, 5)
        written.clear()
        painter.paint(comp, 60, 20, "typed", PROMPT, 5)
        self.assertEqual("".join(written), "")

    def test_a_resize_draws_the_framed_window_at_the_new_width(self) -> None:
        comp = coloured()
        comp.set_work(list(WORK), [PROJECT])
        comp.set_section(list(TASKS))
        display = Display(60, 20)
        written = []

        def write(text: str) -> None:
            written.append(text)
            display.write(text)

        painter = screen.ScreenPainter(write, 60)
        painter.paint(comp, 60, 20, "", PROMPT, 0)
        written.clear()
        painter.paint(comp, 40, 20, "a longer message", PROMPT, 16)
        self.assertIn(PROMPT + "a longer", display.text())
        # What the resize drew again is the frame of the window it was drawn
        # in: every row fits the new width and the border closes on both sides.
        expected, _cursor = comp.input_lines(40, "a longer message", PROMPT, 16)
        drawn_now = "".join(written)
        for row in expected:
            self.assertEqual(screen.visible_width(row), 40, row)
            self.assertIn(row, drawn_now)
        self.assertTrue(expected[0].startswith("\x1b[33m" + screen.INPUT_TOP_LEFT))
        self.assertTrue(expected[-1].startswith("\x1b[33m" + screen.INPUT_BOTTOM_LEFT))

    def test_a_diff_and_a_marked_up_answer_are_drawn_whole_with_regions(self) -> None:
        comp = coloured()
        comp.set_work(list(WORK), [PROJECT])
        comp.set_section(list(TASKS))
        comp.add_owner("show it")
        comp.add_answer()
        comp.append_text("# Release notes\n\n```diff\n" + CHANGE + "\n```\n")
        comp.finish(screen.DONE)
        display = Display(70, 40)
        painter = screen.ScreenPainter(display.write, 70)
        painter.paint(comp, 70, 40, "", PROMPT, 0)
        shown = display.text()
        self.assertIn(screen.HEADING_MARK + "Release notes", shown)
        self.assertNotIn("```", shown)
        added = [row for row in shown.split("\n") if "print('hello')" in row]
        removed = [row for row in shown.split("\n") if "print('goodbye')" in row]
        self.assertEqual(len(added), 1, shown)
        self.assertEqual(len(removed), 1, shown)
        self.assertIn(screen.DIFF_ADDED, added[0])
        self.assertIn(screen.DIFF_REMOVED, removed[0])
        self.assertIn(PROJECT, shown)
        self.assertIn("in progress: t-1 add a login screen", shown)
        self.assertTrue(shown.rstrip("\n").split("\n")[-1].startswith(
            screen.INPUT_BOTTOM_LEFT))

    def test_the_scripted_output_stays_plain_with_no_frame(self) -> None:
        comp = screen.Composition(dict(LABELS))
        comp.set_work(list(WORK), [PROJECT])
        comp.set_section(list(TASKS))
        written = []
        painter = screen.LogPainter(written.append, 60)
        painter.paint(comp)
        text = "".join(written)
        self.assertNotIn("\x1b", text)
        self.assertNotIn(screen.INPUT_TOP_LEFT, text)
        self.assertNotIn(screen.INPUT_SIDE, text)
        self.assertIn(PROJECT, text)
        self.assertIn("state: ready for the next message", text)
        self.assertLess(text.index(PROJECT), text.index("release:"))

    def test_the_scripted_output_of_a_coloured_surface_is_unchanged(self) -> None:
        # A captured stream is never coloured, whatever the composition holds.
        comp = screen.Composition(dict(LABELS), markup.MARKUP)
        comp.set_work(list(WORK), [PROJECT])
        comp.set_section(list(TASKS))
        written = []
        screen.LogPainter(written.append, 60).paint(comp)
        text = "".join(written)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("┌", text)


if __name__ == "__main__":
    unittest.main()
