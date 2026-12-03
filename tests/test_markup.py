"""Replies drawn as their constructs: structure, code, tables and plain fallback."""

from __future__ import annotations

import io
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import interactive, markup, screen, terminal  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.session import Session  # noqa: E402

# The terminal styling a drawn reply carries, so a test reads the text alone.
STYLING = re.compile(r"\x1b\[[0-9;]*m")

DOCUMENT = """\
# Release notes

The owner reads `forgel-code` answers as **structured** text with some
*emphasis* and a [link](https://example.test/notes).

## What changed

- the heading is a heading
- the list is a list
  - a nested entry

1. first step
2. second step

> a quoted line
> another quoted line

---

```python
def greet(name: str) -> str:
    return "hello " + name
count = 42
```

| name | kind  |
|:-----|------:|
| a    | first |
| b    | second |
"""

CODE = """\
# how many
def greet(name: str) -> str:
    return "hello " + name
count = 42
"""


def drawn(text: str, width: int = 80, style: str = markup.MARKUP) -> str:
    """The reply as the reader sees it, without the styling that carried it."""
    return "\n".join(plain(screen.reply_lines(text, width, style)))


def plain(lines) -> list:
    return [STYLING.sub("", line) for line in lines]


def words(text: str) -> list:
    return re.findall(r"[A-Za-z0-9]+", text)


class CompletedReplyTest(unittest.TestCase):
    def test_no_construct_delimiter_is_shown(self) -> None:
        shown = drawn(DOCUMENT)
        for delimiter in ("**", "`", "---", "|---", "|:", "- "):
            self.assertNotIn(delimiter, shown)
        for line in shown.split("\n"):
            for marker in ("#", "|", "> "):
                self.assertFalse(line.lstrip().startswith(marker), line)

    def test_every_word_is_shown_once_in_its_own_order(self) -> None:
        self.assertEqual(words(DOCUMENT), words(drawn(DOCUMENT)))

    def test_the_structure_of_the_reply_is_shown(self) -> None:
        lines = plain(screen.reply_lines(DOCUMENT, 80, markup.MARKUP))
        shown = "\n".join(lines)
        self.assertIn(screen.HEADING_MARK + "Release notes", shown)
        self.assertIn(screen.BULLET + "the heading is a heading", shown)
        self.assertIn("  " + screen.BULLET + "a nested entry", shown)
        self.assertIn("1. first step", shown)
        self.assertIn(screen.QUOTE_MARK + " a quoted line", shown)
        self.assertIn(screen.RULE * 20, shown)
        self.assertIn(screen.FENCE_OPEN, shown)
        self.assertIn(screen.FENCE_CLOSE, shown)
        self.assertIn(screen.TABLE_CROSS, shown)

    def test_a_table_keeps_its_rows_and_marks_its_header(self) -> None:
        lines = plain(screen.reply_lines(DOCUMENT, 80, markup.MARKUP))
        start = next(
            index
            for index, line in enumerate(lines)
            if screen.TABLE_BAR in line and "kind" in line
        )
        table = lines[start:start + 4]
        self.assertTrue(table[0].startswith("name"))
        self.assertIn("kind", table[0])
        self.assertIn(screen.TABLE_CROSS, table[1])
        self.assertIn("first", table[2])
        self.assertIn("second", table[3])
        self.assertEqual(len(table), 4)

    def test_emphasis_and_inline_code_are_carried_by_styling(self) -> None:
        shown = "\n".join(screen.reply_lines(DOCUMENT, 80, markup.COLOUR))
        self.assertIn("\x1b[1mstructured\x1b[0m", shown)
        self.assertIn("\x1b[3memphasis\x1b[0m", shown)
        self.assertIn("\x1b[36mforgel-code\x1b[0m", shown)


