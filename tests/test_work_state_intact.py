"""The work-state area stays intact and its rows are left alone when unchanged.

The work-state area is the compact working-state section above the input window
and the two-line block directly below it. A test draws the live screen through a
terminal display that records every row written, cleared or erased from, so it
sees whether a row that did not change was touched, whether the rows kept their
places and content while the session was active, and whether a change was drawn
only in the rows that actually changed.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import interactive, markup, screen  # noqa: E402
from tests.display import Display  # noqa: E402

PROMPT = "forgel> "

LABELS = dict(interactive._screen_labels("en"))

SECTION = ["sec-1 in progress: t-1", "sec-2 queued: t-2"]
BLOCK = [
    "block release 0.9.0 · stage: coding · tasks: 1 of 2 finished",
    "block task: t-1 the work · stage: coding",
]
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
    "choice": 0,
    "checked": [],
    "text": "",
    "required": False,
}
SUGGESTIONS = {"entries": ["status", "retry"], "index": 0}


class Tracked(Display):
    """A display that records the rows it writes, clears and erases from."""

    def __init__(self, columns: int = 70, lines: int = 24) -> None:
        super().__init__(columns, lines)
        self.writing: list = []
        self.clearing: list = []
        self.erasing: list = []

    def reset(self) -> None:
        self.writing.clear()
        self.clearing.clear()
        self.erasing.clear()

    def _control(self, parameters: str, final: str) -> None:
        if final == "J":
            self.erasing.append(self.row)
        elif final == "K":
            self.clearing.append(self.row)
        super()._control(parameters, final)

    def _put(self, character: str) -> None:
        self.writing.append(self.row)
        super()._put(character)

    def rows_text(self) -> list:
        return ["".join(row).rstrip() for row in self.rows]

    def snapshot(self) -> list:
        return list(self.rows_text())

    def touched(self) -> set:
        touched = set(self.writing) | set(self.clearing)
        for start in self.erasing:
            touched.update(range(start, len(self.rows)))
        return touched


def composition(style: str = markup.RAW) -> screen.Composition:
    comp = screen.Composition(dict(LABELS), style)
    comp.set_work(["state: ready for the next message"], ["project: acme"])
    comp.set_section(list(SECTION))
    comp.set_block(list(BLOCK))
    comp.add_owner("an earlier question")
    comp.add_answer()
    comp.append_text("an answer already written out")
    comp.finish(screen.DONE)
    return comp


def markers(rows: list) -> dict:
    """Where each work-state row stands among the rows shown now."""
    found = {}
    for label, prefix in (
        ("section1", "sec-1 "),
        ("section2", "sec-2 "),
        ("block1", "block release "),
        ("block2", "block task: "),
    ):
        hits = [index for index, row in enumerate(rows) if row.startswith(prefix)]
        if hits:
            found[label] = hits[-1]
    return found


class Painting(unittest.TestCase):
    def paint(self, display, painter, comp, width, height, text="", caret=0):
        written: list = []
        painter.write = lambda chunk: (written.append(chunk), display.write(chunk))[1]
        display.reset()
        painter.paint(comp, width, height, text, PROMPT, caret)
        return "".join(written)

    def setUp(self) -> None:
        self.comp = composition()
        self.width, self.height = 70, 24
        self.display = Tracked(self.width, self.height)
        self.painter = screen.ScreenPainter(self.display.write, self.width)
        self.paint(
            self.display, self.painter, self.comp, self.width, self.height
        )

    def work_rows_untouched(
        self, before: list, after: list, same_place: bool = True
    ) -> None:
        touched = self.display.touched()
        self.assertEqual(self.display.erasing, [], "the screen was erased from a row")
        for label in ("section1", "section2", "block1", "block2"):
            index_before = markers(before).get(label)
            index_after = markers(after).get(label)
            self.assertIsNotNone(index_before, before)
            self.assertIsNotNone(index_after, after)
            if same_place or label.startswith("block"):
                self.assertEqual(index_before, index_after, label)
            self.assertNotIn(
                index_after,
                touched,
                "%s was written or cleared: %r" % (label, touched),
            )
            self.assertTrue(
                after[index_after].startswith(
                    {
                        "section1": "sec-1 ",
                        "section2": "sec-2 ",
                        "block1": "block release ",
                        "block2": "block task: ",
                    }[label]
                ),
                after[index_after],
            )


class AreaIntactTest(Painting):
    def test_the_work_rows_stay_in_their_own_places_through_the_session(self) -> None:
        before = self.display.snapshot()
        rows = self.display.rows_text()
        top = next(
            index for index, row in enumerate(rows) if row.startswith(screen.INPUT_TOP_LEFT)
        )
        bottom = next(
            index
            for index, row in enumerate(rows)
            if row.startswith(screen.INPUT_BOTTOM_LEFT)
        )
        # The section stands directly above the window and the block directly
        # under it, in the rows they are drawn with.
        self.assertEqual(
            [rows[top - 2], rows[top - 1]], SECTION
        )
        self.assertEqual(rows[bottom + 1:bottom + 3], BLOCK)

        # Typing keeps the work rows and the frame where they are.
        text = ""
        for character in "typed words":
            text += character
            self.paint(
                self.display, self.painter, self.comp,
                self.width, self.height, text, len(text),
            )
            after = self.display.snapshot()
            self.work_rows_untouched(before, after)
            self.assertEqual(
                [index for index, row in enumerate(after)
                 if row.startswith(screen.INPUT_TOP_LEFT)],
                [index for index, row in enumerate(before)
                 if row.startswith(screen.INPUT_TOP_LEFT)],
            )
            self.assertEqual(
                [index for index, row in enumerate(after)
                 if row.startswith(screen.INPUT_BOTTOM_LEFT)],
                [index for index, row in enumerate(before)
                 if row.startswith(screen.INPUT_BOTTOM_LEFT)],
            )

        # Moving the caret writes no row at all.
        before = self.display.snapshot()
        self.paint(
            self.display, self.painter, self.comp,
            self.width, self.height, text, 3,
        )
        self.assertEqual(self.display.writing, [])
        self.assertEqual(self.display.clearing, [])
        self.assertEqual(self.display.erasing, [])
        self.assertEqual(self.display.rows_text(), before)

        # An in-flight progress message updates its own row alone.
        self.comp.set_indicator("step one")
        self.paint(
            self.display, self.painter, self.comp,
            self.width, self.height, text, 3,
        )
        self.work_rows_untouched(before, self.display.snapshot(), same_place=False)
        before = self.display.snapshot()
        self.comp.set_indicator("step two of the work")
        self.paint(
            self.display, self.painter, self.comp,
            self.width, self.height, text, 3,
        )
        after = self.display.snapshot()
        self.work_rows_untouched(before, after)
        changed = [index for index, row in enumerate(after) if row != before[index]]
        self.assertEqual(
            sorted(set(self.display.writing) | set(self.display.clearing)),
            changed,
        )
        before = after

        # Running actions and their progress leave the work rows alone; once
        # settled they join the journal and still touch no work row.
        self.comp.running_pin = True
        self.comp.report_action(
            {
                "id": "r-1",
                "name": "read_file",
                "target": "app/x.py",
                "outcome": screen.ACTION_STARTED,
            }
        )
        self.paint(
            self.display, self.painter, self.comp,
            self.width, self.height, text, 3,
        )
        after = self.display.snapshot()
        self.work_rows_untouched(before, after)
        self.assertIn("read_file", "\n".join(after))
        before = after
        self.comp.report_action(
            {
                "id": "r-1",
                "name": "read_file",
                "target": "app/x.py",
                "outcome": screen.ACTION_STARTED,
                "progress": "half way",
            }
        )
        self.paint(
            self.display, self.painter, self.comp,
            self.width, self.height, text, 3,
        )
        after = self.display.snapshot()
        self.work_rows_untouched(before, after)
        self.assertNotIn("half way", "\n".join(before))
        self.assertIn("half way", "\n".join(after))
        before = after
        self.comp.report_action({"id": "r-1", "outcome": screen.ACTION_DONE})
        self.paint(
            self.display, self.painter, self.comp,
            self.width, self.height, text, 3,
        )
        after = self.display.snapshot()
        self.work_rows_untouched(before, after)

        # A pending question, suggested entries and a waiting message change
        # rows of their own; the work rows stay present and are not written.
        before = self.display.snapshot()
        for change in (
            lambda: self.comp.set_question(dict(QUESTION)),
            lambda: self.comp.set_suggestions(dict(SUGGESTIONS)),
            lambda: self.comp.add_owner("a waiting message", waiting=True),
        ):
            change()
            self.paint(
                self.display, self.painter, self.comp,
                self.width, self.height, text, 3,
            )
            after = self.display.snapshot()
            self.assertNotEqual(after, before)
            self.assertEqual(self.display.erasing, [])
            touched = set(self.display.writing) | set(self.display.clearing)
            changed = {
                index
                for index, row in enumerate(after)
                if row != before[index]
            }
            self.assertTrue(touched, "the change was never drawn")
            self.assertLessEqual(
                touched,
                changed,
                "a row whose content did not change was written: %r"
                % (touched - changed,),
            )
            for label in ("section1", "section2", "block1", "block2"):
                self.assertIn(label, markers(after), after)
            self.assertNotIn(
                markers(after)["block1"],
                set(self.display.writing) | set(self.display.clearing),
            )
            self.assertNotIn(
                markers(after)["block2"],
                set(self.display.writing) | set(self.display.clearing),
            )
            before = after

    def test_a_change_of_the_work_state_writes_only_the_rows_that_changed(self) -> None:
        before = self.display.snapshot()
        self.comp.set_section(["sec-1 in progress: t-3", "sec-2 queued: t-4"])
        self.comp.set_block(
            [
                "block release 0.10.0 · stage: review · tasks: 2 of 3 finished",
                "block task: t-3 review · stage: review",
            ]
        )
        self.paint(
            self.display, self.painter, self.comp,
            self.width, self.height, "half a message", 14,
        )
        after = self.display.snapshot()
        self.assertEqual(self.display.erasing, [])
        changed = [
            index for index, row in enumerate(after) if row != before[index]
        ]
        touched = set(self.display.writing) | set(self.display.clearing)
        self.assertEqual(sorted(touched), changed)
        self.assertEqual(
            len([row for row in after if row.startswith("sec-1 ")]), 1
        )
        self.assertEqual(
            len([row for row in after if row.startswith("block release ")]), 1
        )
        self.assertNotIn("t-1 the work", "\n".join(after))
        self.assertIn("half a message", "\n".join(after))
        # The caret stays in the input window and the screen did not scroll.
        self.assertEqual(self.display.history, [])
        self.assertTrue(
            after[self.display.row].startswith(screen.INPUT_SIDE)
        )
        self.assertIn("half a message", after[self.display.row])

    def test_no_project_and_nothing_under_way_are_stated_in_their_rows(self) -> None:
        comp = screen.Composition(dict(LABELS))
        comp.set_work(["state: ready for the next message"],
                      ["project: none (no project is set)"])
        comp.set_section(["no project selected"])
        comp.set_block(
            [
                "project: none (no project is set) · no release under way",
                "no task under way",
            ]
        )
        display = Tracked(self.width, self.height)
        painter = screen.ScreenPainter(display.write, self.width)
        painter.paint(comp, self.width, self.height, "", PROMPT, 0)
        rows = display.rows_text()
        shown = "\n".join(rows)
        self.assertEqual(shown.count("no project selected"), 1, shown)
        bottom = max(
            index
            for index, row in enumerate(rows)
            if row.startswith(screen.INPUT_BOTTOM_LEFT)
        )
        self.assertEqual(
            rows[bottom + 1:bottom + 3],
            [
                "project: none (no project is set) · no release under way",
                "no task under way",
            ],
        )
        self.assertEqual(
            rows[bottom - 4:bottom - 2], ["no project selected", ""]
        )
        # The first screen, before the engine reported anything, still carries
        # the framed input window and the two block rows under it.
        before = screen.Composition(dict(LABELS))
        before.set_work([], ["project: none (no project is set)"])
        display = Tracked(self.width, self.height)
        painter = screen.ScreenPainter(display.write, self.width)
        painter.paint(before, self.width, self.height, "", PROMPT, 0)
        rows = display.rows_text()
        self.assertEqual(
            sum(row.startswith(screen.INPUT_TOP_LEFT) for row in rows), 1
        )
        self.assertEqual(
            sum(row.startswith(screen.INPUT_BOTTOM_LEFT) for row in rows), 1
        )
        self.assertEqual(rows[-screen.BLOCK_ROWS:], ["", ""])

    def test_the_frame_keeps_its_whole_width_on_a_terminal_that_wraps(self) -> None:
        # A terminal stays on its last column after a row that fills the
        # display, so an erase sent after such a row reaches its last cell.
        rows = self.display.rows_text()
        top = next(
            index for index, row in enumerate(rows)
            if row.startswith(screen.INPUT_TOP_LEFT)
        )
        bottom = next(
            index for index, row in enumerate(rows)
            if row.startswith(screen.INPUT_BOTTOM_LEFT)
        )
        self.assertTrue(rows[top].endswith(screen.INPUT_TOP_RIGHT), rows[top])
        self.assertTrue(rows[bottom].endswith(screen.INPUT_BOTTOM_RIGHT), rows[bottom])
        for index in range(top + 1, bottom):
            self.assertTrue(rows[index].endswith(screen.INPUT_SIDE), rows[index])
        # A change of the work state redraws the frame's rows whole again.
        self.comp.set_block(
            [
                "block release 0.10.0 · stage: review · tasks: 2 of 3 finished",
                "block task: t-3 review · stage: review",
            ]
        )
        self.paint(
            self.display, self.painter, self.comp,
            self.width, self.height, "", 0,
        )
        rows = self.display.rows_text()
        bottom = next(
            index for index, row in enumerate(rows)
            if row.startswith(screen.INPUT_BOTTOM_LEFT)
        )
        self.assertTrue(rows[bottom].endswith(screen.INPUT_BOTTOM_RIGHT), rows[bottom])

    def test_an_unchanged_report_and_an_idle_session_write_nothing(self) -> None:
        before = self.display.snapshot()
        self.assertFalse(self.comp.set_block(list(BLOCK)))
        self.assertFalse(self.comp.set_section(list(SECTION)))
        output = self.paint(
            self.display, self.painter, self.comp,
            self.width, self.height, "", 0,
        )
        self.assertEqual(output, "")
        self.assertEqual(self.display.rows_text(), before)
        self.assertEqual(self.display.writing, [])
        self.assertEqual(self.display.clearing, [])
        self.assertEqual(self.display.erasing, [])

    def test_an_arriving_answer_leaves_the_work_rows_untouched(self) -> None:
        # Fill the journal while an answer streams in, in pieces long enough to
        # add rows and finally scroll the screen.
        self.comp.add_answer()
        before = self.display.snapshot()
        work_before = markers(before)
        text = ""
        for piece in (
            "The first row of the answer arrives. ",
            "Another row of the answer keeps coming and fills the journal rows. ",
        ) + tuple("row %d of the answer\n" % index for index in range(20)):
            text += piece
            self.comp.append_text(piece)
            output = self.paint(
                self.display, self.painter, self.comp,
                self.width, self.height, "typed", 5,
            )
            self.assertNotIn("\x1b[2J", output)
            self.assertNotIn("\x1b[?1049", output)
            self.assertNotIn("\x1b[?47", output)
            self.assertEqual(self.display.erasing, [])
            after = self.display.snapshot()
            touched = set(self.display.writing) | set(self.display.clearing)
            for label, index in work_before.items():
                self.assertIn(label, markers(after), after)
                self.assertEqual(markers(after)[label], index, label)
                self.assertNotIn(index, touched, "%s was touched: %r" % (label, touched))
                self.assertEqual(after[index], before[index])
            self.assertIn("typed", after[self.display.row])
        self.assertTrue(self.display.history, "the journal never scrolled")

    def test_the_area_keeps_its_shape_and_colour_at_every_window_size(self) -> None:
        for width, height in ((80, 24), (60, 20), (40, 12), (30, 10), (24, 8)):
            comp = composition(markup.COLOUR)
            display = Tracked(width, height)
            painter = screen.ScreenPainter(display.write, width)
            written: list = []
            painter.write = lambda chunk: (
                written.append(chunk),
                display.write(chunk),
            )[1]
            painter.paint(comp, width, height, "", PROMPT, 0)
            raw = "".join(written)
            rows = display.rows_text()
            positions = markers(rows)
            self.assertEqual(
                set(positions),
                {"section1", "section2", "block1", "block2"},
                (width, height, rows),
            )
            for row in rows:
                self.assertLessEqual(screen.visible_width(row), width, row)
            for label in ("section1", "section2"):
                index = positions[label]
                self.assertEqual(index, positions["section1"] + (
                    0 if label == "section1" else 1
                ), (width, height, rows))
                self.assertIn(
                    "\x1b[%sm%s" % (
                        screen.REGION_CODES[screen.TASKS_REGION],
                        rows[index][:6],
                    ),
                    raw,
                    (width, height, label),
                )
            bottom = max(
                index
                for index, row in enumerate(rows)
                if row.startswith(screen.INPUT_BOTTOM_LEFT)
            )
            self.assertEqual(positions["block1"], bottom + 1, (width, height, rows))
            self.assertEqual(positions["block2"], bottom + 2, (width, height, rows))
            self.assertIn(
                "\x1b[%sm" % screen.REGION_CODES[screen.BLOCK_REGION],
                raw,
                (width, height),
            )


if __name__ == "__main__":
    unittest.main()
