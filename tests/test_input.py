"""The composed input, the keys behind it and its place on the screen."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import screen  # noqa: E402
from forgel_code.editor import Composer  # noqa: E402
from forgel_code.keys import Key, KeyDecoder, decode  # noqa: E402

LABELS = {
    "dialog": "dialog",
    "answer": "answer",
    "state": "state",
    "you": "you",
    "interrupted": "(interrupted)",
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


class DrawnRowsTest(unittest.TestCase):
    """Up and Down walk the rows a long message is drawn in, not its lines."""

    def composer(self, text: str, width: int = 10, history=None) -> Composer:
        composer = Composer(history=history, width=width)
        composer.insert(text)
        return composer

    def walked(self, composer: Composer, key: str, times: int):
        """Where the caret stands after pressing ``key`` ``times`` times."""
        seen = [composer.caret()]
        for _ in range(times):
            composer.handle(Key(key))
            seen.append(composer.caret())
        return seen

    def test_down_walks_every_drawn_row_and_reaches_the_end(self) -> None:
        text = "abcdefghijklmnopqrstuvwxyz"
        composer = self.composer(text)
        composer.handle(Key("home"))
        self.assertEqual(
            self.walked(composer, "down", 4), [0, 10, 20, len(text), len(text)]
        )
        self.assertEqual(self.walked(composer, "up", 5), [len(text), 16, 6, 0, 0, 0])

    def test_the_text_past_the_wrap_can_be_reached_and_edited(self) -> None:
        composer = self.composer("abcdefghijklmnopqrst")
        composer.handle(Key("home"))
        composer.handle(Key("down"))
        self.assertEqual(composer.caret(), 10)
        composer.handle(Key("char", "X"))
        self.assertEqual(composer.text(), "abcdefghijXklmnopqrst")
        self.assertEqual(composer.caret(), 11)

    def test_down_on_the_last_row_reaches_the_end_and_typing_appends_there(self) -> None:
        composer = self.composer("abcdefghijklmnopqrst")
        composer.handle(Key("home"))
        composer.handle(Key("down"))
        composer.handle(Key("down"))
        self.assertEqual(composer.caret(), 20)
        composer.handle(Key("char", "!"))
        self.assertEqual(composer.text(), "abcdefghijklmnopqrst!")

    def test_the_horizontal_place_is_kept_and_clamped_to_a_shorter_row(self) -> None:
        composer = self.composer("abcdefghijklmnopqrst")
        composer.handle(Key("home"))
        for _ in range(7):
            composer.handle(Key("right"))
        self.assertEqual(self.walked(composer, "down", 1), [7, 17])
        self.assertEqual(self.walked(composer, "up", 1), [17, 7])
        # The last row holds four characters, so the caret stops at its end.
        composer = self.composer("abcdefghijklmn")
        composer.handle(Key("home"))
        for _ in range(7):
            composer.handle(Key("right"))
        self.assertEqual(self.walked(composer, "down", 1), [7, 14])

    def test_moving_inside_a_wrapped_message_never_recalls_a_message(self) -> None:
        text = "a draft that is longer than one drawn row"
        composer = self.composer(text, history=["an earlier message"])
        # The caret walks up to the first row without the message changing.
        while composer.caret() != 0:
            composer.handle(Key("up"))
            self.assertEqual(composer.text(), text)
        composer.handle(Key("up"))
        self.assertEqual(composer.text(), text)
        self.assertEqual(composer.caret(), 0)
        # Down from the last row reaches the end and keeps the message too.
        for _ in range(6):
            composer.handle(Key("down"))
            self.assertEqual(composer.text(), text)
        self.assertEqual(composer.caret(), len(text))

    def test_a_message_drawn_as_one_row_still_recalls_the_history(self) -> None:
        composer = self.composer(
            "a short draft", width=20, history=["an earlier message"]
        )
        composer.handle(Key("up"))
        self.assertEqual(composer.text(), "an earlier message")
        composer.handle(Key("down"))
        self.assertEqual(composer.text(), "a short draft")

    def test_a_redrawn_window_is_followed_at_once(self) -> None:
        text = "x" * 25
        composer = self.composer(text)
        composer.handle(Key("home"))
        composer.width = 5
        self.assertEqual(self.walked(composer, "down", 5), [0, 5, 10, 15, 20, 25])
        self.assertEqual(self.walked(composer, "up", 5), [25, 20, 15, 10, 5, 0])
        # At the width where the whole message is one row, the history is back.
        composer.history = ["an earlier message"]
        composer.width = 25
        composer.handle(Key("up"))
        self.assertEqual(composer.text(), "an earlier message")

    def test_a_wide_character_is_never_split_by_the_caret(self) -> None:
        composer = self.composer("abcdef\n日本", width=4)
        for _ in range(3):
            composer.handle(Key("up"))
        self.assertEqual(composer.caret(), 0)
        for _ in range(3):
            composer.handle(Key("right"))
        self.assertEqual(self.walked(composer, "down", 2), [3, 6, 8])
        composer.handle(Key("char", "x"))
        self.assertEqual(composer.text(), "abcdef\n日x本")


class ScreenInputTest(unittest.TestCase):
    def test_the_caret_column_counts_display_cells(self) -> None:
        comp = composition()
        text = "a日本b"
        self.assertEqual(screen.cell_width(text), 6)
        lines, cursor = comp.input_lines(20, text, PROMPT, 2)
        self.assertEqual(cursor, (1, 2 + len(PROMPT) + 3))
        _lines, cursor = comp.input_lines(20, text, PROMPT, 4)
        self.assertEqual(cursor, (1, 2 + len(PROMPT) + 6))
        # The caret stands inside the frame, whatever the width of its cells.
        self.assertTrue(lines[cursor[0]].startswith(screen.INPUT_SIDE + " " + PROMPT))

    def test_a_wide_line_wraps_on_cell_boundaries(self) -> None:
        comp = composition()
        lines, cursor = comp.input_lines(16, "a日本b", PROMPT, 2)
        # The frame and the prompt leave four cells: "a日" fills the first row.
        self.assertEqual(lines[1], screen.INPUT_SIDE + " " + PROMPT + "a日  "
                         + screen.INPUT_SIDE)
        self.assertEqual(
            lines[2], screen.INPUT_SIDE + " " + " " * len(PROMPT) + "本b  "
            + screen.INPUT_SIDE
        )
        self.assertEqual(cursor, (2, 2 + len(PROMPT)))

    def test_the_edited_text_survives_a_display_resize(self) -> None:
        comp = composition()
        comp.set_work(["state: idle"])
        composer = Composer()
        composer.insert("keep this message")
        wide, cursor = comp.frame(40, 12, composer.text(), PROMPT, composer.caret())
        narrow, narrow_cursor = comp.frame(
            24, 12, composer.text(), PROMPT, composer.caret()
        )
        self.assertTrue(
            wide[cursor[0]].startswith(screen.INPUT_SIDE + " " + PROMPT + "keep")
        )
        self.assertIn("ssage", narrow[narrow_cursor[0]])
        self.assertIn("keep this", narrow[narrow_cursor[0] - 1])
        self.assertEqual(composer.text(), "keep this message")

    def test_a_multiline_message_keeps_its_caret_in_sight(self) -> None:
        comp = composition()
        comp.set_work(["state: idle"])
        text = "line one\nsecond line"
        lines, cursor = comp.frame(30, 16, text, PROMPT, text.index("second") + 6)
        self.assertIn("second line", "\n".join(lines))
        self.assertLess(cursor[0], len(lines))

    def test_the_drawn_rows_hold_the_width_the_window_gives_them(self) -> None:
        comp = composition()
        width = 31
        room = screen.input_room(width, PROMPT)
        text = "".join(str(index % 10) for index in range(room * 3))
        lines, _cursor = comp.input_lines(width, text, PROMPT, 0)
        rows = lines[1:-1]
        self.assertEqual(len(rows), 3)
        for index, row in enumerate(rows):
            head = PROMPT if index == 0 else " " * len(PROMPT)
            self.assertTrue(
                row.startswith(
                    screen.INPUT_SIDE + " " + head + text[index * room:(index + 1) * room]
                ),
                row,
            )
        self.assertEqual([len(piece) for _start, piece in screen.cell_rows(text, room)],
                         [room, room, room])

    def test_a_small_display_keeps_the_frame_and_the_caret_inside(self) -> None:
        comp = composition()
        comp.add_owner("an earlier question")
        comp.add_answer()
        comp.append_text("\n".join("answer %d" % index for index in range(20)))
        comp.finish(screen.DONE)
        comp.set_work(["state: idle"] * 8)
        text = "\n".join("line %d" % index for index in range(12))
        lines, cursor = comp.frame(24, 6, text, PROMPT, len(text))
        self.assertLessEqual(len(lines), 6)
        self.assertGreaterEqual(cursor[0], 0)
        self.assertLess(cursor[0], len(lines))
        self.assertIn("line 11", lines[cursor[0]])


if __name__ == "__main__":
    unittest.main()