class MalformedReplyTest(unittest.TestCase):
    def test_an_unclosed_emphasis_stays_as_it_was_written(self) -> None:
        self.assertIn("an **open emphasis", drawn("an **open emphasis"))

    def test_an_unknown_construct_stays_as_it_was_written(self) -> None:
        self.assertIn("~~struck~~", drawn("~~struck~~"))

    def test_an_unclosed_link_stays_as_it_was_written(self) -> None:
        self.assertIn("[label](https://example.test", drawn("[label](https://example.test"))

    def test_a_malformed_table_stays_as_it_was_written(self) -> None:
        source = "| a | b |\n| not a delimiter |"
        self.assertIn(source, drawn(source))

    def test_an_image_stays_as_it_was_written(self) -> None:
        self.assertIn("![alt](picture.png)", drawn("![alt](picture.png)"))

    def test_an_unclosed_fence_is_shown_as_code_as_it_arrives(self) -> None:
        source = "```python\n" + CODE + "```\n"
        code_rows = plain(screen.reply_lines(source, 80, markup.MARKUP))[1:-1]
        for end in range(len("```python\nx"), len(source) + 1):
            arriving = plain(screen.reply_lines(source[:end], 80, markup.MARKUP))
            self.assertTrue(arriving[0].startswith(screen.FENCE_OPEN), source[:end])
            self.assertTrue(
                arriving[-1].startswith(screen.FENCE_CLOSE), source[:end]
            )
            rows = arriving[1:-1]
            self.assertEqual(rows[:-1], code_rows[:len(rows) - 1])
            self.assertTrue(code_rows[len(rows) - 1].startswith(rows[-1]), rows[-1])


class CodeBlockTest(unittest.TestCase):
    def test_a_declared_language_tells_its_tokens_apart(self) -> None:
        shown = "\n".join(screen.reply_lines("```python\n" + CODE + "```\n", 80, markup.COLOUR))
        self.assertIn("\x1b[2;37m# how many\x1b[0m", shown)
        self.assertIn("\x1b[1;35mdef\x1b[0m", shown)
        self.assertIn('\x1b[32m"hello "\x1b[0m', shown)
        self.assertIn("\x1b[36m42\x1b[0m", shown)

    def test_the_code_itself_is_unchanged(self) -> None:
        lines = plain(screen.reply_lines("```python\n" + CODE + "```\n", 80, markup.COLOUR))
        code = [line[len(screen.CODE_INDENT):] for line in lines[1:-1]]
        self.assertEqual(code, CODE.rstrip("\n").split("\n"))

    def test_an_undeclared_language_is_a_delimited_block(self) -> None:
        lines = plain(screen.reply_lines("```\nx = 1\n```\n", 80, markup.MARKUP))
        self.assertTrue(lines[0].startswith(screen.FENCE_OPEN))
        self.assertEqual(lines[1], screen.CODE_INDENT + "x = 1")
        self.assertTrue(lines[-1].startswith(screen.FENCE_CLOSE))

    def test_an_unknown_language_is_a_delimited_block_without_colour(self) -> None:
        lines = screen.reply_lines("```brainfuck\n+->\n```\n", 80, markup.COLOUR)
        shown = [STYLING.sub("", line) for line in lines]
        self.assertIn("brainfuck", shown[0])
        self.assertEqual(shown[1], screen.CODE_INDENT + "+->")


