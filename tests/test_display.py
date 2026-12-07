"""The terminal model holds a control sequence the stream has not finished.

A terminal receives what the client wrote in whatever pieces the stream
delivers, so a piece may end in the middle of a control sequence. A terminal
waits for the rest of it: it neither shows those bytes nor loses the sequence.
The model the real-terminal proof reads its screen from does the same, so where
a read happens to end never changes what the proof sees.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.display import Display  # noqa: E402


def rows(display: Display):
    """The rows the display shows, without the cells no character reached."""
    shown = [row.rstrip() for row in display.text().split("\n")]
    while shown and not shown[-1]:
        shown.pop()
    return shown


class SplitSequenceTest(unittest.TestCase):
    """A control sequence delivered in more than one piece."""

    def test_an_erase_split_across_writes_still_erases(self) -> None:
        display = Display(20, 6)
        display.write("one\r\ntwo\r\nthree\r")
        display.write("\x1b[")
        display.write("J")
        self.assertEqual(rows(display), ["one", "two"])

    def test_the_bytes_of_a_split_sequence_are_never_shown(self) -> None:
        display = Display(20, 6)
        display.write("ab\x1b[")
        self.assertEqual(rows(display), ["ab"])
        display.write("2J")
        self.assertEqual(rows(display), [])

    def test_a_split_sequence_moves_the_cursor_as_one_write_would(self) -> None:
        whole = Display(20, 6)
        whole.write("one\r\ntwo\r\n\x1b[2A\rX")
        split = Display(20, 6)
        split.write("one\r\ntwo\r\n\x1b")
        split.write("[2")
        split.write("A\rX")
        self.assertEqual(rows(split), rows(whole))
        self.assertEqual(rows(split), ["Xne", "two"])

    def test_a_hat_that_starts_no_control_sequence_is_passed_over(self) -> None:
        display = Display(20, 6)
        display.write("a\x1bZb")
        self.assertEqual(rows(display), ["aZb"])
        # Nothing was held back, so what follows is shown at once.
        display.write("c")
        self.assertEqual(rows(display), ["aZbc"])


if __name__ == "__main__":
    unittest.main()
