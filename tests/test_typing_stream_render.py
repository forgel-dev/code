"""A live answer still arriving is rendered where it grew, never whole again.

An answer grows piece by piece at its end. Rendering it whole on every piece
makes the work of one arriving piece grow with the length of the answer and
holds the client busy while the owner types beside it. The rows of a growing
answer are the rows the full arriving renderer gives for the same text, and a
piece that joins a long answer costs no more than a piece that joins a short
one.
"""

from __future__ import annotations

import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import markup, screen  # noqa: E402

SAMPLES = [
    "plain paragraph line one\nline two\nline three\n",
    "# Heading\n\nA paragraph with *emphasis* and `code`.\n\n"
    "- one\n- two\n  continued\n- three\n",
    "Now a fence:\n```python\ndef x():\n    return 1\n\n# comment\n"
    "```\nafter\n",
    "Before\n\n| a | b |\n|---|---|\n| 1 | 2 |\n| 3 | 4 |\n\nAfter\n",
    "A quote:\n> quoted one\n> quoted two\n> - item\n\nafter\n",
    "--- a/file.py\n+++ b/file.py\n@@ -1 +1 @@\n-old\n+new\n\nprose\n",
    "para\n--- | not table\n---|---\na | b\n---|---\n",
    "line with | pipe\n---|---\ntail\n",
    "text\n\ntext with | pipe\n",
    "a\n\n\n\nb\n```\ncode\n```\nend\n",
]


def markdown_vocabulary():
    return [
        "plain words on a line",
        "# Heading",
        "## Another heading",
        "",
        "- bullet item",
        "  - nested bullet",
        "1. ordered",
        "  continuation line",
        "> quoted line",
        "> - quoted bullet",
        "---",
        "`code` and *emphasis* and **strong**",
        "```",
        "```python",
        "def f(x):",
        "    return x",
        "--- a/file.py",
        "+++ b/file.py",
        "@@ -1 +1 @@",
        "+added line",
        "-removed line",
        " context line",
        "| a | b |",
        "|---|---|",
        "| 1 | 2 |",
        "a | b",
        "---|---",
        "text with | pipe",
        "    indented code?",
        "![image](x)",
        "[link](http://x)",
    ]


class MatchingRowsTest(unittest.TestCase):
    """A growing answer's rows are the rows of the full arriving render."""

    def assert_prefixes_match(self, text: str, width: int, style: str) -> None:
        live = screen._Arriving()
        for end in range(1, len(text) + 1):
            piece = text[:end]
            self.assertEqual(
                live.rows_for(piece, width, style),
                screen.arriving_lines(piece, width, style),
                "rows differ at %d of %r (%s, width %d)"
                % (end, text, style, width),
            )

    def test_every_prefix_of_marked_up_answers_matches(self) -> None:
        for style in (markup.RAW, markup.MARKUP, markup.COLOUR):
            for width in (40, 80):
                for sample in SAMPLES:
                    self.assert_prefixes_match(sample, width, style)

    def test_random_documents_grown_by_pieces_match(self) -> None:
        rng = random.Random(7)
        vocabulary = markdown_vocabulary()
        for case in range(60):
            count = rng.randint(1, 20)
            text = "\n".join(rng.choice(vocabulary) for _ in range(count))
            if rng.random() < 0.7:
                text += "\n"
            style = rng.choice((markup.MARKUP, markup.COLOUR))
            width = rng.choice((30, 60, 80))
            live = screen._Arriving()
            index = 0
            while index < len(text):
                index = min(len(text), index + rng.randint(1, 7))
                piece = text[:index]
                self.assertEqual(
                    live.rows_for(piece, width, style),
                    screen.arriving_lines(piece, width, style),
                    "case %d differs at %r (%s, width %d)"
                    % (case, piece, style, width),
                )


class BoundedWorkTest(unittest.TestCase):
    """A piece joining a long answer costs what a piece joining a short one does."""

    def grow_cost(self, rows: int, added: int) -> int:
        """Rendered lines spent while ``added`` lines join an answer."""
        text = "\n".join(
            "row %05d of an answer with *markdown* and `code`" % index
            for index in range(rows)
        )
        live = screen._Arriving()
        live.rows_for(text, 80, markup.COLOUR)
        touched = 0
        original_inline = markup.inline
        original_span = screen.span_lines

        def count_inline(value: str):
            nonlocal touched
            touched += 1
            return original_inline(value)

        def count_span(*args, **kwargs):
            nonlocal touched
            touched += 1
            return original_span(*args, **kwargs)

        markup.inline = count_inline
        screen.span_lines = count_span
        try:
            current = text
            for index in range(added):
                current = current + "\npiece %d %s" % (index, "word" * 12)
                live.rows_for(current, 80, markup.COLOUR)
        finally:
            markup.inline = original_inline
            screen.span_lines = original_span
        return touched

    def test_a_piece_joining_a_long_answer_renders_only_that_piece(self) -> None:
        added = 40
        short = self.grow_cost(20, added)
        long = self.grow_cost(2000, added)
        self.assertLess(
            long,
            added * 6,
            "joining %d lines to a long answer rendered %d lines"
            % (added, long),
        )
        self.assertLessEqual(
            abs(long - short),
            10,
            "a piece joining a long answer rendered %d lines while the same "
            "piece joining a short answer rendered %d" % (long, short),
        )

    def test_a_growing_answer_keeps_its_rows_and_adds_the_new_ones(self) -> None:
        text = "\n".join(
            "row %05d of a growing answer" % index for index in range(2000)
        )
        live = screen._Arriving()
        before = live.rows_for(text, 80, markup.MARKUP)
        piece = "\nthe next line that just arrived"
        after = live.rows_for(text + piece, 80, markup.MARKUP)
        self.assertEqual(after[: len(before)], before)
        self.assertEqual(after[-1], "the next line that just arrived")


if __name__ == "__main__":
    unittest.main()