class WideContentTest(unittest.TestCase):
    def test_a_code_line_wider_than_the_window_is_fully_reachable(self) -> None:
        code = "value = " + "1" * 60 + "  # " + "tail" * 8
        lines = plain(screen.reply_lines("```python\n" + code + "\n```\n", 30, markup.MARKUP))
        body = [line[len(screen.CODE_INDENT):] for line in lines[1:-1]]
        self.assertGreater(len(body), 1)
        self.assertEqual("".join(body), code)
        for row in body:
            self.assertLessEqual(screen.cell_width(row), 30 - len(screen.CODE_INDENT))

    def test_a_code_line_never_merges_into_the_prose_around_it(self) -> None:
        text = "before the block\n\n```python\nx = 1\n```\n\nafter the block\n"
        lines = plain(screen.reply_lines(text, 40, markup.MARKUP))
        self.assertEqual(lines[0], "before the block")
        self.assertEqual(lines[1], "")
        self.assertTrue(lines[2].startswith(screen.FENCE_OPEN))
        self.assertEqual(lines[3], screen.CODE_INDENT + "x = 1")
        self.assertTrue(lines[4].startswith(screen.FENCE_CLOSE))
        self.assertEqual(lines[5], "")
        self.assertEqual(lines[6], "after the block")

    def test_a_table_wider_than_the_window_labels_every_cell(self) -> None:
        text = (
            "| first column | second column |\n"
            "|---|---|\n"
            "| one | two |\n"
            "| three | four |\n"
        )
        shown = [" ".join(line.split()) for line in drawn(text, 20).split("\n")]
        self.assertIn("first column: one", shown)
        self.assertIn("second column: two", shown)
        self.assertIn("first column: three", shown)
        self.assertIn("second column: four", shown)

    def test_a_fitting_table_is_aligned_by_column(self) -> None:
        text = "| name | count |\n|---|---:|\n| a | 1 |\n| longer | 22 |\n"
        lines = drawn(text, 60).split("\n")
        self.assertEqual(len(lines), 4)
        rows = [line for line in lines if screen.TABLE_BAR in line]
        self.assertEqual(len({self.column(line) for line in rows}), 1)
        self.assertTrue(rows[1].rstrip().endswith("1"))
        self.assertTrue(rows[2].rstrip().endswith("22"))

    def test_a_wide_character_is_measured_as_two_cells(self) -> None:
        text = "| 名前 | 種別 |\n|---|---|\n| あ | い |\n"
        rows = [line for line in drawn(text, 60).split("\n") if screen.TABLE_BAR in line]
        self.assertEqual(len({self.column(line) for line in rows}), 1)

    def column(self, line: str) -> int:
        """The cell the second column starts at, measured as the terminal does."""
        return screen.cell_width(line[:line.index(screen.TABLE_BAR)])


class UnstyledSurfaceTest(unittest.TestCase):
    def test_without_colour_no_styling_reaches_the_reader(self) -> None:
        for line in screen.reply_lines(DOCUMENT, 80, markup.MARKUP):
            self.assertNotIn("\x1b", line)

    def test_without_colour_the_structure_still_reads(self) -> None:
        shown = drawn(DOCUMENT)
        self.assertIn(screen.HEADING_MARK, shown)
        self.assertIn(screen.BULLET, shown)
        self.assertIn(screen.QUOTE_MARK, shown)
        self.assertIn(screen.RULE, shown)
        self.assertIn(screen.FENCE_OPEN, shown)
        self.assertIn(screen.TABLE_CROSS, shown)


class StreamingTest(unittest.TestCase):
    """What the reader sees while the answer is still arriving."""

    STREAMED = (
        "# Answer\n"
        "\n"
        "Some **structured** words with `code`.\n"
        "\n"
        "- one entry\n"
        "- two entry\n"
        "\n"
        "1. first\n"
        "2. second\n"
        "\n"
        "> quoted\n"
        "\n"
        "---\n"
        "\n"
        "```python\n"
        "x = 1\n"
        "```\n"
    )

    def test_no_word_is_shown_twice_or_lost_as_text_arrives(self) -> None:
        settled = words(drawn(self.STREAMED))
        for end in range(1, len(self.STREAMED) + 1):
            shown = words(drawn(self.STREAMED[:end]))
            if not shown:
                continue
            self.assertLessEqual(len(shown), len(settled), self.STREAMED[:end])
            self.assertEqual(shown[:-1], settled[:len(shown) - 1], self.STREAMED[:end])
            self.assertTrue(
                settled[len(shown) - 1].startswith(shown[-1]), self.STREAMED[:end]
            )

    def test_a_completed_construct_keeps_its_form_while_text_arrives(self) -> None:
        heading = plain(screen.reply_lines("# Answer\n", 60, markup.MARKUP))
        for end in range(len("# Answer\n"), len(self.STREAMED) + 1):
            shown = plain(screen.reply_lines(self.STREAMED[:end], 60, markup.MARKUP))
            self.assertEqual(shown[0], heading[0], self.STREAMED[:end])

    def test_a_settled_answer_is_the_formatted_completed_reply(self) -> None:
        labels = {"dialog": "dialog", "answer": "answer", "state": "state", "you": "you"}
        comp = screen.Composition(labels, markup.MARKUP)
        comp.add_answer()
        for end in range(0, len(self.STREAMED), 7):
            comp.append_text(self.STREAMED[end:end + 7])
            comp.answer_lines(60)
        comp.finish(screen.DONE)
        self.assertEqual(
            comp.answer_lines(60),
            screen.reply_lines(self.STREAMED, 60, markup.MARKUP),
        )


