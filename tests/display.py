"""A terminal display, so a test reads what an owner would see.

The client draws on the terminal incrementally: it writes the journal once and
draws the live region at the bottom again in place. The bytes alone do not say
what the screen holds after that, because a written line is erased or moved
over. This display keeps the rows a terminal would show, in the order it would
show them, and the rows that scrolled off the top stay as history.
"""

from __future__ import annotations

import re
import unicodedata

# The control sequences the client writes, and its styling.
CONTROL = re.compile(r"\x1b\[([0-9;?]*)[ -/]*([@-~])")


def _width(character: str) -> int:
    """The cells one character takes: two for a wide one, one otherwise."""
    return 2 if unicodedata.east_asian_width(character) in ("W", "F") else 1


class Display:
    """What a terminal of a given size shows, and the rows it scrolled away."""

    def __init__(self, columns: int = 80, lines: int = 24) -> None:
        self.columns = columns
        self.lines = lines
        self.rows = [[" "] * columns for _ in range(lines)]
        self.row = 0
        self.column = 0
        # After a character lands in the last column the terminal stays there
        # and wraps on the next one, so an erase from the cursor reaches that
        # last cell just as it does on the terminal itself.
        self.wrap = False
        self.history: list = []
        # What arrived of a control sequence the stream has not finished. A
        # terminal waits for the rest of it instead of showing its bytes, so
        # where a read ends never changes what the screen holds.
        self.pending = ""

    # -- writing --------------------------------------------------------

    def write(self, text: str) -> None:
        """Apply what the client wrote, as the terminal would."""
        if self.pending:
            text = self.pending + text
            self.pending = ""
        index = 0
        while index < len(text):
            character = text[index]
            if character == "\x1b":
                found = CONTROL.match(text, index)
                if found is None:
                    rest = text[index:]
                    if rest == "\x1b" or rest.startswith("\x1b["):
                        self.pending = rest
                        return
                    index += 1
                    continue
                self._control(found.group(1), found.group(2))
                index = found.end()
                continue
            if character == "\r":
                self.column = 0
                self.wrap = False
            elif character == "\n":
                self.wrap = False
                self._new_line()
            elif character == "\b":
                self.wrap = False
                self.column = max(0, self.column - 1)
            elif character == "\t":
                self.wrap = False
                self.column = min(
                    self.columns - 1, (self.column // 8 + 1) * 8
                )
            else:
                self._put(character)
            index += 1

    def _put(self, character: str) -> None:
        width = _width(character)
        if self.wrap:
            self.wrap = False
            self.column = 0
            self._new_line()
        if self.column + width > self.columns:
            self.column = 0
            self._new_line()
        self.rows[self.row][self.column] = character
        if width == 2:
            self.rows[self.row][self.column + 1] = ""
        if self.column + width >= self.columns:
            self.column = max(0, self.columns - width)
            self.wrap = True
        else:
            self.column += width

    def _new_line(self) -> None:
        self.row += 1
        if self.row >= self.lines:
            self.history.append("".join(self.rows[0]).rstrip())
            self.rows.pop(0)
            self.rows.append([" "] * self.columns)
            self.row = self.lines - 1

    def _control(self, parameters: str, final: str) -> None:
        numbers = [int(part) for part in parameters.split(";") if part.isdigit()]
        first = numbers[0] if numbers else 0
        safe = lambda value, low, high: max(low, min(high, value))
        if final == "A":
            self.wrap = False
            self.row = safe(self.row - (first or 1), 0, self.lines - 1)
        elif final == "B":
            self.wrap = False
            self.row = safe(self.row + (first or 1), 0, self.lines - 1)
        elif final == "C":
            self.wrap = False
            self.column = safe(self.column + (first or 1), 0, self.columns - 1)
        elif final == "D":
            self.wrap = False
            self.column = safe(self.column - (first or 1), 0, self.columns - 1)
        elif final in ("H", "f"):
            row = numbers[0] - 1 if len(numbers) > 0 else 0
            column = numbers[1] - 1 if len(numbers) > 1 else 0
            self.wrap = False
            self.row = safe(row, 0, self.lines - 1)
            self.column = safe(column, 0, self.columns - 1)
        elif final == "J":
            self.wrap = False
            if first == 2:
                self.rows = [[" "] * self.columns for _ in range(self.lines)]
                self.row = 0
                self.column = 0
            else:
                for column in range(self.column, self.columns):
                    self.rows[self.row][column] = " "
                for row in range(self.row + 1, self.lines):
                    self.rows[row] = [" "] * self.columns
        elif final == "K":
            self.wrap = False
            for column in range(self.column, self.columns):
                self.rows[self.row][column] = " "
        elif final == "L":
            count = first or 1
            self.wrap = False
            for _ in range(count):
                self.rows.insert(self.row, [" "] * self.columns)
                self.rows.pop()
            self.column = 0
        elif final == "M":
            count = first or 1
            self.wrap = False
            for _ in range(count):
                self.rows.pop(self.row)
                self.rows.append([" "] * self.columns)
            self.column = 0
        # Styling, cursor visibility and the screen switch change nothing a
        # reader of the text would see.

    # -- reading --------------------------------------------------------

    def text(self) -> str:
        """Everything the terminal shows, the rows that scrolled off first."""
        shown = self.history + ["".join(row) for row in self.rows]
        while shown and not shown[-1].strip():
            shown.pop()
        return "\n".join(shown)
