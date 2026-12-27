"""The composed screen: four regions, movement through the dialog, a growing answer."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import markup, screen  # noqa: E402
from tests.display import Display  # noqa: E402

LABELS = {
    "dialog": "dialog",
    "answer": "answer",
    "state": "state",
    "you": "you",
    "interrupted": "(interrupted)",
    "above": "… %d earlier lines",
    "failed": "(the answer failed)",
}


def composition() -> screen.Composition:
    return screen.Composition(dict(LABELS))


class CompositionTest(unittest.TestCase):
    def test_the_four_regions_are_separate(self) -> None:
        comp = composition()
        comp.add_owner("look at the release")
        comp.add_answer()
        comp.append_text("the answer")
        comp.finish(screen.DONE)
        comp.set_work(["project: acme", "state: idle"])
        lines, cursor = comp.frame(60, 20, "next message", "forgel> ", 12)
        text = "\n".join(lines)
        self.assertIn("look at the release", text)
        self.assertIn("the answer", text)
        self.assertIn("project: acme", text)
        self.assertIn("forgel> next message", text)
        self.assertIn("dialog", text)
        self.assertIn("answer", text)
        self.assertIn("state", text)
        # The input window is framed: the row being typed sits inside it, one
        # frame cell and one space in from its left border.
        self.assertIn("forgel> next message", lines[cursor[0]])
        self.assertEqual(cursor[1], 2 + len("forgel> ") + 12)
        # The window closes on its bottom border and the block keeps its two
        # rows directly below it.
        self.assertEqual(lines[-1 - screen.BLOCK_ROWS][0], screen.INPUT_BOTTOM_LEFT)
        self.assertEqual(len(lines[-screen.BLOCK_ROWS:]), screen.BLOCK_ROWS)

    def test_the_answer_grows_without_touching_the_input(self) -> None:
        comp = composition()
        comp.add_owner("hello")
        comp.add_answer()
        comp.append_text("first")
        before, _cursor = comp.frame(40, 14, "typed", "forgel> ", 5)
        comp.append_text(" and second")
        after, _cursor = comp.frame(40, 14, "typed", "forgel> ", 5)
        self.assertIn("first", "\n".join(before))
        self.assertIn("first and second", "\n".join(after))
        self.assertTrue(
            after[-2 - screen.BLOCK_ROWS].startswith(
                screen.INPUT_SIDE + " forgel> typed"
            ),
            after[-2 - screen.BLOCK_ROWS],
        )
        self.assertTrue(
            after[-1 - screen.BLOCK_ROWS].startswith(screen.INPUT_BOTTOM_LEFT)
        )

    def test_a_multiline_message_keeps_the_caret_in_sight(self) -> None:
        comp = composition()
        comp.set_work(["state: idle"])
        text = "\n".join("line %d" % index for index in range(12))
        lines, cursor = comp.frame(40, 16, text, "forgel> ", len(text))
        self.assertLessEqual(cursor[0], len(lines) - 1)
        self.assertIn("line 11", lines[cursor[0]])

    def test_moving_back_and_returning_to_the_live_tail(self) -> None:
        comp = composition()
        for index in range(20):
            comp.add_owner("message %d" % index)
        comp.set_work(["state: idle"])
        live, _cursor = comp.frame(40, 14, "", "forgel> ", 0)
        self.assertIn("message 19", "\n".join(live))
        self.assertNotIn("you message 0", "\n".join(live))
        # Moving back reads rows the session already wrote, in the terminal's
        # own scrollback: every one of them is still there, once, in the order
        # it happened.
        kept = "\n".join(comp.conversation(40))
        positions = [kept.index("you message %d" % index) for index in range(20)]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(kept.count("you message 0"), 1)
        # The live tail is where the newest content is, and composing it again
        # leaves it exactly as it was.
        again, _cursor = comp.frame(40, 14, "", "forgel> ", 0)
        self.assertEqual(again, live)

    def test_the_newest_content_is_shown_at_the_live_position(self) -> None:
        comp = composition()
        comp.add_answer()
        comp.append_text("the newest words")
        comp.set_work(["state: idle"])
        lines, _cursor = comp.frame(40, 12, "", "forgel> ", 0)
        self.assertIn("the newest words", "\n".join(lines))

    def test_the_answer_is_shown_exactly_as_it_was_written(self) -> None:
        comp = composition()
        comp.add_answer()
        wrote = "plain words\n\n  an indented line\n# not a heading\n- not a list"
        comp.append_text(wrote)
        lines = comp.conversation(80)
        kept = "\n".join(lines)
        for piece in ("plain words", "an indented line", "# not a heading", "- not a list"):
            self.assertIn(piece, kept)
        self.assertEqual(
            screen.plain_lines(wrote, 80)[0], "plain words"
        )

    def test_an_interrupted_answer_stays_visible_and_is_marked(self) -> None:
        comp = composition()
        comp.add_owner("write it")
        comp.add_answer()
        comp.append_text("the part that arrived")
        block = comp.finish(screen.INTERRUPTED)
        self.assertEqual(block.state, screen.INTERRUPTED)
        comp.set_work(["state: idle"])
        text = "\n".join(comp.frame(50, 20, "", "forgel> ", 0)[0])
        self.assertIn("the part that arrived", text)
        self.assertIn("(interrupted)", text)


class ScreenPainterTest(unittest.TestCase):
    """What a terminal is written, and what it is not written again."""

    def painter(self):
        written = []
        return screen.ScreenPainter(written.append, 40), written

    def test_an_unchanged_screen_is_not_drawn_again(self) -> None:
        comp = composition()
        comp.add_owner("hello")
        comp.set_work(["state: idle"])
        painter, written = self.painter()
        painter.paint(comp, 40, 12, "", "forgel> ", 0)
        first = "".join(written)
        self.assertIn("you hello", first)
        self.assertIn("state: idle", first)
        written.clear()
        painter.paint(comp, 40, 12, "", "forgel> ", 0)
        self.assertEqual("".join(written), "")

    def test_a_keystroke_draws_the_input_without_rewriting_the_dialog(self) -> None:
        comp = composition()
        comp.add_owner("the earlier question")
        comp.set_work(["state: idle"])
        painter, written = self.painter()
        painter.paint(comp, 40, 12, "", "forgel> ", 0)
        written.clear()
        painter.paint(comp, 40, 12, "a", "forgel> ", 1)
        drawn = "".join(written)
        self.assertIn("forgel> a", drawn)
        self.assertNotIn("the earlier question", drawn)
        self.assertNotIn("state: idle", drawn)

    def test_a_new_entry_is_written_once_below_what_was_shown(self) -> None:
        comp = composition()
        comp.add_owner("first")
        comp.set_work(["state: idle"])
        painter, written = self.painter()
        painter.paint(comp, 40, 12, "", "forgel> ", 0)
        written.clear()
        comp.add_owner("second")
        painter.paint(comp, 40, 12, "", "forgel> ", 0)
        drawn = "".join(written)
        self.assertIn("second", drawn)
        self.assertNotIn("first", drawn)

    def test_a_growing_answer_line_is_drawn_once_where_it_stands(self) -> None:
        comp = composition()
        comp.add_answer()
        comp.set_work(["state: idle"])
        display = Display(40, 14)
        painter = screen.ScreenPainter(display.write, 40)
        comp.append_text(
            "The entry point opens the settings file and hands it to the session."
        )
        painter.paint(comp, 40, 14, "", "forgel> ", 0)
        comp.append_text(" The tests around it still need work before it is complete.")
        painter.paint(comp, 40, 14, "", "forgel> ", 0)
        shown = display.text()
        # The line grew past the window and wrapped: what was on screen is
        # redrawn where it stands instead of being left behind as a copy.
        self.assertEqual(shown.count("The entry point opens"), 1, shown)
        self.assertIn("still need work", shown)
        self.assertIn("forgel> ", shown)

    def test_a_growing_answer_line_is_written_once_as_it_arrives(self) -> None:
        comp = composition()
        comp.add_answer()
        comp.set_work(["state: idle"])
        display = Display(40, 14)
        written = []

        def write(text: str) -> None:
            written.append(text)
            display.write(text)

        painter = screen.ScreenPainter(write, 40)
        comp.append_text(
            "The entry point opens the settings file and hands it to the session."
        )
        painter.paint(comp, 40, 14, "", "forgel> ", 0)
        self.assertIn("The entry point opens", "".join(written))
        written.clear()
        comp.append_text(" The tests around it still need work before it is complete.")
        painter.paint(comp, 40, 14, "", "forgel> ", 0)
        # The arrival continues the line where it stopped: what already stood
        # is not written again, so it keeps the content it was first shown with.
        self.assertNotIn("The entry point opens", "".join(written))
        shown = display.text()
        self.assertEqual(shown.count("The entry point opens"), 1, shown)
        self.assertIn("still need work", shown)
        self.assertLess(
            shown.index("The entry point opens"), shown.index("still need work")
        )
        self.assertIn("forgel> ", shown)

    def test_answer_text_is_drawn_as_the_session_holds_it(self) -> None:
        comp = screen.Composition(dict(LABELS), markup.MARKUP)
        comp.add_answer()
        comp.append_text("# Release notes")
        comp.finish(screen.DONE)
        display = Display(60, 14)
        painter = screen.ScreenPainter(display.write, 60)
        painter.paint(comp, 60, 14, "", "forgel> ", 0)
        shown = display.text()
        self.assertIn(screen.HEADING_MARK + "Release notes", shown)
        self.assertNotIn("# Release notes", shown)

    def test_a_resize_draws_the_live_part_without_repeating_the_journal(self) -> None:
        comp = composition()
        comp.add_owner("an earlier question")
        comp.set_work(["state: idle"])
        display = Display(40, 14)
        painter = screen.ScreenPainter(display.write, 40)
        painter.paint(comp, 40, 14, "", "forgel> ", 0)

        # The window narrows: the live part is drawn at the width in effect,
        # and what was already written is not written again.
        display.columns = 30
        painter.paint(comp, 30, 14, "a longer message", "forgel> ", 16)
        shown = display.text()
        self.assertEqual(shown.count("an earlier question"), 1, shown)
        self.assertIn("forgel> a longer message", shown)


class LogPainterTest(unittest.TestCase):
    def test_it_writes_a_growing_answer_once_and_in_order(self) -> None:
        written = []
        comp = composition()
        painter = screen.LogPainter(written.append, 60)
        comp.add_owner("hello")
        painter.paint(comp)
        comp.add_answer()
        comp.append_text("first part")
        painter.paint(comp)
        comp.append_text(" second part")
        comp.finish(screen.DONE)
        comp.set_work(["state: idle"])
        painter.paint(comp)
        text = "".join(written)
        self.assertIn("first part second part", text)
        self.assertLess(text.index("hello"), text.index("first part"))
        self.assertIn("state: idle", text)

    def test_an_unchanged_state_is_not_written_twice(self) -> None:
        written = []
        comp = composition()
        painter = screen.LogPainter(written.append, 60)
        comp.set_work(["state: idle"])
        painter.paint(comp)
        painter.paint(comp)
        self.assertEqual("".join(written).count("state: idle"), 1)


if __name__ == "__main__":
    unittest.main()