CHANGE = """\
--- a/src/app.py
+++ b/src/app.py
@@ -1,4 +1,5 @@
 import os
-print('goodbye')
+print('hello')
+print('world')
 the end
"""


class FileChangeTest(unittest.TestCase):
    """A file change in an answer, drawn as the diff it is written as."""

    def rows(self, text: str, width: int = 60) -> list:
        """The drawn lines of a change, without its delimiters or its file."""
        lines = plain(screen.reply_lines(text, width, markup.MARKUP))
        start = next(
            index
            for index, line in enumerate(lines)
            if line.startswith(screen.FENCE_OPEN)
        )
        stop = max(
            index
            for index, line in enumerate(lines)
            if line.startswith(screen.FENCE_CLOSE)
        )
        return [
            line
            for line in lines[start + 1:stop]
            if not line.startswith(screen.CODE_INDENT + screen.DIFF_FILE)
        ]

    def test_a_change_in_an_answer_is_drawn_as_its_diff(self) -> None:
        shown = "\n".join(plain(screen.reply_lines(CHANGE, 60, markup.MARKUP)))
        self.assertIn(screen.FENCE_OPEN, shown)
        self.assertIn("src/app.py", shown)
        self.assertNotIn("@@", shown)
        self.assertNotIn("--- a/", shown)
        self.assertNotIn("+++ b/", shown)

    def test_the_files_it_touches_are_named(self) -> None:
        shown = "\n".join(plain(screen.reply_lines(CHANGE, 60, markup.MARKUP)))
        self.assertEqual(shown.count("src/app.py"), 1)

    def test_its_lines_keep_the_order_they_were_written_in(self) -> None:
        rows = self.rows(CHANGE)
        self.assertEqual(
            rows,
            [
                screen.CODE_INDENT + "  import os",
                screen.CODE_INDENT + "- print('goodbye')",
                screen.CODE_INDENT + "+ print('hello')",
                screen.CODE_INDENT + "+ print('world')",
                screen.CODE_INDENT + "  the end",
            ],
        )

    def test_added_removed_and_kept_lines_are_told_apart_without_colour(self) -> None:
        rows = self.rows(CHANGE)
        added = [row for row in rows if "print('hello')" in row][0]
        removed = [row for row in rows if "print('goodbye')" in row][0]
        kept = [row for row in rows if "the end" in row][0]
        self.assertTrue(added.startswith(screen.CODE_INDENT + screen.DIFF_ADDED))
        self.assertTrue(removed.startswith(screen.CODE_INDENT + screen.DIFF_REMOVED))
        self.assertTrue(kept.startswith(screen.CODE_INDENT + screen.DIFF_CONTEXT))
        self.assertFalse(kept.startswith(screen.CODE_INDENT + screen.DIFF_ADDED))
        self.assertNotIn("\x1b", "\n".join(screen.reply_lines(CHANGE, 60, markup.MARKUP)))

    def test_the_content_of_every_line_is_what_the_answer_wrote(self) -> None:
        rows = self.rows(CHANGE)
        written = [line for line in CHANGE.split("\n")[3:]]
        for row, line in zip(rows, written):
            self.assertEqual(row[len(screen.CODE_INDENT) + 2:], line[1:])

    def test_a_block_that_declares_itself_a_change_is_a_diff(self) -> None:
        text = "```diff\n" + CHANGE + "```\n"
        rows = self.rows(text)
        self.assertEqual(rows, self.rows(CHANGE))
        shown = plain(screen.reply_lines(text, 60, markup.MARKUP))[0]
        self.assertTrue(shown.startswith(screen.FENCE_OPEN + " diff "), shown)

    def test_a_line_a_change_does_not_write_stays_as_written(self) -> None:
        text = (
            "```diff\nindex abc..def 100644\n--- a/x.py\n+++ b/x.py\n"
            "@@ -1 +1 @@\n-old\n+new\n```\n"
        )
        lines = plain(screen.reply_lines(text, 60, markup.MARKUP))
        shown = "\n".join(lines)
        self.assertTrue(lines[0].startswith(screen.FENCE_OPEN + " diff "), lines)
        self.assertIn("index abc..def 100644", shown)
        self.assertIn(screen.DIFF_FILE + "x.py", shown)
        self.assertIn(screen.CODE_INDENT + screen.DIFF_ADDED + " new", shown)

    def test_a_line_wider_than_the_window_is_kept_whole(self) -> None:
        line = "value = " + "1" * 50
        text = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-" + line + "\n+x\n"
        rows = self.rows(text, 30)
        start = next(
            index
            for index, row in enumerate(rows)
            if row.startswith(screen.CODE_INDENT + screen.DIFF_REMOVED)
        )
        removed = [rows[start]]
        for row in rows[start + 1:]:
            if row.startswith(screen.CODE_INDENT + screen.DIFF_ADDED):
                break
            removed.append(row)
        self.assertGreater(len(removed), 1)
        content = removed[0][len(screen.CODE_INDENT) + 2:]
        content += "".join(row[len(screen.CODE_INDENT):] for row in removed[1:])
        self.assertEqual(content, line)
        for row in rows:
            self.assertLessEqual(screen.cell_width(row), 30, row)

    def test_a_change_never_merges_into_the_prose_around_it(self) -> None:
        text = "before\n\n" + CHANGE + "\nafter\n"
        lines = plain(screen.reply_lines(text, 60, markup.MARKUP))
        self.assertEqual(lines[0], "before")
        self.assertEqual(lines[1], "")
        self.assertTrue(lines[2].startswith(screen.FENCE_OPEN))
        self.assertTrue(lines[3].startswith(screen.CODE_INDENT + screen.DIFF_FILE))
        self.assertEqual(lines[-2], "")
        self.assertTrue(lines[-3].startswith(screen.FENCE_CLOSE))
        self.assertEqual(lines[-1], "after")

    def test_a_change_in_a_quote_is_drawn_inside_the_quote(self) -> None:
        quoted = "\n".join("> " + line for line in CHANGE.split("\n"))
        lines = plain(screen.reply_lines(quoted, 60, markup.MARKUP))
        self.assertTrue(
            all(line.startswith(screen.QUOTE_MARK) for line in lines), lines
        )
        self.assertIn("src/app.py", "\n".join(lines))
        self.assertTrue(
            any(screen.DIFF_ADDED in line for line in lines),
            lines,
        )

    def test_a_change_of_several_files_names_each_of_them(self) -> None:
        second = (
            "--- a/docs/notes.md\n+++ b/docs/notes.md\n"
            "@@ -1 +1 @@\n- old\n+ new\n"
        )
        lines = plain(screen.reply_lines(CHANGE + second, 60, markup.MARKUP))
        names = [line for line in lines if screen.DIFF_FILE in line]
        self.assertEqual(
            names,
            [
                screen.CODE_INDENT + screen.DIFF_FILE + "src/app.py",
                screen.CODE_INDENT + screen.DIFF_FILE + "docs/notes.md",
            ],
        )

    def test_a_new_file_is_named_by_the_name_it_gets(self) -> None:
        text = "--- /dev/null\n+++ b/src/new.py\n@@ -0,0 +1 @@\n+print('new')\n"
        lines = plain(screen.reply_lines(text, 60, markup.MARKUP))
        names = [line for line in lines if screen.DIFF_FILE in line]
        self.assertEqual(names, [screen.CODE_INDENT + screen.DIFF_FILE + "src/new.py"])

    def test_a_header_with_no_change_stays_as_it_was_written(self) -> None:
        text = "--- a/src/app.py\nand then the sentence goes on\n"
        shown = "\n".join(plain(screen.reply_lines(text, 60, markup.MARKUP)))
        self.assertIn("--- a/src/app.py", shown)
        self.assertIn("and then the sentence goes on", shown)
        self.assertNotIn(screen.DIFF_FILE, shown)

    def test_a_settled_change_stays_drawn_in_the_conversation(self) -> None:
        labels = dict.fromkeys(("dialog", "answer", "state", "you"), "area")
        comp = screen.Composition(labels, markup.MARKUP)
        comp.add_owner("change it")
        comp.add_answer()
        comp.append_text("```diff\n" + CHANGE + "```\n")
        comp.finish(screen.DONE)
        shown = "\n".join(comp.conversation(60))
        self.assertIn("src/app.py", shown)
        self.assertIn(
            screen.CODE_INDENT + screen.DIFF_ADDED + " print('hello')", shown
        )
        self.assertNotIn("@@", shown)

    def test_a_change_is_laid_out_again_for_a_new_width(self) -> None:
        narrow = plain(screen.reply_lines(CHANGE, 24, markup.MARKUP))
        wide = plain(screen.reply_lines(CHANGE, 60, markup.MARKUP))
        for row in narrow:
            self.assertLessEqual(screen.cell_width(row), 24, row)
        for row in wide:
            self.assertLessEqual(screen.cell_width(row), 60, row)
        self.assertIn("src/app.py", "\n".join(narrow))
        self.assertIn("print('hello')", "\n".join(wide))


