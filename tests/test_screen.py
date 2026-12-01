"""The composed screen: four regions, movement through the dialog, a growing answer."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import screen  # noqa: E402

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
        self.assertEqual(lines[cursor[0]], "forgel> next message")
        self.assertEqual(cursor[1], len("forgel> ") + 12)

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
        self.assertEqual(after[-1], "forgel> typed")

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
        comp.scroll_by(4)
        moved, _cursor = comp.frame(40, 14, "", "forgel> ", 0)
        self.assertNotIn("message 19", "\n".join(moved))
        self.assertIn("… ", moved[0])
        comp.to_live()
        again, _cursor = comp.frame(40, 14, "", "forgel> ", 0)
        self.assertIn("message 19", "\n".join(again))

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
