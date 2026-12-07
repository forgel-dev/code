"""The composable input of the session: a caret inside text that may have lines.

The composer holds the text the owner is writing, the caret inside it and the
messages already submitted. Text has no length limit; a caret moves anywhere,
including the start and the end of a line and the boundary of a word, and every
edit takes effect at the caret. A long line is drawn over several rows, and the
caret moves over those rows as the owner sees them. Submitted messages are
recalled from the history, edited and submitted again.
"""

from __future__ import annotations

from typing import List, Optional, Tuple

from .keys import Key
from .screen import cell_rows, cell_width

WORD_CHARACTERS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"
)


def _is_word(character: str) -> bool:
    return character in WORD_CHARACTERS or (
        character.isalnum() and not character.isspace()
    )


def _fitting(piece: str, column: int) -> int:
    """How many characters of ``piece`` the first ``column`` of its cells hold."""
    used = 0
    for index, character in enumerate(piece):
        size = cell_width(character)
        if used + size > column:
            return index
        used += size
    return len(piece)


class Composer:
    """The text being composed, its caret and the messages already sent."""

    def __init__(
        self, history: Optional[List[str]] = None, width: Optional[int] = None
    ) -> None:
        self.lines: List[str] = [""]
        self.row = 0
        self.col = 0
        # The cells one drawn row of the input window gives the message; while
        # it is unset a typed line is drawn as one row.
        self.width = width
        self.history: List[str] = list(history or [])
        # The text that was being composed before the history was entered.
        self.draft: str = ""
        self.history_index: Optional[int] = None
        self.kill_buffer: str = ""

    # -- text -----------------------------------------------------------

    def text(self) -> str:
        """The composed text exactly as it stands, lines included."""
        return "\n".join(self.lines)

    def caret(self) -> int:
        """Where the caret is in the composed text, counted from its start."""
        return sum(len(line) + 1 for line in self.lines[:self.row]) + self.col

    def empty(self) -> bool:
        return not self.text().strip()

    def replace(self, text: str) -> None:
        """Make ``text`` the composed text, the caret at its end."""
        self.lines = text.split("\n") if text else [""]
        self.row = len(self.lines) - 1
        self.col = len(self.lines[-1])

    def clear(self) -> None:
        self.lines = [""]
        self.row = 0
        self.col = 0
        self.history_index = None
        self.draft = ""

    def insert(self, text: str) -> None:
        """Insert text at the caret; a line break in it starts a new line."""
        if not text:
            return
        parts = text.split("\n")
        line = self.lines[self.row]
        head, tail = line[:self.col], line[self.col:]
        if len(parts) == 1:
            self.lines[self.row] = head + parts[0] + tail
            self.col += len(parts[0])
            return
        self.lines[self.row] = head + parts[0]
        self.lines[self.row + 1:self.row + 1] = parts[1:]
        for offset in range(1, len(parts)):
            self.lines[self.row + offset] = parts[offset] + (
                tail if offset == len(parts) - 1 else ""
            )
        self.row += len(parts) - 1
        self.col = len(parts[-1])

    def newline(self) -> None:
        """Break the line at the caret, keeping both parts of the message."""
        self.insert("\n")

    # -- caret ----------------------------------------------------------

    def left(self) -> None:
        if self.col > 0:
            self.col -= 1
        elif self.row > 0:
            self.row -= 1
            self.col = len(self.lines[self.row])

    def right(self) -> None:
        if self.col < len(self.lines[self.row]):
            self.col += 1
        elif self.row < len(self.lines) - 1:
            self.row += 1
            self.col = 0

    def up(self) -> bool:
        """Move the caret one drawn row up; ``False`` when it cannot move.

        The rows are the ones the input window draws, so a long line that wraps
        over several rows is walked as the owner sees it. On the first row of a
        message drawn over several rows the caret goes to the start of the text
        and stays inside the message; on a message drawn as one row it cannot
        move, so the history is reachable from there.
        """
        rows = self._rows()
        index, column = self._place(rows)
        if index > 0:
            self._land(rows, index - 1, column)
            return True
        if len(rows) == 1:
            return False
        self.row = 0
        self.col = 0
        return True

    def down(self) -> bool:
        """Move the caret one drawn row down; ``False`` when it cannot move.

        The last row of a message drawn over several rows puts the caret at the
        end of the text, and a message drawn as one row leaves the caret where
        it is, so the history is reachable from there.
        """
        rows = self._rows()
        index, column = self._place(rows)
        if index < len(rows) - 1:
            self._land(rows, index + 1, column)
            return True
        if len(rows) == 1:
            return False
        self.row = len(self.lines) - 1
        self.col = len(self.lines[-1])
        return True

    def _rows(self) -> List[Tuple[int, int, str]]:
        """Every row the message is drawn in: its line, its start and its text."""
        rows: List[Tuple[int, int, str]] = []
        for index, line in enumerate(self.lines):
            pieces = (
                [(0, line)]
                if self.width is None
                else cell_rows(line, self.width)
            )
            rows.extend((index, start, piece) for start, piece in pieces)
        return rows

    def _place(self, rows: List[Tuple[int, int, str]]) -> Tuple[int, int]:
        """The row of ``rows`` the caret is drawn on, and its column in cells."""
        place = (0, 0)
        for index, (line, start, piece) in enumerate(rows):
            if line != self.row:
                continue
            place = (index, cell_width(piece[:max(0, self.col - start)]))
            if self.col < start + len(piece):
                break
        return place

    def _land(
        self, rows: List[Tuple[int, int, str]], index: int, column: int
    ) -> None:
        """Put the caret on ``rows[index]`` at ``column`` cells, as far as it goes."""
        line, start, piece = rows[index]
        self.row = line
        self.col = start + _fitting(piece, column)

    def home(self) -> None:
        self.col = 0

    def end(self) -> None:
        self.col = len(self.lines[self.row])

    def word_left(self) -> None:
        line = self.lines[self.row]
        position = self.col
        while position > 0 and not _is_word(line[position - 1]):
            position -= 1
        while position > 0 and _is_word(line[position - 1]):
            position -= 1
        self.col = position

    def word_right(self) -> None:
        line = self.lines[self.row]
        position = self.col
        while position < len(line) and not _is_word(line[position]):
            position += 1
        while position < len(line) and _is_word(line[position]):
            position += 1
        self.col = position

    # -- edits ----------------------------------------------------------

    def backspace(self) -> None:
        if self.col > 0:
            line = self.lines[self.row]
            self.lines[self.row] = line[:self.col - 1] + line[self.col:]
            self.col -= 1
        elif self.row > 0:
            previous = self.lines[self.row - 1]
            line = self.lines.pop(self.row)
            self.row -= 1
            self.col = len(previous)
            self.lines[self.row] = previous + line

    def delete(self) -> None:
        line = self.lines[self.row]
        if self.col < len(line):
            self.lines[self.row] = line[:self.col] + line[self.col + 1:]
        elif self.row < len(self.lines) - 1:
            following = self.lines.pop(self.row + 1)
            self.lines[self.row] = line + following

    def kill_word_left(self) -> None:
        line = self.lines[self.row]
        start = self.col
        while start > 0 and not _is_word(line[start - 1]):
            start -= 1
        while start > 0 and _is_word(line[start - 1]):
            start -= 1
        if start == self.col and self.col > 0:
            start = self.col - 1
        self.kill_buffer = line[start:self.col]
        self.lines[self.row] = line[:start] + line[self.col:]
        self.col = start

    def kill_word_right(self) -> None:
        line = self.lines[self.row]
        end = self.col
        while end < len(line) and not _is_word(line[end]):
            end += 1
        while end < len(line) and _is_word(line[end]):
            end += 1
        self.kill_buffer = line[self.col:end]
        self.lines[self.row] = line[:self.col] + line[end:]

    def kill_to_end(self) -> None:
        """Delete from the caret to the end of the line, or join the next one."""
        line = self.lines[self.row]
        if self.col < len(line):
            self.kill_buffer = line[self.col:]
            self.lines[self.row] = line[:self.col]
        elif self.row < len(self.lines) - 1:
            self.kill_buffer = "\n"
            following = self.lines.pop(self.row + 1)
            self.lines[self.row] = line + following

    def kill_to_start(self) -> None:
        """Delete from the start of the line to the caret."""
        line = self.lines[self.row]
        self.kill_buffer = line[:self.col]
        self.lines[self.row] = line[self.col:]
        self.col = 0

    def delete_line(self) -> None:
        """Delete the whole line the caret is on, keeping the message."""
        self.kill_buffer = self.lines[self.row]
        if len(self.lines) == 1:
            self.lines[0] = ""
            self.col = 0
            return
        self.lines.pop(self.row)
        if self.row >= len(self.lines):
            self.row = len(self.lines) - 1
        self.col = min(self.col, len(self.lines[self.row]))

    def yank(self) -> None:
        """Insert the text the last editing operation removed."""
        self.insert(self.kill_buffer)

    # -- history --------------------------------------------------------

    def remember(self, text: str) -> None:
        """Keep a submitted message so it can be recalled and edited again."""
        if not text:
            return
        if not self.history or self.history[-1] != text:
            self.history.append(text)

    def history_previous(self) -> bool:
        if not self.history:
            return False
        if self.history_index is None:
            self.draft = self.text()
            index = len(self.history) - 1
        elif self.history_index > 0:
            index = self.history_index - 1
        else:
            return True
        self.history_index = index
        self.replace(self.history[index])
        return True

    def history_next(self) -> bool:
        if self.history_index is None:
            return False
        if self.history_index < len(self.history) - 1:
            self.history_index += 1
            self.replace(self.history[self.history_index])
        else:
            self.history_index = None
            self.replace(self.draft)
        return True

    # -- keys -----------------------------------------------------------

    def handle(self, key: Key) -> Optional[str]:
        """Apply one key; ``submit`` and ``leave`` are the session's to act on.

        A plain Up or Down moves the caret over the rows the message is drawn
        in and recalls a submitted message while the message is drawn as a
        single row, so the history is reachable without a separate key.
        """
        name = key.name
        if name == "char":
            self.insert(key.text)
        elif name == "paste":
            self.insert(key.text)
        elif name == "newline":
            self.newline()
        elif name == "enter":
            return "submit"
        elif name == "backspace":
            self.backspace()
        elif name == "delete":
            self.delete()
        elif name == "left":
            self.left()
        elif name == "right":
            self.right()
        elif name == "word-left":
            self.word_left()
        elif name == "word-right":
            self.word_right()
        elif name == "up":
            if not self.up() and self.history:
                self.history_previous()
        elif name == "down":
            if not self.down() and self.history:
                self.history_next()
        elif name == "history-previous":
            self.history_previous()
        elif name == "history-next":
            self.history_next()
        elif name == "home":
            self.home()
        elif name == "end":
            self.end()
        elif name == "kill-word-left":
            self.kill_word_left()
        elif name == "kill-word-right":
            self.kill_word_right()
        elif name == "kill-to-end":
            self.kill_to_end()
        elif name == "kill-to-start":
            self.kill_to_start()
        elif name == "delete-line":
            self.delete_line()
        elif name == "yank":
            self.yank()
        elif name == "eof":
            if self.empty():
                return "leave"
            self.delete()
        return None