class ArrivingChangeTest(unittest.TestCase):
    """What the reader sees of a change while the answer is still arriving."""

    TEXT = "```diff\n" + CHANGE + "```\n"

    def test_a_change_is_drawn_as_a_diff_from_the_fence_that_opens_it(self) -> None:
        for end in range(len("```diff\n"), len(self.TEXT) + 1):
            lines = plain(screen.reply_lines(self.TEXT[:end], 60, markup.MARKUP))
            self.assertTrue(lines[0].startswith(screen.FENCE_OPEN), self.TEXT[:end])
            self.assertTrue(lines[-1].startswith(screen.FENCE_CLOSE), self.TEXT[:end])

    def test_the_lines_that_arrived_never_change_once_they_are_drawn(self) -> None:
        settled = FileChangeTest().rows(self.TEXT)
        for end in range(len("```diff\n"), len(self.TEXT) + 1):
            if not self.TEXT[:end].endswith("\n"):
                # A line still arriving may still grow into what it will be.
                continue
            arrived = FileChangeTest().rows(self.TEXT[:end])
            self.assertEqual(arrived, settled[:len(arrived)], self.TEXT[:end])

    def test_the_files_name_never_changes_once_it_is_drawn(self) -> None:
        for end in range(len("```diff\n"), len(self.TEXT) + 1):
            if not self.TEXT[:end].endswith("\n"):
                continue
            shown = plain(screen.reply_lines(self.TEXT[:end], 60, markup.MARKUP))
            names = [line for line in shown if screen.DIFF_FILE in line]
            for name in names:
                self.assertEqual(
                    name, screen.CODE_INDENT + screen.DIFF_FILE + "src/app.py"
                )

    def test_a_settled_change_is_drawn_as_the_completed_answer(self) -> None:
        labels = {"dialog": "dialog", "answer": "answer", "state": "state", "you": "you"}
        comp = screen.Composition(labels, markup.MARKUP)
        comp.add_answer()
        for end in range(0, len(self.TEXT), 5):
            comp.append_text(self.TEXT[end:end + 5])
            comp.answer_lines(60)
        comp.finish(screen.DONE)
        self.assertEqual(
            comp.answer_lines(60),
            screen.reply_lines(self.TEXT, 60, markup.MARKUP),
        )


