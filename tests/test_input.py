"""The composed input, the keys behind it and its place on the screen."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import markup, screen  # noqa: E402
from forgel_code.editor import Composer  # noqa: E402
from forgel_code.keys import Key, KeyDecoder, decode  # noqa: E402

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

PROMPT = "forgel> "


def composition() -> screen.Composition:
    return screen.Composition(dict(LABELS))


class KeyTest(unittest.TestCase):
    def test_arrow_keys_carry_their_direction(self) -> None:
        self.assertEqual(
            decode("\x1b[D\x1b[C\x1b[A\x1b[B"),
            [Key("left"), Key("right"), Key("up"), Key("down")],
        )

    def test_a_sequence_split_across_reads_is_decoded_once(self) -> None:
        decoder = KeyDecoder()
        self.assertEqual(decoder.feed("\x1b["), [])
        self.assertEqual(decoder.feed("D"), [Key("left")])

    def test_control_keys_stay_apart_from_text(self) -> None:
        self.assertEqual(
            decode("\x03\x04\r\n"),
            [
                Key("interrupt"),
                Key("eof"),
                Key("enter"),
                Key("newline"),
            ],
        )

    def test_a_pasted_block_arrives_as_one_unchanged_key(self) -> None:
        block = ("a long pasted line\n" * 400) + "日本語"
        keys = decode("\x1b[200~" + block + "\x1b[201~")
        self.assertEqual(keys, [Key("paste", block)])

    def test_wide_characters_are_text_of_their_own(self) -> None:
        self.assertEqual(decode("日本語"), [Key("char", "日"), Key("char", "本"), Key("char", "語")])


class EditorTest(unittest.TestCase):
    def test_typing_and_arrows_edit_in_the_middle_of_a_line(self) -> None:
        composer = Composer()
        composer.insert("hello world")
        for _ in range(6):
            composer.handle(Key("left"))
        composer.handle(Key("char", ","))
        self.assertEqual(composer.text(), "hello, world")
        composer.handle(Key("left"))
        composer.handle(Key("char", "!"))
        self.assertEqual(composer.text(), "hello!, world")
        composer.handle(Key("right"))
        composer.handle(Key("delete"))
        self.assertEqual(composer.text(), "hello!,world")

    def test_word_movement_and_editing_keep_the_rest(self) -> None:
        composer = Composer()
        composer.insert("one two three")
        composer.handle(Key("word-left"))
        self.assertEqual(composer.col, 8)
        composer.handle(Key("kill-word-left"))
        self.assertEqual(composer.text(), "one three")
        composer.handle(Key("kill-word-right"))
        self.assertEqual(composer.text(), "one ")

    def test_history_is_recalled_and_the_draft_returns(self) -> None:
        composer = Composer()
        composer.remember("first message")
        composer.remember("second message")
        composer.insert("a draft")
        composer.handle(Key("up"))
        self.assertEqual(composer.text(), "second message")
        composer.handle(Key("up"))
        self.assertEqual(composer.text(), "first message")
        composer.handle(Key("down"))
        composer.handle(Key("down"))
        self.assertEqual(composer.text(), "a draft")

    def test_multiline_entry_keeps_its_line_breaks(self) -> None:
        composer = Composer()
        composer.handle(Key("paste", "first line\nsecond line"))
        self.assertEqual(composer.text(), "first line\nsecond line")
        composer.handle(Key("up"))
        composer.handle(Key("end"))
        composer.handle(Key("char", "!"))
        self.assertEqual(composer.text(), "first line!\nsecond line")

    def test_a_paste_of_several_thousand_characters_survives_whole(self) -> None:
        block = "x" * 5000 + "\n" + "tail"
        composer = Composer()
        composer.handle(Key("paste", block))
        self.assertEqual(composer.text(), block)
        self.assertEqual(len(composer.text()), len(block))

    def test_wide_characters_are_edited_at_the_caret(self) -> None:
        composer = Composer()
        composer.handle(Key("char", "日"))
        composer.handle(Key("char", "本"))
        composer.handle(Key("char", "語"))
        self.assertEqual(composer.text(), "日本語")
        composer.handle(Key("left"))
        composer.handle(Key("left"))
        composer.handle(Key("char", "a"))
        self.assertEqual(composer.text(), "日a本語")
        composer.handle(Key("backspace"))
        self.assertEqual(composer.text(), "日本語")


class ScreenInputTest(unittest.TestCase):
    def test_the_caret_column_counts_display_cells(self) -> None:
        comp = composition()
        text = "a日本b"
        self.assertEqual(screen.cell_width(text), 6)
        _lines, cursor = comp.input_lines(20, False, text, PROMPT, 2)
        self.assertEqual(cursor, (0, len(PROMPT) + 3))
        _lines, cursor = comp.input_lines(20, False, text, PROMPT, 4)
        self.assertEqual(cursor, (0, len(PROMPT) + 6))

    def test_a_wide_line_wraps_on_cell_boundaries(self) -> None:
        comp = composition()
        lines, cursor = comp.input_lines(12, False, "a日本b", PROMPT, 2)
        # The prompt leaves four cells: "a日" fills the first row.
        self.assertEqual(markup.visible(lines[0]), PROMPT + "a日")
        self.assertEqual(markup.visible(lines[1]), " " * len(PROMPT) + "本b")
        self.assertEqual(cursor, (1, len(PROMPT)))

    def test_the_edited_text_survives_a_display_resize(self) -> None:
        comp = composition()
        comp.set_work(["state: idle"])
        composer = Composer()
        composer.insert("keep this message")
        wide, cursor = comp.frame(40, 12, False, composer.text(), PROMPT, composer.caret())
        narrow, narrow_cursor = comp.frame(
            24, 12, False, composer.text(), PROMPT, composer.caret()
        )
        self.assertTrue(markup.visible(wide[cursor[0]]).startswith(PROMPT + "keep"))
        self.assertEqual(markup.visible(narrow[narrow_cursor[0]]), " " * len(PROMPT) + "e")
        self.assertIn("keep this", markup.visible(narrow[narrow_cursor[0] - 1]))
        self.assertEqual(composer.text(), "keep this message")

    def test_a_multiline_message_keeps_its_caret_in_sight(self) -> None:
        comp = composition()
        comp.set_work(["state: idle"])
        text = "line one\nsecond line"
        lines, cursor = comp.frame(30, 16, False, text, PROMPT, text.index("second") + 6)
        self.assertIn("second line", "\n".join(markup.visible(line) for line in lines))
        self.assertLess(cursor[0], len(lines))

    def test_a_small_display_keeps_the_frame_and_the_caret_inside(self) -> None:
        comp = composition()
        comp.add_owner("an earlier question")
        comp.add_answer()
        comp.append_text("\n".join("answer %d" % index for index in range(20)))
        comp.finish(screen.DONE)
        comp.set_work(["state: idle"] * 8)
        text = "\n".join("line %d" % index for index in range(12))
        lines, cursor = comp.frame(24, 6, False, text, PROMPT, len(text))
        self.assertLessEqual(len(lines), 6)
        self.assertGreaterEqual(cursor[0], 0)
        self.assertLess(cursor[0], len(lines))
        self.assertIn("line 11", markup.visible(lines[cursor[0]]))


if __name__ == "__main__":
    unittest.main()
