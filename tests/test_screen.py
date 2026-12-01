"""The composed screen: four regions, movement through the dialog, a growing answer."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import markup, screen  # noqa: E402

LABELS = {
    "dialog": "dialog",
    "answer": "answer",
    "state": "state",
    "you": "you",
    "interrupted": "(interrupted)",
    "result": "result:",
    "decision": "decision",
    "decision_hint": "y confirms, n rejects",
    "decision_outcome": "decision: %s",
    "accepted": "accepted",
    "rejected": "rejected",
    "above": "… %d earlier lines",
    "failed": "(the answer failed)",
}


def composition() -> screen.Composition:
    return screen.Composition(dict(LABELS))


def plain(lines):
    return [markup.visible(line) for line in lines]


class CompositionTest(unittest.TestCase):
    def test_the_four_regions_are_separate(self) -> None:
        comp = composition()
        comp.add_owner("look at the release")
        comp.add_answer()
        comp.append_text("the answer")
        comp.finish(screen.DONE)
        comp.set_work(["project: acme", "state: idle"])
        lines, cursor = comp.frame(60, 20, False, "next message", "forgel> ", 12)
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
        before, _cursor = comp.frame(40, 14, False, "typed", "forgel> ", 5)
        comp.append_text(" and second")
        after, _cursor = comp.frame(40, 14, False, "typed", "forgel> ", 5)
        self.assertIn("first", "\n".join(before))
        self.assertIn("first and second", "\n".join(after))
        self.assertEqual(after[-1], "forgel> typed")

    def test_a_multiline_message_keeps_the_caret_in_sight(self) -> None:
        comp = composition()
        comp.set_work(["state: idle"])
        text = "\n".join("line %d" % index for index in range(12))
        lines, cursor = comp.frame(40, 16, False, text, "forgel> ", len(text))
        self.assertLessEqual(cursor[0], len(lines) - 1)
        self.assertIn("line 11", lines[cursor[0]])

    def test_moving_back_and_returning_to_the_live_tail(self) -> None:
        comp = composition()
        for index in range(20):
            comp.add_owner("message %d" % index)
        comp.set_work(["state: idle"])
        live, _cursor = comp.frame(40, 14, False, "", "forgel> ", 0)
        self.assertIn("message 19", "\n".join(live))
        comp.scroll_by(4)
        moved, _cursor = comp.frame(40, 14, False, "", "forgel> ", 0)
        self.assertNotIn("message 19", "\n".join(moved))
        self.assertIn("… ", moved[0])
        comp.to_live()
        again, _cursor = comp.frame(40, 14, False, "", "forgel> ", 0)
        self.assertIn("message 19", "\n".join(again))

    def test_the_newest_content_is_shown_at_the_live_position(self) -> None:
        comp = composition()
        comp.add_answer()
        comp.append_text("the newest words")
        comp.set_work(["state: idle"])
        lines, _cursor = comp.frame(40, 12, False, "", "forgel> ", 0)
        self.assertIn("the newest words", "\n".join(lines))

    def test_each_piece_of_an_answer_is_shown_in_order(self) -> None:
        comp = composition()
        comp.add_owner("change the file")
        comp.add_answer()
        comp.append_text("start")
        comp.add(screen.Item(screen.ACTION, {"name": "read", "target": "a.py", "result": "ok"}))
        comp.add(
            screen.Item(
                screen.CHANGE,
                {"path": "a.py", "diff": "-old\n+new\n same"},
            )
        )
        comp.add(screen.Item(screen.DECISION, {"id": "d1", "prompt": "apply it?"}))
        comp.append_text("end")
        lines, _cursor = comp.frame(60, 30, False, "", "forgel> ", 0)
        text = "\n".join(plain(lines))
        self.assertLess(text.index("start"), text.index("read"))
        self.assertLess(text.index("read"), text.index("a.py"))
        self.assertLess(text.index("+new"), text.index("apply it?"))
        self.assertLess(text.index("apply it?"), text.index("end"))
        self.assertIn("result: ok", text)
        self.assertIn("y confirms", text)

    def test_an_interrupted_answer_stays_visible_and_is_marked(self) -> None:
        comp = composition()
        comp.add_owner("write it")
        comp.add_answer()
        comp.append_text("the part that arrived")
        block = comp.finish(screen.INTERRUPTED)
        self.assertEqual(block.state, screen.INTERRUPTED)
        comp.set_work(["state: idle"])
        text = "\n".join(comp.frame(50, 20, False, "", "forgel> ", 0)[0])
        self.assertIn("the part that arrived", text)
        self.assertIn("(interrupted)", text)

    def test_a_saved_dialog_is_shown_again(self) -> None:
        comp = composition()
        comp.add_owner("earlier question")
        comp.add_answer()
        comp.append_text("earlier answer")
        comp.finish(screen.DONE)
        restarted = composition()
        restarted.restore(comp.save_blocks())
        text = "\n".join(restarted.conversation(60, False))
        self.assertIn("earlier question", text)
        self.assertIn("earlier answer", text)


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

    def test_an_action_and_a_diff_are_written_as_they_arrive(self) -> None:
        written = []
        comp = composition()
        painter = screen.LogPainter(written.append, 60)
        comp.add_answer()
        comp.add(screen.Item(screen.ACTION, {"name": "write", "target": "a.py", "result": "ok"}))
        comp.add(screen.Item(screen.CHANGE, {"path": "a.py", "diff": "-old\n+new"}))
        painter.paint(comp)
        text = "".join(written)
        self.assertIn("write", text)
        self.assertIn("-old", text)
        self.assertIn("+new", text)


class MarkupTest(unittest.TestCase):
    def test_identifiers_keep_their_underscores(self) -> None:
        line = 'code=unknown_project, message=no such project'
        self.assertIn("unknown_project", "\n".join(markup.render(line, 80, False)))

    def test_a_second_underscore_anywhere_does_not_take_the_first(self) -> None:
        line = (
            "the engine said: \"engine /tmp/tmp_ab_cd/bin/forgel: reported "
            'code=unknown_project, message=no such project"'
        )
        self.assertIn("unknown_project", "".join(
            piece for piece, _styles in markup.inline(line)
        ))
        self.assertIn("unknown_project", "\n".join(markup.render(line, 40, False)))

    def test_a_wrapped_failure_quote_keeps_its_identifier(self) -> None:
        text = (
            'the engine said: "engine /tmp/tmp7z7nqnym/bin/forgel: engine reported '
            'code=unknown_project, message=no such project"'
        )
        joined = "\n".join(markup.render(text, 80, False))
        self.assertIn("unknown_project", joined)
        self.assertIn("no such project", joined)

    def test_no_character_is_lost_at_any_width(self) -> None:
        text = (
            'the engine said: "engine /tmp/tmp62bkrfvg/bin/forgel: engine reported '
            "code=unknown_project, message=no such project, and the session cannot "
            'switch to it because the engine does not know that project at all"'
        )
        for width in (16, 20, 30, 40, 50, 60, 70, 80, 90):
            drawn = "\n".join(markup.render(text, width, False))
            squashed = "".join(drawn.split())
            self.assertIn("unknown_project", squashed, "width %d" % width)
            self.assertIn("projectatall", squashed, "width %d" % width)

    def test_a_long_path_does_not_disturb_inline_markup(self) -> None:
        text = (
            'the engine said: "engine '
            "/var/folders/2g/9qkdxhs6hx0fm8bm1wtlshr0000gq/T/tmpd59xlrul/bin/forgel: "
            "engine reported code=unknown_project, message=no such project, and the "
            "session cannot switch to it because the engine does not know that "
            'project at all"'
        )
        self.assertEqual(text.count("_"), 1)
        kept = "".join(piece for piece, _styles in markup.inline(text))
        self.assertIn("unknown_project", kept)

    def test_a_long_wrapped_quote_keeps_every_character(self) -> None:
        text = (
            'the engine said: "engine /tmp/tmphn56w0mq/bin/forgel: engine reported '
            "code=unknown_project, message=no such project, and the session cannot "
            'switch to it because the engine does not know that project at all"'
        )
        self.assertIn("_", "".join(t for t, s in markup.inline(text)))
        wrapped = markup.wrap(markup.inline(text), 80)
        self.assertIn("_", "".join(t for line in wrapped for t, s in line))
        joined = "\n".join(markup.render(text, 80, False))
        self.assertIn("unknown_project", joined)

    def test_inline_emphasis_and_code_spans_are_marked(self) -> None:
        rendered = markup.render("plain **bold** *italic* `code`", 80, True)
        joined = "\n".join(rendered)
        self.assertIn("\x1b[1m", joined)
        self.assertIn("\x1b[3m", joined)
        self.assertIn("\x1b[7m", joined)
        self.assertIn("bold", joined)
        self.assertIn("code", joined)

    def test_a_half_arrived_marker_keeps_its_text(self) -> None:
        joined = "\n".join(markup.render("an **unfinished emphasis", 40, False))
        self.assertIn("**unfinished emphasis", joined)


if __name__ == "__main__":
    unittest.main()