class CompositionPresentationTest(unittest.TestCase):
    LABELS = {
        "dialog": "dialog",
        "answer": "answer",
        "state": "state",
        "you": "you",
        "interrupted": "(interrupted)",
        "above": "… %d earlier lines",
    }

    def test_the_answer_is_read_as_its_constructs(self) -> None:
        comp = screen.Composition(dict(self.LABELS), markup.MARKUP)
        comp.add_answer()
        comp.append_text("# Title\n\n- one\n")
        comp.finish(screen.DONE)
        shown = "\n".join(comp.conversation(60))
        self.assertIn(screen.HEADING_MARK + "Title", shown)
        self.assertIn(screen.BULLET + "one", shown)
        self.assertNotIn("# Title", shown)

    def test_a_plain_surface_is_shown_the_text_it_was_written_as(self) -> None:
        comp = screen.Composition(dict(self.LABELS))
        comp.add_answer()
        comp.append_text("# Title\n\n- one\n")
        comp.finish(screen.DONE)
        shown = "\n".join(comp.conversation(60))
        self.assertIn("# Title", shown)
        self.assertIn("- one", shown)

    def test_the_sessions_own_wording_is_never_read_as_markup(self) -> None:
        comp = screen.Composition(dict(self.LABELS), markup.MARKUP)
        comp.add_answer()
        comp.add(screen.Item(screen.NOTICE, {"text": "state: **ready**"}))
        comp.finish(screen.DONE)
        self.assertIn("**ready**", "\n".join(comp.conversation(60)))

    def test_scrolling_back_keeps_an_earlier_answer_formatted(self) -> None:
        comp = screen.Composition(dict(self.LABELS), markup.MARKUP)
        comp.add_owner("first")
        comp.add_answer()
        comp.append_text("# Title\n\n- one\n- two\n")
        comp.finish(screen.DONE)
        for index in range(10):
            comp.add_owner("later message %d" % index)
        comp.set_work(["state: idle"])
        # The answer is drawn once, formatted, and stays that way in the rows
        # the terminal keeps for scrolling back over.
        written: list = []
        screen.LogPainter(written.append, 40).paint(comp)
        drawn = "".join(written)
        self.assertIn(screen.HEADING_MARK + "Title", drawn)
        self.assertIn(screen.BULLET + "one", drawn)
        self.assertNotIn("# Title", drawn)
        shown = "\n".join(comp.conversation(40))
        self.assertIn(screen.HEADING_MARK + "Title", shown)
        self.assertIn(screen.BULLET + "one", shown)
        self.assertNotIn("# Title", shown)


class SurfaceTest(unittest.TestCase):
    """Which surface shows a reply as structure, and which shows it as text."""

    class Stream:
        def __init__(self, tty: bool) -> None:
            self.tty = tty
            self.written: list = []

        def isatty(self) -> bool:
            return self.tty

        def write(self, text: str) -> None:
            self.written.append(text)

        def flush(self) -> None:
            pass

    class Terminal:
        def __init__(self, tty: bool, colour: bool) -> None:
            self.tty = tty
            self.paints: list = []
            self.with_colour = colour

        def is_tty(self) -> bool:
            return self.tty

        def colour(self) -> bool:
            return self.with_colour

        def size(self):
            return (80, 24)

        def paint(self, lines, cursor=None) -> None:
            self.paints.append(list(lines))

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Session(Path(self.tmp.name) / "session.json")
        self.saved = dict(os.environ)
        self.addCleanup(self.restore)

    def restore(self) -> None:
        os.environ.clear()
        os.environ.update(self.saved)

    def session(self, tty: bool, colour: bool = True):
        return interactive.InteractiveSession(
            Engine("forgel", 30),
            self.store,
            io.StringIO(),
            io.StringIO(),
            terminal=self.Terminal(tty, colour),
        )

    def test_a_terminal_with_colour_shows_a_reply_as_its_constructs(self) -> None:
        self.assertEqual(self.session(True, True).reply_style(), markup.COLOUR)

    def test_a_terminal_without_colour_shows_the_structure_alone(self) -> None:
        self.assertEqual(self.session(True, False).reply_style(), markup.MARKUP)

    def test_a_captured_stream_stays_plain(self) -> None:
        self.assertEqual(self.session(False, True).reply_style(), markup.RAW)

    def test_the_terminal_states_whether_it_shows_colour(self) -> None:
        out = self.Stream(True)
        shown = terminal.Terminal(out, out, size=(80, 24))
        os.environ.pop("NO_COLOR", None)
        os.environ["TERM"] = "xterm-256color"
        self.assertTrue(shown.colour())
        os.environ["TERM"] = "dumb"
        self.assertFalse(shown.colour())
        os.environ["TERM"] = "xterm-256color"
        os.environ["NO_COLOR"] = "1"
        self.assertFalse(shown.colour())

    def test_a_stream_that_is_not_a_terminal_never_shows_colour(self) -> None:
        out = self.Stream(False)
        self.assertFalse(terminal.Terminal(out, out, size=(80, 24)).colour())


class MarkupReadingTest(unittest.TestCase):
    def test_a_heading_keeps_its_text_and_loses_only_its_marker(self) -> None:
        block = markup.parse("### A heading ###")[0]
        self.assertEqual(block.kind, markup.HEADING)
        self.assertEqual(block.level, 3)
        self.assertEqual(screen.plain_spans(block.spans), "A heading")

    def test_a_hash_inside_a_heading_is_text(self) -> None:
        block = markup.parse("# C# notes")[0]
        self.assertEqual(screen.plain_spans(block.spans), "C# notes")

    def test_a_list_keeps_its_numbers_and_its_nesting(self) -> None:
        block = markup.parse("3. third\n4. fourth\n  - nested")[0]
        self.assertEqual(block.kind, markup.LIST)
        self.assertEqual([item.number for item in block.items], [3, 4, 0])
        self.assertEqual([item.depth for item in block.items], [0, 0, 1])

    def test_a_quote_is_read_as_the_blocks_it_quotes(self) -> None:
        block = markup.parse("> - quoted entry")[0]
        self.assertEqual(block.kind, markup.QUOTE)
        self.assertEqual(block.blocks[0].kind, markup.LIST)

    def test_an_underscore_inside_a_word_is_part_of_the_word(self) -> None:
        spans = markup.inline("call snake_case_name now")
        self.assertEqual([span.kind for span in spans], [markup.TEXT])
        self.assertEqual(spans[0].text, "call snake_case_name now")

    def test_an_escaped_marker_is_text(self) -> None:
        spans = markup.inline(r"a \*not emphasis\* here")
        self.assertEqual("".join(span.text for span in spans), "a *not emphasis* here")

    def test_a_code_span_keeps_its_content(self) -> None:
        spans = markup.inline("run `forgel-code status` now")
        self.assertEqual(
            [(span.kind, span.text) for span in spans],
            [(markup.TEXT, "run "), (markup.CODE, "forgel-code status"),
             (markup.TEXT, " now")],
        )

    def test_a_link_keeps_its_text_and_its_target(self) -> None:
        spans = markup.inline("[notes](https://example.test/notes)")
        self.assertEqual(
            [(span.kind, span.text, span.target) for span in spans],
            [(markup.LINK, "notes", "https://example.test/notes")],
        )

    def test_code_of_a_language_keeps_every_character_in_its_tokens(self) -> None:
        for language in ("python", "javascript", "go", "rust", "sql", "shell", "json"):
            for line in CODE.split("\n"):
                tokens = markup.highlight([line], language)[0]
                self.assertEqual("".join(token.text for token in tokens), line, language)

    def test_an_unknown_language_has_no_token_kinds(self) -> None:
        tokens = markup.highlight(["x = 1"], "brainfuck")[0]
        self.assertEqual([token.kind for token in tokens], [markup.PLAIN])

    def test_a_language_name_is_read_in_its_common_forms(self) -> None:
        self.assertIs(markup.language_of("py"), markup.language_of("python"))
        self.assertIs(markup.language_of("JS"), markup.language_of("javascript"))
        self.assertIsNone(markup.language_of(""))
        self.assertIsNone(markup.language_of("brainfuck"))


if __name__ == "__main__":
    unittest.main()
