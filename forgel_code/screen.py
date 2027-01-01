"""The composed screen of the session and the model behind it.

The model holds the content of the session: the dialog history, the current
answer and the work state, and the line the owner is writing. A terminal is
drawn as a journal with the input line below it: what the session has to say is
written once, in the order it happened, so the terminal's own scrollback keeps
it, its own pointer selects it and its own clipboard copies it. The input line
the owner is composing is the only part drawn again in place, and only when
what it holds changed. An agent's answer is drawn from the text it was written
as, so the same answer reads the same way while it arrives, in scrollback and
after the conversation is restored.
"""

from __future__ import annotations

import re
import threading
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import markup

# The kinds of content the session shows.
TEXT = "text"
NOTICE = "notice"
ACTION = "action"
ACTIVITY = "activity"
PROPOSAL = "proposal"
DETAIL = "detail"

# How the regions are laid out at most.
MAX_INPUT_ROWS = 6
MAX_STATE_ROWS = 8
# The working-state section says what it says in at most two rows.
MAX_SECTION_ROWS = 2
# The block below the input window always takes exactly this many rows: one for
# the current release and one for the current task.
BLOCK_ROWS = 2
# Rows the opening screen keeps free under the recent history so the state
# the session reads as it opens — its release row, the rows the work state
# and its section take and what the work reports just after — lands without
# pushing the identity off the screen.
STARTUP_SPARE_ROWS = MAX_SECTION_ROWS + 8
# Rows the state the session reads as it opens takes beside the live region:
# its title, the project and release rows and the statement of the work, with
# the rows the working-state section takes when it appears.
OPENING_STATE_ROWS = MAX_SECTION_ROWS + 4

# The regions the interactive screen is drawn in. Each carries a colour of its
# own, so the owner tells at a glance where a part of the screen belongs: the
# current project, the task list, the current work, the input window and the
# block under it. A surface that shows no colour keeps them apart by their
# labels, separators and the frame around the input window.
PROJECT_REGION = "project"
TASKS_REGION = "tasks"
WORK_REGION = "work"
INPUT_REGION = "input"
BLOCK_REGION = "block"

REGION_CODES = {
    PROJECT_REGION: "36",
    TASKS_REGION: "32",
    WORK_REGION: "35",
    INPUT_REGION: "33",
    BLOCK_REGION: "34",
}

# The frame the input window is drawn in. It encloses the editable area on
# every side, so the owner always knows where typing lands, and it is a border
# a surface without colour keeps as well.
INPUT_TOP_LEFT = "┌"
INPUT_TOP_RIGHT = "┐"
INPUT_BOTTOM_LEFT = "└"
INPUT_BOTTOM_RIGHT = "┘"
INPUT_RULE = "─"
INPUT_SIDE = "│"
# The cells a framed input row spends on its border and its padding.
INPUT_MARGIN = 4
# The fewest rows the input window takes: the border above, one row of text and
# the border below.
INPUT_MIN_ROWS = 3

# The state of one answer.
LIVE = "live"
DONE = "done"
INTERRUPTED = "interrupted"
FAILED = "failed"

# The state of one action the agent performed.
ACTION_STARTED = "started"
ACTION_DONE = "done"
ACTION_FAILED = "failed"
ACTION_NOT_COMPLETED = "not_completed"

# What an action entry starts with, so it reads as its own kind of content.
ACTION_MARKER = "•"

# What a reported status or stage transition starts with, so it stays apart
# from the ordinary dialog text and from an action entry.
ACTIVITY_MARKER = "▸"

# What the in-flight indicator opens with, so it reads apart from the
# working-state section and from a reported activity entry.
INDICATOR_MARKER = "…"

# The rows the live area keeps for actions still running while a request is
# under way, so a running entry changing or settling never moves the input
# window the owner is typing in. The rows are held for the whole request once
# an action was reported and released when it ends.
RUNNING_AREA_ROWS = 6

# What a message that carries the project it belongs to is written with: the
# name of that project before the message, so a session showing the messages of
# every project states which project reported each of them.
PROJECT_MARK = "[%s] "

# The markers a line of a change carries, so what it adds, what it removes and
# what it keeps as context stay distinguishable in a terminal that shows no
# colour at all.
DIFF_ADDED = markup.ADDED
DIFF_REMOVED = markup.REMOVED
DIFF_CONTEXT = markup.CONTEXT
DIFF_FILE = "▸ "

# The rows the live part keeps for itself — the working state, the
# working-state section, the in-flight indicator, the framed input window and
# the block under it — so a diff never takes more than one visible page of the
# main area above the input window.
MAIN_AREA_CHROME_ROWS = (
    MAX_STATE_ROWS + MAX_SECTION_ROWS + 1 + INPUT_MIN_ROWS + BLOCK_ROWS
)
# The window height a surface that states no height of its own is laid out for.
DEFAULT_WINDOW_ROWS = 24


def diff_page_rows(height: Optional[int] = None) -> int:
    """The rows one visible page of the main area gives a diff at ``height``."""
    rows = DEFAULT_WINDOW_ROWS if height is None else max(1, int(height))
    return max(1, rows - MAIN_AREA_CHROME_ROWS)

# What an agent's question is drawn with: the line that opens it, the mark of
# the question the owner is answering, the mark of one still waiting, and the
# checkbox controls of a question that accepts several answers. A question is
# told apart from a single-answer one by those checkboxes, so a surface without
# colour shows the difference as well.
QUESTION_LINE = "? "
QUESTION_PICK = "❯ "
QUESTION_WAIT = "  "
QUESTION_CHECKED = "[x] "
QUESTION_UNCHECKED = "[ ] "
QUESTION_HINT = "  "
# What separates an option's label from its short description.
QUESTION_DETAIL = " — "

# The list of the engine's commands offered after a slash is drawn beside the
# input window: the entry the owner would run is marked, the others wait. The
# marks carry the difference in a surface that shows no colour as well.
SUGGEST_PICK = "❯ "
SUGGEST_WAIT = "  "
# How many entries of the list are drawn at once, so it never grows past the
# room the input area gives it.
MAX_SUGGESTION_ROWS = 8

# What the structured task list and the detail of one task are drawn with: the
# entry the owner would select, and the marker that names the task currently
# being worked on beside its status wording, so neither depends on colour alone.
TASK_PICK = "❯ "
TASK_WAIT = "  "
TASK_ACTIVE_MARK = "●"
CONFIG_PICK = "❯ "
CONFIG_WAIT = "  "

# The colour each task status is drawn in. Every distinct status keeps one
# colour wherever it is shown, and the colours of different statuses stay
# distinguishable. A status the table does not name gets one of the remaining
# colours by a stable rule, so it keeps that colour as well.
STATUS_COLOURS = {
    "active": "33",
    "executing": "33",
    "in_progress": "33",
    "processing": "33",
    "running": "33",
    "start": "33",
    "started": "33",
    "working": "33",
    "accepted": "92",
    "complete": "32",
    "completed": "32",
    "done": "32",
    "finished": "32",
    "succeeded": "32",
    "success": "32",
    "failed": "31",
    "failure": "31",
    "error": "31",
    "errored": "31",
    "blocked": "91",
    "cancelled": "90",
    "canceled": "90",
    "rejected": "90",
    "stopped": "90",
    "paused": "35",
    "pause": "35",
    "on_hold": "35",
    "held": "35",
    "ready": "36",
    "queued": "93",
    "queue": "93",
    "scheduled": "93",
    "waiting": "93",
    "pending": "96",
    "new": "96",
    "todo": "96",
    "planned": "94",
    "planning": "94",
    "review": "95",
    "reviewing": "95",
    "in_review": "95",
    "retry": "97",
    "retrying": "97",
    "rework": "97",
}
STATUS_COLOUR_PALETTE = ("34", "91", "92", "93", "94", "95", "96", "97")


def status_key(state: str) -> str:
    """One spelling of a task state for its colour and its comparisons."""
    return str(state or "").strip().lower().replace("-", "_").replace(" ", "_")


def status_colour(state: str) -> str:
    """The colour code that consistently identifies one task status."""
    key = status_key(state)
    if key in STATUS_COLOURS:
        return STATUS_COLOURS[key]
    if not key:
        return "37"
    total = sum((position + 1) * ord(character) for position, character in enumerate(key))
    return STATUS_COLOUR_PALETTE[total % len(STATUS_COLOUR_PALETTE)]


def cell_width(text: str) -> int:
    """The width ``text`` takes on the terminal, in character cells.

    A wide East Asian character takes two cells and a combining mark takes
    none, so the caret and the wrapped rows stay aligned with what is visible
    instead of counting code points.
    """
    total = 0
    for character in text:
        if unicodedata.combining(character):
            continue
        total += 2 if unicodedata.east_asian_width(character) in ("W", "F") else 1
    return total


# Control characters a drawn row never carries: a row is one line of the
# screen, so a line break or an escape inside text shown on one row reads as a
# space instead of moving the cursor or changing the screen.
ROW_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def row_clean(text: Any) -> str:
    """Text with every control character replaced by a space."""
    return ROW_CONTROL.sub(" ", str(text or ""))


def row_text(text: Any) -> str:
    """One field of a row: one line, no control character, single spacing."""
    return " ".join(ROW_CONTROL.sub(" ", str(text or "")).split())


def cell_rows(line: str, width: int) -> List[Tuple[int, str]]:
    """Split one line into its rows, each with where it starts.

    A row holds at most ``width`` cells and a character is never split, so a
    wide character that does not fit starts the next row.
    """
    room = max(1, width)
    pieces: List[Tuple[int, str]] = []
    start = 0
    used = 0
    for index, character in enumerate(line):
        size = cell_width(character)
        if used and used + size > room:
            pieces.append((start, line[start:index]))
            start = index
            used = 0
        used += size
    pieces.append((start, line[start:]))
    return pieces


def wrap_line(line: str, width: int) -> List[str]:
    """One line of text as the rows it takes on a display ``width`` cells wide."""
    return [piece for _start, piece in cell_rows(line, width)]


def plain_lines(text: str, width: int) -> List[str]:
    """Text as display rows: its own line breaks kept, each line wrapped."""
    out: List[str] = []
    for line in text.split("\n"):
        out.extend(wrap_line(line, width))
    return out


def word_rows(line: str, width: int) -> List[str]:
    """One line as display rows, breaking at a space where a row would end.

    A word that does not fit moves whole to the next row, so a word a reader
    recognises is never split across two rows; only a word longer than a whole
    row is cut at the row's width. Every row stays within ``width`` cells.
    """
    line = row_clean(line)
    room = max(1, width)
    if cell_width(line) <= room:
        return [line]
    rows: List[str] = []
    rest = line
    while cell_width(rest) > room:
        used = 0
        cut = 0
        last_space = -1
        for index, character in enumerate(rest):
            size = cell_width(character)
            if used + size > room:
                break
            used += size
            cut = index + 1
            if character == " ":
                last_space = index
        if cut <= 0:
            cut = 1
        if last_space > 0:
            rows.append(rest[:last_space].rstrip())
            rest = rest[last_space + 1 :].lstrip()
        else:
            rows.append(rest[:cut])
            rest = rest[cut:]
        if not rest:
            break
    if rest or not rows:
        rows.append(rest)
    return rows


def entry_lines(text: str, width: int) -> List[str]:
    """Text as display rows of a work entry, wrapped at word boundaries."""
    out: List[str] = []
    for line in text.split("\n"):
        out.extend(word_rows(line, width))
    return out


def _input_head(width: int, prompt: str) -> int:
    """The cells the prompt heads the first row of the input window with, or none.

    A window too narrow for the prompt and at least one cell of the message
    gives the whole of its inside to the message, so the frame and the text
    stay inside the screen instead of running past its edge.
    """
    inner = max(0, width - INPUT_MARGIN)
    return cell_width(prompt) if inner - cell_width(prompt) >= 1 else 0


def input_room(width: int, prompt: str) -> int:
    """The cells one drawn row of the input window gives the message it shows.

    A window too narrow for the prompt and a cell of the message gives the
    whole of its inside to the message.
    """
    inner = max(0, width - INPUT_MARGIN)
    return max(0, inner - _input_head(width, prompt))


def input_border(left: str, right: str, width: int) -> str:
    """A border of the input window that is exactly ``width`` cells wide."""
    if width <= 0:
        return ""
    if width == 1:
        return left
    return left + INPUT_RULE * (width - 2) + right


def input_row(filled: str, width: int) -> str:
    """A row of the input window that is exactly ``width`` cells wide."""
    if width <= 0:
        return ""
    if width == 1:
        return INPUT_SIDE
    inner = width - INPUT_MARGIN
    if inner < 1:
        return INPUT_SIDE + " " * (width - 2) + INPUT_SIDE
    padding = " " * max(0, inner - cell_width(filled))
    return INPUT_SIDE + " " + filled + padding + " " + INPUT_SIDE


def shorten(text: str, room: int) -> str:
    """Text cut to ``room`` cells, marked with an ellipsis when it was cut.

    A compact entry keeps what it shows inside its own line; the text it did
    not show is kept whole in the entry, so shortening loses nothing.
    """
    text = row_clean(text)
    if room <= 0:
        return ""
    if cell_width(text) <= room:
        return text
    if room == 1:
        return "…"
    kept: List[str] = []
    used = 0
    for character in text:
        size = cell_width(character)
        if used + size > room - 1:
            break
        kept.append(character)
        used += size
    return "".join(kept) + "…"


# -- presentation of a reply --------------------------------------------

# The styling that carries each kind of content where the terminal shows it.
SPAN_CODES = {
    markup.STRONG: "1",
    markup.EM: "3",
    markup.CODE: "36",
    markup.LINK: "4",
    markup.KEYWORD: "1;35",
    markup.STRING: "32",
    markup.COMMENT: "2;37",
    markup.NUMBER: "36",
}

# The styling that carries a line of a change where the terminal shows it; the
# markers carry the same distinction where it does not.
DIFF_CODES = {
    markup.ADDED: "32",
    markup.REMOVED: "31",
    markup.CONTEXT: "",
}

# What carries a construct where no styling is available: the structure of a
# formatted reply stays readable from characters alone.
BULLET = "• "
HEADING_MARK = "▌ "
QUOTE_MARK = "│"
RULE = "─"
FENCE_OPEN = "┌"
FENCE_CLOSE = "└"
TABLE_BAR = "│"
TABLE_CROSS = "┼"
TABLE_JOIN = " " + TABLE_BAR + " "
TABLE_SEPARATOR = RULE + TABLE_CROSS + RULE

# The narrowest a reply is drawn in, so a narrow window still reads as structure.
MIN_ROOM = 8

# The indent a code line of a fenced block is drawn under.
CODE_INDENT = "  "


def styled(text: str, code: str, style: str) -> str:
    """``text`` carried by the styling of ``code``, where styling is available."""
    if style != markup.COLOUR or not text or not code:
        return text
    return "\x1b[%sm%s\x1b[0m" % (code, text)


def region_styled(text: str, region: str, colour: bool) -> str:
    """``text`` carried by the colour of its region, where the surface shows colour.

    The colour takes no cells of its own, so a region is coloured without a
    character of what it says moving or being lost.
    """
    code = REGION_CODES.get(region, "")
    if not colour or not code or not text:
        return text
    return "\x1b[%sm%s\x1b[0m" % (code, text)


def reply_lines(text: str, width: int, style: str = markup.RAW) -> List[str]:
    """An agent's reply as the rows the owner reads it in.

    ``markup.RAW`` keeps the reply as it was written, which is what output that
    is not a terminal shows. Otherwise the reply is read as its constructs: a
    heading, a list, emphasis, inline code, a quote, a rule, a table and fenced
    code are drawn as structure, and the markup that marked them is not shown.
    """
    if style == markup.RAW:
        return plain_lines(text, width)
    width = max(MIN_ROOM, width)
    out: List[str] = []
    for block in markup.parse(text):
        lines = block_lines(block, width, style)
        if not lines:
            continue
        # Two constructs are kept apart, so a table or a code block never
        # merges into the prose around it.
        if out and out[-1]:
            out.append("")
        out.extend(lines)
    return out


def arriving_lines(text: str, width: int, style: str = markup.RAW) -> List[str]:
    """A reply still being written as the rows that have settled so far.

    Rows the arriving text can still change are held back until they settle
    or the turn ends: the closing border of a block whose fence has not
    arrived yet, the rows of a table whose column widths the next row can
    still change, and the last line of a paragraph that the next line can
    turn into a table or a change. The rows already written keep their place
    and no row is written twice.
    """
    rows = reply_lines(text, width, style)
    if not rows or style == markup.RAW:
        return rows
    blocks = markup.parse(text)
    if not blocks:
        return rows
    drop = _unstable_rows(blocks[-1], max(MIN_ROOM, width), style)
    if drop:
        return rows[: max(0, len(rows) - drop)]
    return rows


class _Arriving:
    """The rows of a reply that is still arriving, rendered only where it grew.

    A live answer grows at its end: the blocks already written keep the rows
    they have once a blank line closes them, and a line of the text that
    arrived since the last drawing is the only one read, styled and wrapped
    again. The rows are the rows ``arriving_lines`` gives for the same text at
    the same width and style.
    """

    def __init__(self) -> None:
        self.width: Optional[int] = None
        self.style: str = ""
        self.text: str = ""
        self.lines: List[str] = []
        self.rows: List[str] = []
        self.raw: Optional[List[List[str]]] = None
        self.done: List[str] = []
        self.group: List[str] = []
        self.block: Optional["markup.Block"] = None
        self.block_start = 0
        self.block_end = 0
        self.block_line_rows: List[List[str]] = []
        self.tail_start = 0
        self.prev_sealed = True
        self.group_blocks: List[
            Tuple[Tuple[int, int, str, bool], List[str]]
        ] = []

    def rows_for(self, text: str, width: int, style: str) -> List[str]:
        """The rows of ``text`` as it stands, growing the last render."""
        if (
            self.width != width
            or self.style != style
            or not text.startswith(self.text)
        ):
            self._start(text, width, style)
            return self.rows
        if text == self.text:
            return self.rows
        suffix = text[len(self.text):]
        old_len = len(self.lines)
        parts = suffix.split("\n")
        self.lines[-1] += parts[0]
        if len(parts) > 1:
            self.lines.extend(parts[1:])
        self.text = text
        if style == markup.RAW:
            self._grow_raw(old_len, width)
        else:
            self._grow_styled(old_len, width, style)
        return self.rows

    def _start(self, text: str, width: int, style: str) -> None:
        self.width = width
        self.style = style
        self.text = text
        self.lines = text.split("\n")
        self.done = []
        self.group = []
        self.block = None
        self.block_start = 0
        self.block_end = 0
        self.block_line_rows = []
        self.tail_start = 0
        self.prev_sealed = True
        self.group_blocks = []
        # The first drawing is the whole text as the full renderer draws it;
        # every piece that joins it afterwards grows these rows.
        if style == markup.RAW:
            self.raw = [wrap_line(line, width) for line in self.lines]
            self.rows = arriving_lines(text, width, style)
            return
        self.raw = None
        self._parse_tail(0, width, style)
        self.rows = arriving_lines(text, width, style)

    def _grow_raw(self, old_len: int, width: int) -> None:
        assert self.raw is not None
        self.raw[old_len - 1] = wrap_line(self.lines[old_len - 1], width)
        for index in range(old_len, len(self.lines)):
            self.raw.append(wrap_line(self.lines[index], width))
        self.rows = [row for group in self.raw for row in group]

    def _grow_styled(self, old_len: int, width: int, style: str) -> None:
        if self.block is None:
            self._parse_tail(self.tail_start, width, style)
            return
        block = self.block
        if block.kind != markup.PARAGRAPH or not self.prev_sealed:
            # Other constructs are drawn as a whole, and a block that can
            # still join an earlier one is read with the blocks it follows
            # that no blank line closed.
            self._parse_tail(self.tail_start, width, style)
            return
        changed = old_len - 1
        if changed < self.block_end:
            # The paragraph's last line grew; the lines already settled keep
            # their rows. A line that turned into a construct of its own is
            # read again with the block it opened or ended.
            block.lines[-1] = markup.inline(self.lines[changed])
            self.block_line_rows[-1] = span_lines(
                block.lines[-1], width, style
            )
            if (
                markup.paragraph_break(
                    self.lines, self.block_start, changed
                )
                is not None
            ):
                self._parse_tail(self.tail_start, width, style)
                return
        self._extend_paragraph(width, style)

    def _extend_paragraph(self, width: int, style: str) -> None:
        while self.block_end < len(self.lines):
            index = self.block_end
            if not self.lines[index].strip():
                if (
                    index == len(self.lines) - 1
                    and self.text.endswith("\n")
                ):
                    # The line the text ends on has not been written yet:
                    # what joins it cannot be told before it arrives.
                    break
                following = any(
                    line.strip() for line in self.lines[index + 1:]
                )
                if following:
                    # A blank line closes the paragraph, and what follows it
                    # is read on its own.
                    self._settle_paragraph()
                    self._parse_tail(index, width, style)
                    return
                break
            assert self.block is not None
            stop = markup.paragraph_break(
                self.lines, self.block_start, index
            )
            if stop is not None:
                self._parse_tail(self.tail_start, width, style)
                return
            self.block.lines.append(markup.inline(self.lines[index]))
            self.block_line_rows.append(
                span_lines(self.block.lines[-1], width, style)
            )
            self.block_end = index + 1
        self._compose(width, style)

    def _settle_paragraph(self) -> None:
        """Settle a paragraph the blank line after it has closed."""
        rows = [row for group in self.block_line_rows for row in group]
        settled = list(self.done)
        settled.extend(self.group)
        if rows:
            if settled and settled[-1]:
                settled.append("")
            settled.extend(rows)
        self.done = settled
        self.group = []
        self.group_blocks = []
        self.prev_sealed = True
        self.block = None
        self.block_line_rows = []

    def _parse_tail(self, start: int, width: int, style: str) -> None:
        self.block = None
        self.group = []
        self.block_line_rows = []
        if start >= len(self.lines):
            self.prev_sealed = True
            self.group_blocks = []
            self.rows = list(self.done)
            return
        tail = "\n".join(self.lines[start:])
        blocks = markup.parse(tail)
        if not blocks:
            self.tail_start = start
            self.prev_sealed = True
            self.group_blocks = []
            self.rows = list(self.done)
            return
        first = len(blocks) - 1
        while first > 0 and blocks[first].start == blocks[first - 1].end:
            first -= 1
        for block in blocks[:first]:
            lines = block_lines(block, width, style)
            if not lines:
                continue
            if self.done and self.done[-1]:
                self.done.append("")
            self.done.extend(lines)
        self.tail_start = start + blocks[first].start
        rows = list(self.done)
        cached = {key: lines for key, lines in self.group_blocks}
        group_blocks: List[
            Tuple[Tuple[int, int, str, bool], List[str]]
        ] = []
        for block in blocks[first:-1]:
            key = (
                start + block.start,
                start + block.end,
                block.kind,
                block.closed,
            )
            lines = cached.get(key)
            if lines is None:
                lines = block_lines(block, width, style)
            group_blocks.append((key, lines))
            if not lines:
                continue
            if rows and rows[-1]:
                rows.append("")
            rows.extend(lines)
        self.group = rows[len(self.done):]
        self.group_blocks = group_blocks
        before = blocks[first:-1]
        self.prev_sealed = (
            not before
            or before[-1].kind in (markup.HEADING, markup.RULE)
            or (
                before[-1].kind in (markup.FENCE, markup.DIFF)
                and before[-1].closed
            )
        )
        last = blocks[-1]
        self.block = last
        self.block_start = start + last.start
        self.block_end = start + last.end
        if last.kind == markup.PARAGRAPH:
            self.block_line_rows = [
                span_lines(spans, width, style) for spans in last.lines
            ]
        self._compose(width, style)

    def _compose(self, width: int, style: str) -> None:
        rows = list(self.done)
        rows.extend(self.group)
        block = self.block
        if block is not None:
            if block.kind == markup.PARAGRAPH:
                block_rows = [
                    row for group in self.block_line_rows for row in group
                ]
            else:
                block_rows = block_lines(block, width, style)
            if block_rows:
                if rows and rows[-1]:
                    rows.append("")
                rows.extend(block_rows)
            drop = _unstable_rows(block, max(MIN_ROOM, width), style)
            if drop:
                rows = rows[: max(0, len(rows) - drop)]
        self.rows = rows


def _unstable_rows(
    block: "markup.Block", width: int, style: str
) -> int:
    """How many trailing rows of ``block`` the arriving text can still change."""
    if block.kind == markup.TABLE:
        return len(block_lines(block, width, style))
    if block.kind in (markup.FENCE, markup.DIFF):
        return 0 if block.closed else 1
    if block.kind == markup.PARAGRAPH and block.lines:
        last = plain_spans(block.lines[-1])
        if "|" in last or last.startswith("--- "):
            return len(span_lines(block.lines[-1], width, style))
        return 0
    if block.kind == markup.QUOTE and block.blocks:
        inner = max(1, width - cell_width(QUOTE_MARK) - 1)
        return _unstable_rows(block.blocks[-1], inner, style)
    return 0


def block_lines(block: "markup.Block", width: int, style: str) -> List[str]:
    """One construct of a reply as the rows it takes."""
    if block.kind == markup.HEADING:
        return heading_lines(block, width, style)
    if block.kind == markup.PARAGRAPH:
        lines: List[str] = []
        for line in block.lines:
            lines.extend(span_lines(line, width, style))
        return lines
    if block.kind == markup.LIST:
        return list_lines(block, width, style)
    if block.kind == markup.QUOTE:
        return quote_lines(block, width, style)
    if block.kind == markup.RULE:
        return [styled(RULE * width, "2", style)]
    if block.kind == markup.TABLE:
        return table_lines(block, width, style)
    if block.kind == markup.FENCE:
        return fence_lines(block, width, style)
    if block.kind == markup.DIFF:
        return diff_lines(block, width, style)
    return []


def heading_lines(block: "markup.Block", width: int, style: str) -> List[str]:
    """A heading as its own line, marked as a heading and never as markup."""
    mark = "  " * max(0, block.level - 1) + HEADING_MARK
    room = max(1, width - cell_width(mark))
    rows = [
        _render(row, style) for row in _rows_of(_characters(block.spans, "1"), room)
    ]
    if not rows:
        return [mark]
    lines = [mark + rows[0]]
    for row in rows[1:]:
        lines.append(" " * cell_width(mark) + row)
    return lines


def list_lines(block: "markup.Block", width: int, style: str) -> List[str]:
    """A list as bullets and numbers, a nested entry indented under its parent."""
    lines: List[str] = []
    for item in block.items:
        head = "  " * min(item.depth, markup.MAX_DEPTH)
        head += "%d. " % item.number if item.ordered else BULLET
        for spans in item.lines:
            lines.extend(span_lines(spans, width, style, head))
            head = " " * cell_width(head)
    return lines


def quote_lines(block: "markup.Block", width: int, style: str) -> List[str]:
    """A quoted region, its content read as the blocks it quotes."""
    mark = styled(QUOTE_MARK, "2", style)
    room = max(1, width - cell_width(QUOTE_MARK) - 1)
    drawn: List[str] = []
    for inner in block.blocks:
        lines = block_lines(inner, room, style)
        if not lines:
            continue
        if drawn:
            drawn.append("")
        drawn.extend(lines)
    return [mark + " " + line if line else mark for line in drawn]


def table_lines(block: "markup.Block", width: int, style: str) -> List[str]:
    """A table as rows of cells under their columns, or as labelled cells.

    A table that fits the window is drawn as a grid with its header row marked
    apart from its body. A table wider than the window is drawn one source row
    at a time, every cell under the name of its column, so a cell is still
    identifiable against the column it belongs to.
    """
    header = [plain_spans(cell) for cell in block.header]
    rows = [[plain_spans(cell) for cell in row] for row in block.rows]
    columns = max([len(header)] + [len(row) for row in rows])
    header += [""] * (columns - len(header))
    for row in rows:
        row += [""] * (columns - len(row))
    if not columns:
        return []
    widths = [
        max(cell_width(row[index]) for row in [header] + rows)
        for index in range(columns)
    ]
    grid = sum(widths) + len(TABLE_JOIN) * max(0, columns - 1)
    if grid <= width:
        lines = [styled(_row_text(header, widths, block.align), "1", style)]
        lines.append(TABLE_SEPARATOR.join(RULE * size for size in widths))
        for row in rows:
            lines.append(_row_text(row, widths, block.align))
        return lines
    return _labelled_rows(header, rows, max(MIN_ROOM, width), style)


def _row_text(cells: Sequence[str], widths: Sequence[int], align: Sequence[str]) -> str:
    """One row of a table, each cell placed in its column."""
    out: List[str] = []
    for index, cell in enumerate(cells):
        room = max(0, widths[index] - cell_width(cell))
        how = align[index] if index < len(align) else "left"
        if how == "right":
            out.append(" " * room + cell)
        elif how == "center":
            left = room // 2
            out.append(" " * left + cell + " " * (room - left))
        else:
            out.append(cell + " " * room)
    return TABLE_JOIN.join(out)


def _labelled_rows(
    header: Sequence[str], rows: Sequence[Sequence[str]], width: int, style: str
) -> List[str]:
    """The rows of a table too wide for the window, every cell labelled."""
    label_width = max((cell_width(label) for label in header), default=0)
    lines: List[str] = []
    for position, row in enumerate(rows):
        if position:
            lines.append(RULE * width)
        for index, cell in enumerate(row):
            label = header[index] if index < len(header) else ""
            if label:
                pad = max(1, label_width + 1 - cell_width(label))
                prefix = styled(label + ":", "1", style) + " " * pad
                used = cell_width(label) + 1 + pad
            else:
                prefix, used = "", 0
            wrapped = plain_lines(cell, max(1, width - used))
            lines.append((prefix + wrapped[0]).rstrip())
            for extra in wrapped[1:]:
                lines.append(" " * used + extra)
    return lines


def fence_lines(block: "markup.Block", width: int, style: str) -> List[str]:
    """A fenced block, delimited from the prose and read as its language's code.

    The block is its own region: a border above and below, the declared
    language named in it, and its code lines wrapped so no character of a line
    wider than the window is lost.
    """
    head = FENCE_OPEN
    if block.language:
        head += " " + block.language + " "
    head += RULE * max(0, width - cell_width(head))
    bottom = FENCE_CLOSE + RULE * max(0, width - 1)
    room = max(1, width - cell_width(CODE_INDENT))
    lines = [styled(head, "2", style)]
    for tokens in markup.highlight(block.code, block.language):
        characters = [
            (character, SPAN_CODES.get(token.kind, ""))
            for token in tokens
            for character in token.text
        ]
        rows = _rows_of(characters, room, words=False)
        # A blank line of the code keeps its place instead of disappearing.
        for row in rows or [[]]:
            lines.append(CODE_INDENT + _render(row, style))
    lines.append(styled(bottom, "2", style))
    return lines


def diff_lines(block: "markup.Block", width: int, style: str) -> List[str]:
    """A file change as a delimited diff of its files and its own lines.

    Each file the change touches is named above its lines, and every line is
    drawn under the marker the change wrote it with, so what is added, what is
    removed and what is kept as context stay apart on a terminal without
    colour. No character of a line is rewritten and a line wider than the
    window continues on the next row instead of being cut.
    """
    head = FENCE_OPEN
    if block.language:
        head += " " + block.language + " "
    head += RULE * max(0, width - cell_width(head))
    bottom = FENCE_CLOSE + RULE * max(0, width - 1)
    lines = [styled(head, "2", style)]
    room = max(1, width - cell_width(CODE_INDENT))
    for name in block.files:
        lines.extend(_marked_rows(DIFF_FILE, name, "1", room, style))
    for marker, text in block.change:
        lines.extend(
            _marked_rows(marker + " ", text, DIFF_CODES.get(marker, ""), room, style)
        )
    lines.append(styled(bottom, "2", style))
    return lines


def _marked_rows(
    mark: str, text: str, code: str, room: int, style: str
) -> List[str]:
    """One marked line of a change as the rows it takes under its marker."""
    characters = [(character, code) for character in mark + text]
    out: List[str] = []
    for row in _rows_of(characters, room, words=False) or [[]]:
        while row and row[-1][0] == " ":
            row = row[:-1]
        out.append(CODE_INDENT + _render(row, style))
    return out


def plain_spans(spans: Sequence["markup.Span"]) -> str:
    """The text a reader sees for inline content, without the markup around it."""
    return "".join(character for character, _code in _characters(spans))


def span_lines(
    spans: Sequence["markup.Span"], width: int, style: str, indent: str = ""
) -> List[str]:
    """One line of a reply as the rows it takes, its content styled per span."""
    room = max(1, width - cell_width(indent))
    characters = _characters(spans)
    if not characters:
        return [indent]
    lines: List[str] = []
    for index, row in enumerate(_rows_of(characters, room)):
        head = indent if index == 0 else " " * cell_width(indent)
        lines.append(head + _render(row, style))
    return lines


def _characters(
    spans: Sequence["markup.Span"], base: str = ""
) -> List[Tuple[str, str]]:
    """Every character of a line with the styling that carries it."""
    out: List[Tuple[str, str]] = []
    for span in spans:
        code = SPAN_CODES.get(span.kind) or base
        out.extend((character, code) for character in span.text)
        if span.kind == markup.LINK and span.target and span.target != span.text:
            # The target is shown beside the text, so the reader sees where the
            # link goes without the markup that marked it.
            for character in " (" + span.target + ")":
                out.append((character, "" if character in "() " else code))
    return out


def _cut(characters: Sequence[Tuple[str, str]], room: int, words: bool = True) -> int:
    """How many characters of ``characters`` fit a row of ``room`` cells."""
    used = 0
    for index, (character, _code) in enumerate(characters):
        size = cell_width(character)
        if used + size > room:
            if not index:
                # A character wider than the room still needs a row of its own.
                return 1
            if words:
                for stop in range(index, 0, -1):
                    if characters[stop - 1][0] == " ":
                        return stop
            return index
        used += size
    return len(characters)


def _rows_of(
    characters: Sequence[Tuple[str, str]], room: int, words: bool = True
) -> List[List[Tuple[str, str]]]:
    """``characters`` split into rows of at most ``room`` cells each."""
    rows: List[List[Tuple[str, str]]] = []
    kept = list(characters)
    while kept:
        cut = _cut(kept, room, words)
        rows.append(kept[:cut])
        kept = kept[cut:]
        if words:
            # The space a row was wrapped at is not shown twice.
            while kept and kept[0][0] == " ":
                kept = kept[1:]
    return rows


def _render(characters: Sequence[Tuple[str, str]], style: str) -> str:
    """One row of characters, each run carried by its own styling."""
    out: List[str] = []
    run: List[str] = []
    code = ""
    for character, kind in characters:
        if kind != code:
            out.append(styled("".join(run), code, style))
            run = []
            code = kind
        run.append(character)
    out.append(styled("".join(run), code, style))
    return "".join(out)


class Item:
    """One piece of an answer."""

    def __init__(self, kind: str, data: Optional[Dict[str, Any]] = None) -> None:
        self.kind = kind
        self.data: Dict[str, Any] = dict(data or {})


def detail_signature(item: Item) -> str:
    """What one action or code change shows when it is asked for whole.

    The mark of an entry already shown whole covers only the content of that
    entry: text, another action or a further turn joining the same block never
    makes the same change eligible to be shown a second time. A new report for
    the same action that changes what it says makes its whole content reachable
    again.
    """
    if item.kind == PROPOSAL:
        return repr(item.data.get("files"))
    return repr(
        tuple(
            str(item.data.get(field) or "")
            for field in (
                "name",
                "target",
                "reason",
                "outcome",
                "result",
                "progress",
                "actor",
                "stage",
                "release",
                "task",
                "retry_of",
                "project",
            )
        )
    )


class Block:
    """One turn of the dialog: the owner's message or the agent's answer.

    ``waiting`` marks a message the owner has sent whose request has not
    started yet: it is shown in full on the screen from the moment it was
    sent, and joins the journal in its place once its request starts.
    """

    def __init__(
        self,
        role: str,
        text: str = "",
        items: Optional[List[Item]] = None,
        state: str = LIVE,
        waiting: bool = False,
    ) -> None:
        self.role = role
        self.text = text
        self.items: List[Item] = list(items or [])
        self.state = state
        self.waiting = waiting


class Composition:
    """What the session holds, independent of how it is drawn."""

    def __init__(
        self, labels: Dict[str, str], style: str = markup.RAW
    ) -> None:
        self.labels = labels
        # How the agent's replies are presented: as they were written, or read
        # as their constructs, which the surface the owner reads decides.
        self.style = style
        self.blocks: List[Block] = []
        # The state area as it is written: the statement of the selected
        # project, and the state of the current work beside it.
        self.project_state: List[str] = []
        self.work: List[str] = []
        # The compact working-state section: at most two rows, drawn in place
        # above the input line so its own rows change without a line being
        # added. A section grouped by project keeps one block per project and
        # wraps its rows instead of cutting them, so every project's own work
        # stays whole under its own name.
        self.section: List[str] = []
        self.section_limit: Optional[int] = MAX_SECTION_ROWS
        self.section_wrap = False
        # The block directly below the input window: the current release on its
        # first line and the current task on its second, as the engine reported
        # them. It always holds exactly two rows, drawn in place under the
        # window, so a change of the work replaces its rows without adding a
        # row, moving anything or reprinting the dialog.
        self.block: List[str] = []
        # The in-flight indicator: ``None`` when no request is in flight, the
        # empty string before a concrete action is reported, and the reported
        # action while one is. It is drawn in place as one row, so its updates
        # replace its text without adding a row or moving anything below it.
        self.indicator: Optional[str] = None
        # The question the agent is waiting to hear about: its questions, the
        # option the owner picked and the answer being typed. It is drawn in
        # place as well, because the highlight and the checkboxes change with
        # every keystroke.
        self.question: Optional[Dict[str, Any]] = None
        # The engine's commands offered after a slash: the entries the list
        # shows and the one the owner would run. It is drawn in place beside the
        # input window, because it changes with every keystroke.
        self.suggestions: Optional[Dict[str, Any]] = None
        # The structured task list of the current release, the task detail the
        # owner selected, or nothing when the view is closed.
        self.task_view: Optional[Dict[str, Any]] = None
        # What was already shown whole, per action or code change entry: the
        # mark of an entry is the content it showed, so the owner asking for
        # the same change again never shows it twice while any other shortened
        # entry stays reachable on request.
        self.detailed: Dict[int, str] = {}
        # Whether the running-action area keeps its fixed rows, so entries
        # arriving and settling while the owner types never move the input.
        self.running_pin = False
        self.revision = 0
        # How often what the journal writes changed: the blocks, their items
        # and the state area. A surface that only draws the live part again —
        # a typed character, an indicator — leaves the journal as it is.
        self.journal_revision = 0

    # -- content --------------------------------------------------------

    def touch(self) -> None:
        self.revision += 1

    def journal_touch(self) -> None:
        self.journal_revision += 1
        self.revision += 1

    def _insert_before_waiting(self, block: Block) -> None:
        """Place ``block`` ahead of the sent messages still waiting their turn.

        Waiting messages always stay a suffix of the conversation, so what
        the journal has already written and the turns kept on disk keep their
        order while new sent messages stand behind them.
        """
        index = len(self.blocks)
        while index > 0 and getattr(self.blocks[index - 1], "waiting", False):
            index -= 1
        self.blocks.insert(index, block)

    def add_owner(self, text: str, waiting: bool = False) -> Block:
        block = Block("owner", text=text, waiting=waiting)
        if waiting:
            self.blocks.append(block)
        else:
            self._insert_before_waiting(block)
        self.journal_touch()
        return block

    def add_answer(self, state: str = LIVE) -> Block:
        block = Block("agent", state=state)
        self._insert_before_waiting(block)
        self.journal_touch()
        return block

    def last_block(self) -> Optional[Block]:
        """The last turn that is not a message still waiting its turn."""
        for block in reversed(self.blocks):
            if getattr(block, "waiting", False):
                continue
            return block
        return None

    def live(self) -> Optional[Block]:
        """The answer the agent is composing, if one is."""
        block = self.last_block()
        if block is not None and block.role == "agent" and block.state == LIVE:
            return block
        return None

    def answer_before(self) -> Optional[Block]:
        """The current answer: live, or the one that has just been completed."""
        block = self.last_block()
        return block if block is not None and block.role == "agent" else None

    def waiting_blocks(self) -> List[Block]:
        """The owner's sent messages whose requests have not started yet."""
        return [
            block
            for block in self.blocks
            if block.role == "owner" and getattr(block, "waiting", False)
        ]

    def waiting_lines(self, width: int) -> List[str]:
        """The waiting sent messages in full, in the order they were sent."""
        lines: List[str] = []
        for block in self.waiting_blocks():
            lines.extend(self.owner_lines(block, width))
        return lines

    def add(self, item: Item) -> Item:
        block = self.live()
        if block is None:
            block = self.add_answer()
        block.items.append(item)
        self.journal_touch()
        return item

    def add_activity(self, texts: Sequence[str]) -> Block:
        """Add reported activity as its own complete entry of the session.

        The entry stands apart from the dialog and from the answers: it is not
        a turn the agent gave and carries no answer title, so a status or stage
        the engine reported reads as the session's own activity entry.
        """
        block = Block(
            "activity",
            items=[Item(ACTIVITY, {"text": text}) for text in texts],
            state=DONE,
        )
        self._insert_before_waiting(block)
        self.journal_touch()
        return block

    def append_text(self, delta: str, source: str = "") -> None:
        """Add text to the answer, written under the project that reported it.

        ``source`` names the project a message belongs to. Text of the same
        project joins the text beside it, as an answer arriving piece by piece
        does; text of another project, or of none, never joins it, and a message
        that carries a project is written with that project's name before it.
        A message that names no project is added as it was given.
        """
        block = self.live()
        if block is None:
            block = self.add_answer()
        last = block.items[-1] if block.items else None
        if (
            last is not None
            and last.kind == TEXT
            and not last.data.get("closed")
            and last.data.get("source", "") == source
        ):
            last.data["text"] = last.data.get("text", "") + delta
        else:
            if source:
                delta = PROJECT_MARK % source + delta
            block.items.append(Item(TEXT, {"text": delta, "source": source}))
        self.journal_touch()

    def close_text(self) -> None:
        """Stop adding further text to the text row being written.

        The journal writes what it has shown once and never rewrites a row.
        When an action settles in the middle of a text still growing, the
        text shown so far ends there and the text that follows starts below
        the settled entry as a text of its own.
        """
        block = self.live()
        if block is None:
            return
        if not block.items:
            return
        last = block.items[-1]
        if last.kind == TEXT and not last.data.get("closed"):
            last.data["closed"] = True

    def finish(self, state: str) -> Optional[Block]:
        block = self.live()
        if block is None:
            block = self.answer_before()
        if block is None:
            return None
        block.state = state
        if state == INTERRUPTED:
            block.items.append(Item(NOTICE, {"text": self.labels["interrupted"]}))
        self.journal_touch()
        return block

    def set_work(
        self, lines: Sequence[str], project: Optional[Sequence[str]] = None
    ) -> bool:
        """Show ``lines`` as the state of the work; ``False`` when unchanged.

        ``project`` states the selected project beside it; left out, the
        project the composition already states is kept.
        """
        wanted = list(lines)
        wanted_project = self.project_state if project is None else list(project)
        if wanted == self.work and wanted_project == self.project_state:
            return False
        self.work = wanted
        self.project_state = wanted_project
        self.journal_touch()
        return True

    def coloured(self) -> bool:
        """Whether the surface shows the colours that tell the regions apart."""
        return self.style == markup.COLOUR

    def region_lines(self, region: str, lines: Sequence[str]) -> List[str]:
        """``lines`` drawn in the colour of ``region`` where the surface shows it."""
        coloured = self.coloured()
        return [region_styled(line, region, coloured) for line in lines]

    def state_title(self, width: int) -> str:
        """The title of the state area, drawn in the colour of the current work."""
        return region_styled(
            _title(self.labels["state"], width), WORK_REGION, self.coloured()
        )

    def work_lines(self) -> List[str]:
        """The state area as it is written: the project, then the current work."""
        project = self.region_lines(PROJECT_REGION, self.project_state)
        return project + self.region_lines(WORK_REGION, self.work)

    def set_section(
        self,
        lines: Sequence[str],
        limit: Optional[int] = MAX_SECTION_ROWS,
        wrap: bool = False,
    ) -> bool:
        """Show ``lines`` as the working-state section; ``False`` when unchanged.

        A section without its own grouping says what it says in at most
        ``limit`` rows and a row longer than the display is shortened. A
        grouped section states every group's rows whole, wrapped to the display
        instead of cut, and its ``limit`` of ``None`` keeps every group. A
        section that would repeat what it already says is not set, so the
        screen writes nothing.
        """
        wanted = list(lines)
        if (
            wanted == self.section
            and limit == self.section_limit
            and wrap == self.section_wrap
        ):
            return False
        self.section = wanted
        self.section_limit = limit
        self.section_wrap = wrap
        self.touch()
        return True

    def set_block(self, lines: Sequence[str]) -> bool:
        """Show ``lines`` as the block under the input window; ``False`` unchanged.

        The block always keeps its two rows: a line the engine does not report
        leaves its row empty instead of taking the row away, so the block never
        changes size or place as the work moves.
        """
        wanted = list(lines)
        if wanted == self.block:
            return False
        self.block = wanted
        self.touch()
        return True

    def set_indicator(self, action: Optional[str]) -> bool:
        """Show ``action`` as the request in flight; ``False`` when unchanged.

        ``None`` states that no request is in flight, so the indicator leaves
        the screen; the empty string states a request is in flight before any
        concrete action has been reported, so the clear in-progress label is
        shown until one is.
        """
        if action == self.indicator:
            return False
        self.indicator = action
        self.touch()
        return True

    def set_question(self, surface: Optional[Dict[str, Any]]) -> bool:
        """Show ``surface`` as the question waiting for the owner; ``False`` when unchanged.

        ``None`` states that no question is pending, so the surface stops being
        drawn: a question the engine no longer reports leaves the screen.
        """
        if surface == self.question:
            return False
        self.question = surface
        self.touch()
        return True

    def set_suggestions(self, surface: Optional[Dict[str, Any]]) -> bool:
        """Show ``surface`` as the commands offered after a slash; ``False`` unchanged.

        ``None`` states that no list is open, so the surface stops being drawn:
        the rows it took leave the screen with nothing left behind.
        """
        if surface == self.suggestions:
            return False
        self.suggestions = surface
        self.touch()
        return True

    def set_task_view(self, surface: Optional[Dict[str, Any]]) -> bool:
        """Show ``surface`` as the task list or the selected task's detail.

        ``None`` closes the view, so the rows it took leave the screen with
        nothing left behind. The surface keeps the entries of the current
        release, the entry the owner selected and how far a long document has
        been scrolled.
        """
        if surface == self.task_view:
            return False
        self.task_view = surface
        self.touch()
        return True

    def set_labels(self, labels: Dict[str, str]) -> None:
        self.labels = labels
        self.journal_touch()

    # -- actions --------------------------------------------------------

    def report_action(self, data: Dict[str, Any]) -> Item:
        """Show one report of an action the agent performed.

        A report that carries the identifier of an entry already shown in this
        turn settles that entry in place; any other report is a new entry,
        appended where the action happened.
        """
        data = dict(data)
        data.setdefault("outcome", ACTION_DONE)
        block = self.live()
        if block is None:
            block = self.add_answer()
        key = str(data.get("id") or "")
        if key:
            for item in reversed(block.items):
                if item.kind != ACTION or item.data.get("id") != key:
                    continue
                if any(
                    data.get(field)
                    and item.data.get(field)
                    and str(data[field]) != str(item.data[field])
                    for field in ("name", "target")
                ):
                    # The same identifier naming another action is that action's
                    # own entry, never a rewrite of the earlier one.
                    continue
                for field, value in data.items():
                    if value not in (None, ""):
                        item.data[field] = value
                self.journal_touch()
                return item
        item = Item(ACTION, data)
        block.items.append(item)
        self.journal_touch()
        return item

    def abandon_actions(self, keep: Sequence[Item] = ()) -> bool:
        """Mark every entry still shown as started as not completed.

        A request that ends without a final outcome for an action leaves its
        entry marked as started for ever otherwise; the entry keeps its place
        and states that it never completed. Work reported by the live feed is
        not part of the request and keeps its own outcome: its entries are
        named in ``keep`` and are never changed here.
        """
        preserved = {id(item) for item in keep}
        pending = [
            item
            for block in self.blocks
            if block.role == "agent"
            for item in block.items
            if item.kind == ACTION
            and item.data.get("outcome") == ACTION_STARTED
            and id(item) not in preserved
        ]
        for item in pending:
            item.data["outcome"] = ACTION_NOT_COMPLETED
        if pending:
            self.journal_touch()
        return bool(pending)

    def add_activity_item(self, item: Item) -> Block:
        """Add one reported item as its own complete activity entry."""
        block = Block("activity", items=[item], state=DONE)
        self._insert_before_waiting(block)
        self.journal_touch()
        return block

    def proposal_shortened(
        self, data: Dict[str, Any], width: int, height: Optional[int] = None
    ) -> bool:
        """Whether a proposal shows less than its whole diff on one page."""
        page = diff_page_rows(height)
        for entry in data.get("files") or []:
            units = self.proposal_file_units(entry, width)
            full = [line for lines, _count in units for line in lines]
            if len(full) > page:
                return True
        return False

    def action_shortened(self, data: Dict[str, Any], width: int) -> bool:
        """Whether a compact action entry cuts its target or its attribution."""
        name = row_text(data.get("name")) or self.labels.get(
            "action_unknown", "?"
        )
        target = row_text(data.get("target") or "")
        outcome = row_text(self.action_outcome(data))
        head = ACTION_MARKER + " " + name
        tail = "  " + outcome
        room = self.action_row_room(width, head, tail)
        if target and shorten(target, room) != target:
            return True
        attribution = self.action_attribution_text(data)
        if not attribution:
            return False
        return shorten(attribution, self.action_attribution_room(width)) != attribution

    @staticmethod
    def action_row_room(width: int, head: str, tail: str) -> int:
        """The cells an action row gives its target, keeping one cell free.

        An entry's own row is one row of the main area: the target is cut to
        what is left beside the action and the state word, and one cell stays
        free at the end so the row never fills the display and is never laid
        out again as a wrapped row.
        """
        room = width - cell_width(head) - cell_width(tail) - 2
        return max(1, room)

    @staticmethod
    def action_attribution_room(width: int) -> int:
        """The cells an attribution row has, keeping one cell free."""
        return max(1, width - cell_width("    ") - 1)

    def details_item(
        self, width: int = 80, height: Optional[int] = None
    ) -> Optional[Item]:
        """The whole of what an entry shortened, as its own entry, once.

        A compact entry shortens a long target and a proposal shows a preview of
        its diff; the whole of both stays one request away. Because the journal
        is written once and never rewritten, the whole content is offered as an
        entry of its own, and the same entry is never shown whole twice. Each
        reported action and code change keeps its own entry, so a shortened
        change stays reachable on request even after later entries arrived: the
        newest shortened entry not yet shown whole is offered first, and once
        every one of them was shown nothing is offered again.
        """
        candidates = []
        for block in reversed(self.blocks):
            if getattr(block, "waiting", False) or block.role == "owner":
                continue
            actions = []
            proposals = []
            shown = []
            for item in block.items:
                if item.kind not in (ACTION, PROPOSAL):
                    continue
                signature = detail_signature(item)
                if self.detailed.get(id(item)) == signature:
                    continue
                if item.kind == ACTION:
                    actions.append(item.data)
                else:
                    proposals.append(item.data)
                shown.append((id(item), signature))
            if not actions and not proposals:
                continue
            if not (
                any(
                    self.proposal_shortened(data, width, height)
                    for data in proposals
                )
                or any(self.action_shortened(data, width) for data in actions)
            ):
                continue
            candidates.append((actions, proposals, shown))
        if not candidates:
            return None
        actions, proposals, shown = candidates[0]
        for key, signature in shown:
            self.detailed[key] = signature
        return Item(DETAIL, {"actions": actions, "proposals": proposals})

    # -- proposals ------------------------------------------------------

    def proposal_totals(self, files: Sequence[Dict[str, Any]]) -> Tuple[int, int]:
        """How many lines the whole proposal adds and how many it removes."""
        added = 0
        removed = 0
        for entry in files:
            for row in entry.get("rows") or []:
                marker = row[0]
                if marker == DIFF_ADDED:
                    added += 1
                elif marker == DIFF_REMOVED:
                    removed += 1
        return added, removed

    # -- drawing --------------------------------------------------------

    def item_lines(
        self, item: Item, width: int, height: Optional[int] = None
    ) -> List[str]:
        """The drawn form of one piece of an answer.

        The agent's text is read as the constructs it is written with unless the
        surface shows text alone, the session's own wording is shown as it is
        worded and an action as the entry naming it.
        """
        if item.kind == ACTION:
            return self.action_lines(item, width)
        if item.kind == ACTIVITY:
            return entry_lines(
                ACTIVITY_MARKER + " " + str(item.data.get("text") or ""), width
            )
        if item.kind == PROPOSAL:
            return self.proposal_lines(item, width, height)
        if item.kind == DETAIL:
            return self.detail_lines(item, width)
        if item.kind == TEXT:
            return reply_lines(item.data.get("text", ""), width, self.style)
        return plain_lines(item.data.get("text", ""), width)

    def detail_lines(self, item: Item, width: int) -> List[str]:
        """One entry holding the whole of what the turn above shortened.

        Every action's target and result is shown in full and every proposal
        shows its whole diff, so nothing the agent reported is out of reach.
        """
        lines: List[str] = []
        for data in item.data.get("actions") or []:
            lines.extend(
                self.action_detail_lines(
                    str(data.get("name") or "") or self.labels.get("action_unknown", "?"),
                    str(data.get("target") or ""),
                    str(data.get("reason") or ""),
                    self.action_outcome(data),
                    width,
                    actor=str(data.get("actor") or ""),
                    stage=str(data.get("stage") or ""),
                    release=str(data.get("release") or ""),
                    task=str(data.get("task") or ""),
                    retry_of=str(data.get("retry_of") or ""),
                    progress=str(data.get("progress") or ""),
                    project=str(data.get("project") or ""),
                    result=str(data.get("result") or ""),
                )
            )
        for data in item.data.get("proposals") or []:
            for entry in data.get("files") or []:
                lines.extend(self.proposal_file_lines(entry, width, whole=True))
        return lines

    def action_outcome(self, data: Dict[str, Any]) -> str:
        """The session's own word for the state one action ended in."""
        outcome = str(data.get("outcome") or ACTION_DONE)
        return self.labels.get("action_outcome_" + outcome) or self.labels.get(
            "action_outcome_" + ACTION_DONE, outcome
        )

    def action_lines(self, item: Item, width: int) -> List[str]:
        """One action entry: what was done, on what, and how it ended.

        The entry opens with the action's name, its target and how it ended on
        one compact row, so every entry reads the same way wherever it is
        shown and whatever work reported it. What the work reports about the
        action — the role or runtime, the stage, the release and task, a retry,
        its progress and its result — follows in indented rows under it. The
        whole target and the whole result stay one request away, in the entry
        of details.
        """
        data = item.data
        name = row_text(data.get("name")) or self.labels.get(
            "action_unknown", "?"
        )
        target = row_text(data.get("target") or "")
        outcome = row_text(self.action_outcome(data))
        head = ACTION_MARKER + " " + name
        tail = "  " + outcome
        room = self.action_row_room(width, head, tail)
        # The target is shortened to what fits beside the action name and the
        # state word, so the entry stays one row with its state word last and
        # nothing else after it.
        shown = shorten(target, room) if target else ""
        row = head + (" " + shown if shown else "") + tail
        lines = word_rows(row, width)
        lines.extend(self.action_attribution_lines(data, width))
        return lines

    def action_attribution_text(self, data: Dict[str, Any]) -> str:
        """What the work reported about one action, as one row of text."""
        return row_text(" · ".join(self.action_attribution_parts(data)))

    def action_attribution_parts(self, data: Dict[str, Any]) -> List[str]:
        """What the work reported about one action, in the order it is read.

        The result the action gave, or the reason it failed or never
        completed, is part of the attribution beside the role and stage that
        reported it, never squeezed into the row naming the action.
        """
        parts: List[str] = []
        project = str(data.get("project") or "")
        actor = str(data.get("actor") or "")
        stage = str(data.get("stage") or "")
        release = str(data.get("release") or "")
        task = str(data.get("task") or "")
        retry_of = str(data.get("retry_of") or "")
        progress = str(data.get("progress") or "")
        result = str(data.get("result") or "")
        reason = str(data.get("reason") or "")
        outcome = data.get("outcome")
        if project:
            parts.append("[" + project + "]")
        if actor:
            parts.append(actor)
        if stage:
            parts.append(self.labels.get("action_stage", "stage %s") % stage)
        if outcome in (ACTION_FAILED, ACTION_NOT_COMPLETED):
            carried = reason or result
        else:
            carried = result
        if carried:
            parts.append(carried)
        if progress and outcome == ACTION_STARTED:
            parts.append(progress)
        if retry_of:
            parts.append(self.labels.get("action_retry", "retry of %s") % retry_of)
        if release:
            parts.append(self.labels.get("action_release", "release %s") % release)
        if task:
            parts.append(self.labels.get("action_task", "task %s") % task)
        return parts

    def action_attribution_lines(
        self, data: Dict[str, Any], width: int
    ) -> List[str]:
        """What the work reported about one action, as rows under its entry.

        The attribution stays under the entry's own row so the entry itself
        keeps the one shape every action has: its name, its target and its
        outcome. A surface that shows no colour reads the same rows.
        """
        attribution = self.action_attribution_text(data)
        if not attribution:
            return []
        # The attribution keeps one row, the result it carries kept before the
        # details a reader can look up elsewhere, so an entry takes no more of
        # the main area than its own row and the line under it.
        room = self.action_attribution_room(width)
        return ["    " + shorten(attribution, room)]

    def action_detail_lines(
        self,
        name: str,
        target: str,
        reason: str,
        outcome: str,
        width: int,
        actor: str = "",
        stage: str = "",
        release: str = "",
        task: str = "",
        retry_of: str = "",
        progress: str = "",
        project: str = "",
        result: str = "",
    ) -> List[str]:
        """One action entry with its whole target, result and attribution."""
        name = row_text(name)
        target = row_text(target)
        reason = row_text(reason)
        result = row_text(result)
        outcome = row_text(outcome)
        head = ACTION_MARKER + " " + name + "  " + outcome
        lines = word_rows(head, width)
        extra: List[str] = []
        if project:
            extra.append("[" + project + "]")
        if actor:
            extra.append(actor)
        if stage:
            extra.append(self.labels.get("action_stage", "stage %s") % stage)
        if release:
            extra.append(self.labels.get("action_release", "release %s") % release)
        if task:
            extra.append(self.labels.get("action_task", "task %s") % task)
        if retry_of:
            extra.append(self.labels.get("action_retry", "retry of %s") % retry_of)
        if extra:
            room = max(8, width - 4)
            lines.extend("    " + row for row in word_rows("; ".join(extra), room))
        if progress:
            lines.extend(self.field_lines("action_progress", progress, width))
        if target:
            lines.extend(self.field_lines("action_target", target, width))
        if reason:
            lines.extend(self.field_lines("result", reason, width))
        if result and result != reason:
            lines.extend(self.field_lines("result", result, width))
        return lines

    def field_lines(self, key: str, value: str, width: int) -> List[str]:
        """One labelled field of an expanded entry, wrapped under its label."""
        prefix = "    " + self.labels.get(key, key) + " "
        room = max(8, width - cell_width(prefix))
        rows = word_rows(value, room)
        out = [prefix + rows[0]]
        for row in rows[1:]:
            out.append(" " * cell_width(prefix) + row)
        return out

    # -- proposals ------------------------------------------------------

    def proposal_lines(
        self, item: Item, width: int, height: Optional[int] = None
    ) -> List[str]:
        """One proposal of file changes, as the owner reads it before deciding.

        Each affected file is shown with what it adds and what it removes, in
        the order the agent presented them, and the proposal states how many
        files it touches and how many lines it changes, per file and in total.
        A change taller than one visible page of the main area is shown within
        that page and followed by a marker that it is shortened.
        """
        files = list(item.data.get("files") or [])
        added, removed = self.proposal_totals(files)
        counts = (len(files), added, removed)
        lines = plain_lines(self.labels["proposal_title"], width)
        lines.extend(plain_lines(self.labels["proposal_summary"] % counts, width))
        for entry in files:
            lines.extend(
                self.proposal_file_lines(entry, width, height=height)
            )
        lines.extend(plain_lines(self.labels["proposal_total"] % counts, width))
        return lines

    def proposal_file_units(
        self, entry: Dict[str, Any], width: int
    ) -> List[Tuple[List[str], int]]:
        """One file of a proposal as its header and its diff row units."""
        rows = list(entry.get("rows") or [])
        added = sum(1 for row in rows if row[0] == DIFF_ADDED)
        removed = sum(1 for row in rows if row[0] == DIFF_REMOVED)
        name = str(entry.get("name") or "") or self.labels["proposal_unnamed"]
        head = name + "  " + self.labels["proposal_file_counts"] % (added, removed)
        units: List[Tuple[List[str], int]] = [
            (plain_lines(head, width), 0)
        ]
        if entry.get("missing") is not None:
            reason = str(entry.get("missing") or "") or self.labels[
                "proposal_missing_generic"
            ]
            units.append((plain_lines(self.labels["proposal_missing"] % reason, width), 0))
            return units
        for row in rows:
            units.append((plain_lines(row[0] + " " + row[1], width), 1))
        return units

    def limit_diff_units(
        self, units: Sequence[Tuple[List[str], int]], width: int, page: int
    ) -> List[str]:
        """Fit ``units`` into one page, marking clearly what was left out."""
        total_diff = sum(count for _lines, count in units)
        full = [line for lines, _count in units for line in lines]
        if len(full) <= page:
            return full
        probe = plain_lines(
            self.labels["proposal_hidden"] % max(1, total_diff), width
        )
        limit = max(0, page - len(probe))
        shown: List[str] = []
        shown_diff = 0
        for lines, count in units:
            if len(shown) + len(lines) > limit:
                break
            shown.extend(lines)
            shown_diff += count
        hidden = max(1, total_diff - shown_diff)
        if total_diff <= shown_diff:
            hidden = max(1, len(full) - len(shown))
        marker = plain_lines(self.labels["proposal_hidden"] % hidden, width)
        while len(shown) + len(marker) > page and shown:
            shown.pop()
        return shown + marker

    def proposal_file_lines(
        self,
        entry: Dict[str, Any],
        width: int,
        whole: bool = False,
        height: Optional[int] = None,
    ) -> List[str]:
        """One file of a proposal: its name, its counts and its own diff.

        A diff taller than one page of the main area is never shortened
        silently: the rows it does not show are counted and the whole diff stays
        one key away, in the entry of details. A part of a proposal that cannot
        be displayed is named instead of being shown as complete.
        """
        rows = list(entry.get("rows") or [])
        name = str(entry.get("name") or "") or self.labels["proposal_unnamed"]
        if entry.get("missing") is not None:
            return [line for lines, _count in self.proposal_file_units(entry, width) for line in lines]
        if whole:
            added = sum(1 for row in rows if row[0] == DIFF_ADDED)
            removed = sum(1 for row in rows if row[0] == DIFF_REMOVED)
            lines = plain_lines(
                name + "  " + self.labels["proposal_file_counts"] % (added, removed),
                width,
            )
            drawn: List[str] = []
            for row in rows:
                drawn.extend(plain_lines(row[0] + " " + row[1], width))
            lines.extend(drawn)
            if len(drawn) > diff_page_rows(height):
                lines.extend(
                    plain_lines(self.labels["proposal_all_shown"] % len(rows), width)
                )
            return lines
        units = self.proposal_file_units(entry, width)
        return self.limit_diff_units(units, width, diff_page_rows(height))

    def answer_lines(
        self, width: int, height: Optional[int] = None
    ) -> List[str]:
        block = self.answer_before()
        if block is None:
            return []
        return self.answer_lines_of(block, width, height)

    def owner_lines(self, block: Block, width: int) -> List[str]:
        prefix = self.labels["you"] + " "
        room = max(8, width - len(prefix))
        lines = plain_lines(block.text, room)
        out = [prefix + lines[0]]
        for line in lines[1:]:
            out.append(" " * len(prefix) + line)
        return out

    def conversation(
        self, width: int, height: Optional[int] = None
    ) -> List[str]:
        """The dialog history and the current answer, in one continuous column."""
        visible = [
            block
            for block in self.blocks
            if not getattr(block, "waiting", False)
        ]
        answer_block = visible[-1] if visible and visible[-1].role == "agent" else None
        history_blocks = (
            visible[:-1] if answer_block is not None else visible
        )
        history: List[str] = []
        for block in history_blocks:
            if block.role == "owner":
                history.extend(self.owner_lines(block, width))
            else:
                history.extend(self.answer_lines_of(block, width, height))
        answer = (
            self.answer_lines_of(answer_block, width, height)
            if answer_block is not None
            else []
        )
        out: List[str] = []
        if history:
            out.append(_title(self.labels["dialog"], width))
            out.extend(history)
        if answer:
            out.append(_title(self.labels["answer"], width))
            out.extend(answer)
        return out

    def answer_lines_of(
        self, block: Block, width: int, height: Optional[int] = None
    ) -> List[str]:
        lines: List[str] = []
        for item in block.items:
            lines.extend(self.item_lines(item, width, height))
        if block.state == INTERRUPTED and not any(
            item.kind == NOTICE for item in block.items
        ):
            lines.append(self.labels["interrupted"])
        return lines

    def running_actions(self) -> List[Item]:
        """The actions still running, in the order they were reported.

        An action enters the journal as soon as it settles, so the live area
        holds only the actions whose outcome the work has not reported yet.
        """
        seen: set = set()
        found: List[Item] = []
        for block in self.blocks:
            for item in block.items:
                if (
                    item.kind == ACTION
                    and item.data.get("outcome") == ACTION_STARTED
                    and id(item) not in seen
                ):
                    seen.add(id(item))
                    found.append(item)
        return found

    def running_action_lines(
        self, width: int, room: Optional[int] = None
    ) -> List[str]:
        """The running actions as rows of the main area, with their progress.

        The journal keeps what the work settled, once, in the terminal's own
        scrollback; an action still running is drawn beside the input where it
        is drawn again in place as its progress arrives, so it stays visible
        for as long as it runs and never changes a row already settled.
        """
        groups = [
            group
            for group in (
                self.action_lines(item, width)
                for item in self.running_actions()
            )
            if group
        ]
        if not self.running_pin:
            lines = [line for group in groups for line in group]
            return lines[:room] if room is not None else lines
        # The area keeps a fixed height while an entry changes or settles, so
        # the input window never moves under the owner's typing. Every running
        # action keeps its own row first and its attribution rows follow.
        area = RUNNING_AREA_ROWS
        if room is not None:
            area = min(area, max(0, room))
        if area <= 0:
            return []
        budgets = [0] * len(groups)
        remaining = area
        for index in range(min(len(groups), area)):
            budgets[index] = 1
            remaining -= 1
        for index, group in enumerate(groups):
            if remaining <= 0 or budgets[index] == 0:
                continue
            extra = min(len(group) - 1, remaining)
            budgets[index] += extra
            remaining -= extra
        kept: List[str] = []
        for group, budget in zip(groups, budgets):
            kept.extend(group[:budget])
        return kept[:area] + [""] * max(0, area - len(kept))

    def state_lines(self, width: int) -> List[str]:
        """The state area as rows: the selected project, then the current work.

        Each part is drawn in the colour of its own region, so the project and
        the work stay apart wherever the state area is shown.
        """
        out: List[str] = []
        coloured = self.coloured()
        for region, lines in (
            (PROJECT_REGION, self.project_state),
            (WORK_REGION, self.work),
        ):
            for line in lines:
                out.extend(
                    region_styled(row, region, coloured)
                    for row in plain_lines(line, width)
                )
        return out

    def section_lines(self, width: int) -> List[str]:
        """The working-state section as rows: one row per line, at most two.

        An ungrouped section shortens a line longer than the display to it, so
        it keeps its own rows instead of wrapping into more of them; a grouped
        section wraps each project's own rows whole so none of its work is cut.
        Every row is drawn in the colour of the task list — including the plain
        statement a project with no work of its own shows.
        """
        coloured = self.coloured()
        lines = (
            list(self.section)
            if self.section_limit is None
            else self.section[: self.section_limit]
        )
        if self.section_wrap:
            rows: List[str] = []
            for line in lines:
                rows.extend(
                    region_styled(row, TASKS_REGION, coloured)
                    for row in plain_lines(line, width)
                )
            return rows
        rows = [
            region_styled(shorten(line, width), TASKS_REGION, coloured)
            for line in lines
        ]
        # A section that says something always takes its rows, an absent
        # part leaving its row empty: its size and its place never change as the
        # work moves, so a change of the work is drawn in the rows it already has
        # and nothing under it moves. A section with nothing at all to say takes
        # no row, as it did before.
        if rows and self.section_limit is not None:
            rows.extend([""] * max(0, self.section_limit - len(rows)))
        return rows

    def block_lines(self, width: int) -> List[str]:
        """The block under the input window as rows: always exactly two.

        A row longer than the display is shortened to it rather than wrapped, so
        the block keeps its two rows and its place below the input window at any
        width. Every row is drawn in the block's own colour, and its labels keep
        it apart where the surface shows no colour.
        """
        rows = list(self.block)[:BLOCK_ROWS]
        rows.extend([""] * (BLOCK_ROWS - len(rows)))
        coloured = self.coloured()
        return [
            region_styled(shorten(row, width), BLOCK_REGION, coloured)
            for row in rows
        ]

    def indicator_lines(self, width: int) -> List[str]:
        """The request in flight as the one row naming its current action.

        The row is shortened to the display rather than wrapped, so the
        indicator always keeps its own single row and an update replaces its
        text in place without pushing anything on the screen.
        """
        if self.indicator is None:
            return []
        if self.indicator:
            text = self.labels["indicator_action"] % self.indicator
        else:
            text = self.labels["indicator_generic"]
        row = shorten(INDICATOR_MARKER + " " + text, width)
        return [region_styled(row, WORK_REGION, self.coloured())]

    def question_lines(self, width: int) -> List[str]:
        """The question waiting for the owner, as the screen draws it.

        The question's own text opens the surface and each ready-made option
        follows with its label and, when it has one, its short description. A
        question that accepts one answer marks the option the owner picked; one
        that accepts several carries a checkbox per option instead, so the two
        are told apart without colour as well, and its free-text form stands
        beside the checkboxes rather than in place of them. Several pending
        questions are one list: the one being answered is first, the count names
        it and how many wait after it, and each of the others is named below.
        """
        surface = self.question
        if not surface:
            return []
        questions = list(surface.get("questions") or [])
        if not questions:
            return []
        labels = self.labels
        current = questions[0]
        multiple = bool(current.get("multiple"))
        options = list(current.get("options") or [])
        lines = plain_lines(QUESTION_LINE + labels["question_title"], width)
        position = int(surface.get("position") or 1)
        total = int(surface.get("total") or len(questions))
        if total > 1:
            lines.extend(
                plain_lines(
                    QUESTION_HINT
                    + labels["question_count"]
                    % (position, total, max(0, total - position)),
                    width,
                )
            )
        lines.extend(plain_lines(QUESTION_PICK + str(current.get("text") or ""), width))
        if multiple:
            lines.extend(
                plain_lines(QUESTION_HINT + labels["question_multiple"], width)
            )
        choice = int(surface.get("choice", -1))
        checked = set(surface.get("checked") or [])
        for position, option in enumerate(options):
            mark = QUESTION_PICK if position == choice else QUESTION_WAIT
            if multiple:
                mark += (
                    QUESTION_CHECKED if position in checked else QUESTION_UNCHECKED
                )
            row = mark + str(option.get("label") or "")
            description = str(option.get("description") or "")
            if description:
                row += QUESTION_DETAIL + description
            lines.extend(plain_lines(row, width))
        typed = str(surface.get("text") or "")
        lines.extend(
            plain_lines(
                QUESTION_HINT
                + labels["question_free"]
                % (typed or labels["question_free_empty"]),
                width,
            )
        )
        if surface.get("required"):
            lines.extend(
                plain_lines(QUESTION_HINT + labels["question_required"], width)
            )
        lines.extend(
            plain_lines(
                QUESTION_HINT
                + labels["question_hint_multiple" if multiple else "question_hint"],
                width,
            )
        )
        for waiting in questions[1:]:
            # Every waiting question keeps its own words, its own ready-made
            # answers and the answer the owner may type instead, so the list
            # never leaves a decision to be guessed from its title alone.
            text = str(waiting.get("text") or "")
            lines.extend(plain_lines(QUESTION_WAIT + text, width))
            several = bool(waiting.get("multiple"))
            for option in waiting.get("options") or []:
                mark = QUESTION_WAIT + (QUESTION_UNCHECKED if several else "")
                row = mark + str(option.get("label") or "")
                description = str(option.get("description") or "")
                if description:
                    row += QUESTION_DETAIL + description
                lines.extend(plain_lines(row, width))
            lines.extend(
                plain_lines(
                    QUESTION_HINT
                    + labels["question_free"] % labels["question_free_empty"],
                    width,
                )
            )
        return self.region_lines(WORK_REGION, lines)

    def suggestion_lines(self, width: int) -> List[str]:
        """The engine's commands offered after a slash, as the screen draws them.

        One row per entry, the one the owner would run marked, so the list
        stands beside the input window and takes no more rows than it has
        entries. A list whose query matches nothing says that instead of
        standing empty, so the owner knows Enter would run nothing.
        """
        surface = self.suggestions
        if not surface:
            return []
        entries = [str(name) for name in (surface.get("entries") or [])]
        chosen = int(surface.get("index") or 0)
        lines: List[str] = []
        if not entries:
            lines.extend(plain_lines(SUGGEST_WAIT + self.labels["suggest_none"], width))
        # The rows are the entries nearest the one the owner would run, so the
        # highlight is never one of the entries the list cannot draw.
        start = max(0, min(chosen, len(entries)) - MAX_SUGGESTION_ROWS + 1)
        for position, name in enumerate(entries[start:start + MAX_SUGGESTION_ROWS]):
            mark = SUGGEST_PICK if start + position == chosen else SUGGEST_WAIT
            lines.extend(plain_lines(mark + name, width))
        return self.region_lines(INPUT_REGION, lines)

    def task_view_lines(
        self, width: int, room: Optional[int] = None
    ) -> List[str]:
        """The structured task list or the selected task's detail, as rows.

        The list shows one compact row per task of the current release, or the
        explicit statement of an empty release and an empty list. The detail
        shows the selected task's name, status and requirements document in
        labelled sections. ``room`` is the number of rows the screen has for
        the view; a long list keeps the selected entry visible and a long
        document scrolls within those rows.
        """
        surface = self.task_view
        if not surface:
            return []
        if surface.get("mode") == "detail":
            return self.task_detail_lines(surface, width, room)
        if surface.get("mode") == "config":
            return self.config_view_lines(surface, width, room)
        return self.task_list_lines(surface, width, room)

    def config_view_lines(
        self, surface: Dict[str, Any], width: int, room: Optional[int]
    ) -> List[str]:
        """The grouped settings panel: every setting with its effective value.

        Each entry carries the rows the session composed for it — its name, the
        value in effect, where that value comes from and what the setting is for
        — under the heading of the scope the engine reports for it. The selected
        entry is marked, the rows follow it when the panel is longer than the
        room it has, and the panel's hint and last answer stand beneath it.
        """
        if room is not None and room <= 0:
            return []
        labels = self.labels
        coloured = self.coloured()
        entries = list(surface.get("entries") or [])
        title = region_styled(
            _title(labels.get("config_panel_title", "settings"), width),
            TASKS_REGION,
            coloured,
        )
        if not entries:
            message = plain_lines(
                labels.get("config_empty", "(no settings)"), width
            )
            lines = [title] + [
                region_styled(row, TASKS_REGION, coloured) for row in message
            ]
            if surface.get("message"):
                lines.extend(
                    plain_lines(str(surface.get("message") or ""), width)
                )
            return self._task_room(lines, room)
        hint_key = (
            "config_panel_edit_hint"
            if surface.get("edit")
            else "config_panel_hint"
        )
        hint = region_styled(
            shorten(labels.get(hint_key, ""), width), TASKS_REGION, coloured
        )
        footer: List[str] = []
        message = str(surface.get("message") or "").strip()
        if message:
            footer.extend(plain_lines(message, width))
        if hint.strip():
            footer.append(hint)
        blocks: List[Tuple[int, List[str]]] = []
        previous_group: Optional[str] = None
        for index, entry in enumerate(entries):
            group = str(entry.get("group") or "")
            rows: List[str] = []
            if group and group != previous_group:
                previous_group = group
                rows.append(
                    region_styled(_title(group, width), TASKS_REGION, coloured)
                )
            picked = index == self._config_index(surface, len(entries))
            rows.extend(
                self._config_entry_rows(entry, picked, width)
            )
            blocks.append((index, rows))
        header = [title] if room is None or room >= 2 else []
        body_budget: Optional[int] = None
        if room is not None:
            kept_footer = list(footer)
            while kept_footer and room - len(header) - len(kept_footer) < 1:
                kept_footer.pop()
            footer = kept_footer
            body_budget = max(1, room - len(header) - len(footer))
            if room <= len(header):
                body_budget = max(0, room - len(header))
        rows_out = self._config_window(
            blocks, self._config_index(surface, len(entries)), body_budget
        )
        lines = header + rows_out + (footer if room is None or len(header) + len(rows_out) + len(footer) <= room else [])
        return lines if room is None else lines[:room]

    @staticmethod
    def _config_index(surface: Dict[str, Any], count: int) -> int:
        index = int(surface.get("index") or 0)
        return max(0, min(count - 1, index))

    def _config_entry_rows(
        self, entry: Dict[str, Any], picked: bool, width: int
    ) -> List[str]:
        """The rows of one setting, the selected one carrying the marker."""
        mark = CONFIG_PICK if picked else CONFIG_WAIT
        indent = " " * cell_width(mark)
        rows: List[str] = []
        lines = [str(line) for line in entry.get("lines") or []]
        if not lines:
            lines = [str(entry.get("key") or "?")]
        first = True
        for line in lines:
            head = mark if first else indent
            first = False
            for row in plain_lines(head + line, width):
                rows.append(
                    styled(row, "1", self.style) if picked and head == mark else row
                )
        return rows

    def _config_window(
        self,
        blocks: Sequence[Tuple[int, List[str]]],
        selected: int,
        budget: Optional[int],
    ) -> List[str]:
        """The rows of the panel that fit, keeping the selected setting whole."""
        if budget is None:
            return [row for _index, rows in blocks for row in rows]
        if budget <= 0:
            return []
        position = 0
        for offset, (index, _rows) in enumerate(blocks):
            if index == selected:
                position = offset
                break
        chosen: List[List[str]] = []
        used = 0
        cursor = position
        while cursor >= 0 and used < budget:
            rows = blocks[cursor][1]
            if used + len(rows) <= budget:
                chosen.insert(0, rows)
                used += len(rows)
                cursor -= 1
            else:
                if not chosen:
                    chosen.insert(0, rows[:budget])
                    used = len(chosen[0])
                break
        cursor = position + 1
        while cursor < len(blocks) and used < budget:
            rows = blocks[cursor][1]
            if used + len(rows) <= budget:
                chosen.append(rows)
                used += len(rows)
                cursor += 1
            elif not chosen:
                chosen.append(rows[:budget])
                used = len(chosen[0])
                cursor += 1
                break
            else:
                break
        return [row for rows in chosen for row in rows]

    def task_list_lines(
        self, surface: Dict[str, Any], width: int, room: Optional[int]
    ) -> List[str]:
        """The current release's tasks as a compact, colour-coded list."""
        if room is not None and room <= 0:
            return []
        labels = self.labels
        coloured = self.coloured()
        entries = list(surface.get("entries") or [])
        title = region_styled(
            _title(labels.get("task_list_title", "tasks"), width),
            TASKS_REGION,
            coloured,
        )
        hint = region_styled(
            shorten(labels.get("task_list_hint", ""), width),
            TASKS_REGION,
            coloured,
        )
        if not entries:
            key = str(surface.get("empty") or "task_list_empty")
            fallback = (
                "there is no current release"
                if key == "task_no_release"
                else "no tasks in the current release"
            )
            message = plain_lines(labels.get(key, fallback), width)
            lines = [title] + [
                region_styled(row, TASKS_REGION, coloured) for row in message
            ]
            return self._task_room(lines, room)
        header = [title] if room is None or room >= 2 else []
        footer = (
            [hint]
            if hint.strip() and (room is None or room - len(header) >= 3)
            else []
        )
        if room is None:
            visible = len(entries)
        else:
            visible = max(1, room - len(header) - len(footer))
        index = int(surface.get("index") or 0)
        index = max(0, min(len(entries) - 1, index))
        start = 0 if index < visible else index - visible + 1
        window = entries[start:start + visible]
        rows = [
            self.task_entry_row(entry, start + offset == index, width)
            for offset, entry in enumerate(window)
        ]
        lines = header + rows + footer
        return self._task_room(lines, room)

    def _task_room(self, lines: List[str], room: Optional[int]) -> List[str]:
        """The rows of the task view that fit ``room``, from its start."""
        if room is None:
            return lines
        return lines[:max(0, room)]

    def task_entry_row(
        self, entry: Dict[str, Any], chosen: bool, width: int
    ) -> str:
        """One compact row of the task list: its name and its status.

        The selected entry is marked, the task being worked on carries a visible
        non-colour marker, and the status wording is kept whole in the colour
        that identifies it. Nothing of the requirements document appears here.
        """
        pick = TASK_PICK if chosen else TASK_WAIT
        active = ""
        if entry.get("active"):
            active = (
                TASK_ACTIVE_MARK
                + " "
                + self.labels.get("task_active", "active")
                + " "
            )
        name = str(entry.get("name") or "?")
        status = str(entry.get("status") or "?")
        prefix = pick + active
        shown_status = shorten(status, max(1, width - cell_width(prefix) - 2))
        room = width - cell_width(prefix) - cell_width(shown_status) - 2
        if room >= 1:
            row = prefix + shorten(name, room) + "  " + shown_status
        else:
            row = shorten(prefix + name + " " + shown_status, width)
        return styled(row, status_colour(str(entry.get("state") or status)), self.style)

    def task_detail_lines(
        self, surface: Dict[str, Any], width: int, room: Optional[int]
    ) -> List[str]:
        """One selected task's detail, in labelled sections, scrolled by the owner."""
        if room is not None and room <= 0:
            return []
        entries = list(surface.get("entries") or [])
        if not entries:
            return []
        labels = self.labels
        coloured = self.coloured()
        index = int(surface.get("index") or 0)
        index = max(0, min(len(entries) - 1, index))
        entry = entries[index]
        name = str(entry.get("name") or "?")
        status = str(entry.get("status") or "?")
        state = str(entry.get("state") or status)
        document = entry.get("document")
        lines: List[str] = [
            region_styled(
                _title(labels.get("task_detail_name", "name"), width),
                TASKS_REGION,
                coloured,
            )
        ]
        lines.extend(plain_lines(name, width) or ["?"])
        lines.append(
            region_styled(
                _title(labels.get("task_detail_status", "status"), width),
                TASKS_REGION,
                coloured,
            )
        )
        for row in plain_lines(status, width) or ["?"]:
            lines.append(styled(row, status_colour(state), self.style))
        hint = labels.get("task_detail_hint", "")
        if hint.strip():
            lines.append(
                region_styled(shorten(hint, width), TASKS_REGION, coloured)
            )
        lines.append(
            region_styled(
                _title(
                    labels.get("task_detail_requirements", "requirements document"),
                    width,
                ),
                TASKS_REGION,
                coloured,
            )
        )
        if document:
            shown = reply_lines(str(document), width, self.style)
            lines.extend(shown or [""])
        else:
            lines.extend(
                plain_lines(
                    labels.get(
                        "task_no_document",
                        "no requirements document is available",
                    ),
                    width,
                )
            )
        if room is None:
            return lines
        scroll = max(0, int(surface.get("detail_scroll") or 0))
        limit = max(0, len(lines) - room)
        shown = min(scroll, limit)
        surface["detail_view_scroll"] = shown
        return lines[shown:shown + room]

    def input_lines(
        self,
        width: int,
        text: str,
        prompt: str,
        caret: int,
        rows: int = MAX_INPUT_ROWS + 2,
    ) -> Tuple[List[str], Tuple[int, int]]:
        """The input window, framed on every side, and where the caret sits in it.

        The window is enclosed by a border on every side: a border above, the
        rows of the message and a border below. It spends ``rows`` rows at most,
        the border included, and shows the rows nearest the caret when the
        message is taller, so the frame always surrounds the text being edited.
        A window too narrow for the prompt gives the prompt way to the message,
        and one too short for the frame keeps as much of the frame as fits.
        ``caret`` is the caret position in the composed text.
        """
        coloured = self.coloured()
        head_width = _input_head(width, prompt)
        room = input_room(width, prompt)
        rows_of_text: List[str] = []
        caret_row = 0
        caret_column = 0
        offset = 0
        row_count = 0
        for line in text.split("\n"):
            pieces = cell_rows(line, room) if room else [(0, "")]
            if room and 0 <= caret - offset <= len(line):
                for index, (start, piece) in enumerate(pieces):
                    if caret < offset + start + len(piece):
                        caret_row = row_count + index
                        caret_column = cell_width(
                            piece[:caret - offset - start]
                        )
                        break
                else:
                    # The caret at the end of the line sits after its last row.
                    caret_row = row_count + len(pieces) - 1
                    caret_column = cell_width(pieces[-1][1])
            rows_of_text.extend(piece for _start, piece in pieces)
            row_count += len(pieces)
            offset += len(line) + 1  # the line break the text carries
        if not rows_of_text:
            rows_of_text = [""]
        budget = max(0, rows)
        visible = max(0, budget - 2)
        window_start = max(0, caret_row - visible + 1)
        window = rows_of_text[window_start:window_start + visible]
        framed: List[str] = []
        if budget:
            framed.append(input_border(INPUT_TOP_LEFT, INPUT_TOP_RIGHT, width))
        for index, row in enumerate(window):
            head = ""
            if head_width:
                head = prompt if index == 0 else " " * head_width
            framed.append(input_row(head + row, width))
        if budget >= 2:
            framed.append(input_border(INPUT_BOTTOM_LEFT, INPUT_BOTTOM_RIGHT, width))
        cursor = (
            1 + caret_row - window_start,
            min(2 + head_width + caret_column, max(0, width - 1)),
        )
        return [region_styled(row, INPUT_REGION, coloured) for row in framed], cursor

    def live_lines(
        self,
        width: int,
        text: str,
        prompt: str,
        caret: int,
        height: Optional[int] = None,
    ) -> Tuple[List[str], Tuple[int, int]]:
        """The state of the work, the section, the input window and the block.

        The state is written into the journal where it changed; composing it
        here gives the whole bottom of the screen at once, for a surface that
        is drawn in one piece rather than written as the session goes. The
        working-state section keeps its place between the state and the input
        window, the question waiting for the owner between the section and the
        window, so what is being answered stands beside the answer being typed,
        and the block keeps its two rows directly below the input window. A
        display of ``height`` rows keeps the input window whole with its block
        under it and the state above it as far as it has room, so the frame
        around the text is never cut in half.
        """
        head = [self.state_title(width)]
        state = self.state_lines(width)
        if len(state) > MAX_STATE_ROWS:
            state = state[-MAX_STATE_ROWS:]
        head.extend(state)
        head.extend(self.running_action_lines(width))
        head.extend(self.section_lines(width))
        head.extend(self.indicator_lines(width))
        head.extend(self.question_lines(width))
        waiting = self.waiting_lines(width)
        block = self.block_lines(width)
        rows = MAX_INPUT_ROWS + 2
        if height is not None:
            rows = min(rows, max(0, height - 1 - BLOCK_ROWS - len(waiting)))
        task_rows: List[str] = []
        if self.task_view:
            # The task list and the task detail keep their own room above the
            # input window, so the rows of a list or a long document scroll
            # inside the screen instead of pushing the input frame away. The
            # block under the window and the window itself keep their room, and
            # the rows of the state above give way to them where the display is
            # too short for both.
            if height is None:
                task_rows = self.task_view_lines(width)
            else:
                room = max(
                    0,
                    height - 1 - BLOCK_ROWS - len(waiting) - INPUT_MIN_ROWS,
                )
                task_rows = self.task_view_lines(width, room)
        head.extend(task_rows)
        suggestions = self.suggestion_lines(width)
        if height is not None and self.task_view:
            # The rows of the state and of the task view keep their place above
            # the input window; the window grows only into the room they leave.
            rows = min(
                rows,
                max(0, height - 1 - BLOCK_ROWS - len(head) - len(waiting)),
            )
        if height is not None:
            # The live part never stands outside the display: the block under
            # the input window keeps its two rows, sent messages still waiting
            # their turn keep their full rows, and the rest of the rows above
            # the input window keep what room they are left.
            room = max(
                0,
                height - 1 - BLOCK_ROWS - len(waiting) - len(task_rows),
            )
            suggestions = suggestions[:room]
        head.extend(suggestions)
        head.extend(waiting)
        input_region, cursor = self.input_lines(width, text, prompt, caret, rows)
        if height is not None:
            # The rows above the input window keep the room the window and the
            # block under it leave, the rows nearest them first, so the screen
            # never draws past the display and nothing of the window is cut.
            keep = max(0, height - 1 - BLOCK_ROWS - len(input_region))
            if len(head) > keep:
                head = head[len(head) - keep:] if keep else []
        lines = head + input_region + block
        return lines, (len(head) + cursor[0], cursor[1])

    def frame(
        self,
        width: int,
        height: int,
        text: str,
        prompt: str,
        caret: int,
    ) -> Tuple[List[str], Tuple[int, int]]:
        """The whole screen at once: the dialog above, the input window below.

        A surface that is drawn in one piece holds the last rows of the
        conversation followed by the state of the work and the input window. The
        caret is given as its row in this view.
        """
        live, cursor = self.live_lines(width, text, prompt, caret, height)
        room = max(0, height - len(live))
        conversation = self.conversation(width, height)
        kept = conversation[-room:] if room else []
        lines = list(kept) + live
        return lines, (len(kept) + cursor[0], cursor[1])


# -- drawing one piece --------------------------------------------------


def _title(text: str, width: int) -> str:
    room = max(0, min(width, 60) - len(text) - 4)
    return "── " + text + " " + "─" * room


def _matched_prefix(row: str, shown: str, at: int = 0) -> Tuple[int, int]:
    """How much of ``row`` the text from ``shown[at]`` already writes, and where it read to.

    A space a wrap drops stands on neither side of the comparison, so the rows
    of the same text laid out at two widths are matched without a character
    counted as written when it is not, and without one being lost.
    """
    index = 0
    while index < len(row) and at < len(shown):
        if row[index] == shown[at]:
            index += 1
            at += 1
        elif row[index] == " ":
            index += 1
        elif shown[at] == " ":
            at += 1
        else:
            break
    return index, at


class LogPainter:
    """The composition written as text, once and in order.

    What is new is written once and in order, so a redirected run reads like
    the screen did: the owner's message, then the answer as it grows, the
    agent's actions with it, then the state. A row of a text that is still
    growing is written where it has reached and continues where it stopped, so
    no row is ever written twice and no character is written over. An action
    whose outcome is not known yet is written once it is known, so a starting
    entry is never shown as its final one. The state of the work is written
    where it changed and is not repeated while it says the same.
    """

    def __init__(
        self,
        write,
        width: int = 80,
        drawn: bool = False,
    ) -> None:
        self.write = write
        self.width = width
        # Whether the surface draws what it writes in place: a row that is
        # still growing then continues where it stopped, instead of being held
        # out of the text and written again from its start.
        self.drawn = drawn
        self.open_text = ""
        self.block = 0
        self.item = 0
        self.lines = 0
        # The row a text is still growing: what of it is written, and what of
        # that stands on the row the surface is writing.
        self.partial = ""
        self.row_text = ""
        self.tail = ""
        self.dialog_shown = False
        self.titled = False
        # The rows of the state as they were last written, and whether the area
        # has a title of its own yet.
        self.work = ""
        self.work_state: List[str] = []
        self.stated = False
        # The question as a captured stream last wrote it: such a surface has
        # no place to draw in, so the question is written where it stands, once
        # per change.
        self.question = ""
        # The task list or detail as a captured stream last wrote it.
        self.task_view = ""
        # The actions taken in as running ones: they are shown in the live area
        # while they run and written into the journal once, when they settle.
        # Nothing reported after them waits behind them.
        self.running: List[Item] = []
        # The text of the turn still being written, the rows the window gives
        # it and the styling it is drawn with, so a window that changed size
        # lays out what is not written yet without writing a row twice.
        self.text = ""
        self.style = markup.RAW
        self.rendered: List[str] = []
        # Whether the text is still arriving, so a border whose block has not
        # closed yet is held back from the rows already written.
        self.arriving = False
        # The height of the window the live part is laid out for, so a diff
        # takes at most one visible page of the main area.
        self.height: Optional[int] = None
        # The rows of the answer still arriving, kept so a line that joins it
        # is the only one rendered again.
        self._live: Optional[_Arriving] = None

    def paint(
        self, composition: "Composition", height: Optional[int] = None
    ) -> None:
        self.height = height
        while self.block < len(composition.blocks):
            block = composition.blocks[self.block]
            if getattr(block, "waiting", False):
                # A sent message waiting its turn is on the screen already and
                # takes its place in the journal when its request starts.
                break
            if block.role == "agent" and block.items and not self.titled:
                self._flush_open()
                self.titled = True
                self.write(_title(composition.labels["answer"], self.width) + "\n")
            elif block.role == "owner" and not self.dialog_shown:
                self._flush_open()
                self.dialog_shown = True
                self.write(_title(composition.labels["dialog"], self.width) + "\n")
            self._block(block, composition)
            if block.role == "agent" and block.state == LIVE:
                break
            self._flush_open()
            self.block += 1
            self.item = 0
            self.lines = 0
            self.partial = ""
            self.titled = False
        self._settle_running(composition)
        self._question(composition)
        self._task_view(composition)
        self._work(composition.work_lines(), composition.state_title(self.width))

    def _task_view(self, composition: "Composition") -> None:
        """Write the task list or its detail once per change on a captured stream."""
        if self.drawn:
            return
        stated = "\n".join(composition.task_view_lines(self.width))
        if stated == self.task_view:
            return
        if stated:
            self._flush_open()
            self.write(stated + "\n")
        self.task_view = stated

    def _question(self, composition: "Composition") -> None:
        """Write the pending question into a surface that has no place to draw it.

        A terminal keeps the question in its live part, where the highlight and
        the checkboxes change without a line being added. A captured stream has
        no such part, so the question is written where it stands and written
        again only when what it holds changed; a question that is no longer
        pending writes nothing more, and the session's own statement of the
        answer taken follows it.
        """
        if self.drawn:
            return
        stated = "\n".join(composition.question_lines(self.width))
        if stated == self.question:
            return
        if stated:
            # The row a text was still growing ends here, so the question is
            # written below it and what continues the text starts under that.
            self._flush_open()
            self.write(stated + "\n")
        self.question = stated

    def _work(self, lines: Sequence[str], title: str) -> None:
        """Write the state of the work where it changed.

        The state is written once, under its own title the first time, so the
        session shows what it is doing beside the conversation. Every row is
        already drawn in the colour of its region — the project beside the
        current work — so the areas stay apart however often the state changes.
        Only the rows that changed or appeared are written: a row that already
        says what it says — the project, the release — is not repeated while
        only another row changed, and a state that says what the one already
        written says adds nothing, so an idle session writes nothing at all; a
        state that changed while a row was still being written is stated once
        that row has ended.
        """
        if self.row_text:
            return
        stated = list(lines)
        if stated == self.work_state:
            return
        if not self.drawn:
            # A captured stream is written as text, once per change, exactly as
            # it was before: its state is not redrawn in place.
            self.work_state = stated
            self.work = "\n".join(stated)
            if not self.stated:
                self.stated = True
                self.write(title + "\n")
            if stated:
                self.write(self.work + "\n")
            return
        previous = self.work_state
        shared = 0
        while (
            shared < len(previous)
            and shared < len(stated)
            and previous[shared] == stated[shared]
        ):
            shared += 1
        # Rows the state still ends with are kept rather than written again
        # under the new one, so a state that has not changed is never repeated.
        tail = 0
        while (
            shared
            and tail < len(previous) - shared
            and tail < len(stated) - shared
            and previous[len(previous) - 1 - tail]
            == stated[len(stated) - 1 - tail]
        ):
            tail += 1
        fresh = stated[shared:len(stated) - tail] if tail else stated[shared:]
        self.work_state = stated
        self.work = "\n".join(stated)
        if not self.stated:
            self.stated = True
            self.write(title + "\n")
        if fresh:
            self.write("\n".join(fresh) + "\n")

    def open_row(self) -> str:
        """The row the session is still writing, as the surface holds it, or ``""``."""
        return self.row_text

    def close_row(self) -> None:
        """End the row the session is still writing, where it has reached."""
        self._end_row()

    def resize(self, width: int) -> None:
        """Lay the surface out for a window that is ``width`` cells wide.

        The rows already written belong to the terminal, which lays what it
        holds out again for the width it now has; none of them is written a
        second time. The row still growing ends where it reached, and the text
        that is not written yet continues on the rows the new width gives it,
        so a resize neither takes away text nor shows a part of it twice.
        """
        if width == self.width:
            return
        growing = bool(self.row_text)
        shown = self._shown()
        self.close_row()
        self.width = width
        self._live = None
        if not self.rendered:
            return
        rows = (
            arriving_lines(self.text, width, self.style)
            if self.arriving
            else reply_lines(self.text, width, self.style)
        )
        kept, at, partial = 0, 0, ""
        for index, row in enumerate(rows):
            shared, at = _matched_prefix(row, shown, at)
            if shared < len(row) or (growing and index == len(rows) - 1):
                # The row the turn is still growing keeps what it already
                # shows; what comes next continues after it.
                partial = row[:shared]
                break
            kept += 1
        self.rendered = rows
        self.lines = kept
        self.partial = partial

    def _shown(self) -> str:
        """The text of the turn already written on the surface."""
        if not self.lines and not self.row_text:
            return ""
        return "".join(self.rendered[: self.lines]) + (
            self.partial if self.row_text else ""
        )

    def _flush_open(self) -> None:
        """End the line held out or still growing, so what comes next is below it.

        Only a text that is still growing leaves a line open in either way: a
        surface that captures text holds the line out of the written text, and
        a surface that draws in place has written it where it stands.
        """
        if self.open_text:
            self.write(self.open_text + "\n")
            self.open_text = ""
        self._end_row()

    def _end_row(self) -> None:
        """End the row standing without its end; what comes next starts below it."""
        if self.row_text:
            self.write("\n")
            self.row_text = ""

    def _write_action(self, composition: "Composition", item: Item) -> None:
        """Write one settled action into the journal, as it ended."""
        if self.tail:
            self.write("\n")
            self.tail = ""
        self._flush_open()
        for line in composition.item_lines(item, self.width, self.height):
            self.write(line + "\n")

    def _settle_running(self, composition: "Composition") -> None:
        """Write the actions that ended, once, as soon as they settle.

        An action is shown in the live area while it runs and enters the
        journal when it settles, as the single entry of its finished outcome or
        its failure with the result or the reason; an action whose outcome is
        not reported yet stays in the live area and delays nothing reported
        after it. A settled action reaches the journal at the moment it
        settles, at its end, so no row already written changes afterwards and
        nothing is appended into the shown history later.
        """
        if not self.running:
            return
        for item in list(self.running):
            if item.data.get("outcome") == ACTION_STARTED:
                continue
            self.running.remove(item)
            if self.drawn:
                composition.close_text()
            self._end_open_row()
            self._write_action(composition, item)

    def _end_open_row(self) -> None:
        """End the row still being written here, counting it as settled."""
        if self.open_text:
            self.write(self.open_text + "\n")
            self.open_text = ""
        if self.row_text:
            self.write("\n")
            self.row_text = ""
            self.partial = ""
            self.lines = max(self.lines, len(self.rendered))
        if self.tail:
            self.write("\n")
            self.tail = ""
            self.lines += 1

    def flush_running(self, composition: "Composition") -> None:
        """Write every action the journal has not written yet, as it stands."""
        for item in list(self.running):
            self.running.remove(item)
            self._write_action(composition, item)

    def _block(self, block: Block, composition: "Composition") -> None:
        if block.role == "owner":
            if self.item:
                return
            self.item = 1
            for line in composition.owner_lines(block, self.width):
                self.write(line + "\n")
            return
        while self.item < len(block.items):
            item = block.items[self.item]
            if item.kind == ACTION and item.data.get("outcome") == ACTION_STARTED:
                # A running action is shown in the live area; it enters the
                # journal once, when its outcome is known, and nothing reported
                # after it waits behind it.
                if item not in self.running:
                    self.running.append(item)
                self.item += 1
                continue
            live = (
                block.state == LIVE
                and self.item == len(block.items) - 1
                and item.kind == TEXT
                and not item.data.get("closed")
            )
            if item.kind == TEXT:
                self._text(item.data.get("text", ""), live, composition.style)
                if live:
                    return
            else:
                if self.tail:
                    self.write("\n")
                    self.tail = ""
                self._flush_open()
                for line in composition.item_lines(item, self.width, self.height):
                    self.write(line + "\n")
            self.item += 1
            self.lines = 0
            self.partial = ""

    def _text(self, text: str, live: bool, style: str) -> None:
        """Write the rows of a text, its last row continuing where it stopped.

        The rows a text has settled are written once and stay as they were
        written. A surface that captures text writes the row still growing as
        far as it stands and completes it on the next step; a surface that
        draws in place continues that row instead, so no row is written twice.
        """
        if self.drawn:
            self._rows(text, live, style)
            return
        rendered = (
            arriving_lines(text, self.width, style)
            if live
            else reply_lines(text, self.width, style)
        )
        settled = rendered[:-1] if live else rendered
        if self.lines < len(settled):
            if self.tail:
                if settled[self.lines] == self.tail:
                    # The open last line has just become a settled one.
                    self.lines += 1
                self.write("\n")
                self.tail = ""
            while self.lines < len(settled):
                self.write(settled[self.lines] + "\n")
                self.lines += 1
        if live:
            shown = rendered[-1] if rendered else ""
            if shown:
                if self.tail and shown.startswith(self.tail):
                    self.write(shown[len(self.tail):])
                elif self.tail:
                    self.write("\n" + shown)
                else:
                    self.write(shown)
                self.tail = shown
            return
        if self.tail:
            self.write("\n")
            self.tail = ""

    def _rows(self, text: str, live: bool, style: str) -> None:
        """Write the rows a text has settled and the row still being written.

        A row the text has moved past is written once and stays as it was
        written. The row of the line still being written is continued where it
        stopped, so the newest words read as they arrive; a line that has ended
        is written once the text has moved past it, because what ended may yet
        turn out to be part of a construct that is drawn as a whole.
        """
        if self.drawn and live:
            if self._live is None:
                self._live = _Arriving()
            rendered = self._live.rows_for(text, self.width, style)
        else:
            if not live:
                self._live = None
            rendered = (
                arriving_lines(text, self.width, style)
                if live
                else reply_lines(text, self.width, style)
            )
        self.text = text
        self.style = style
        self.arriving = live
        self.rendered = rendered
        # Only a row the text is still writing may yet grow; a text that ends
        # its line has every row complete, so its last row is written where it
        # stands instead of being held behind the entries that follow it.
        growing = live and bool(rendered) and not text.endswith("\n")
        finished = rendered[:-1] if growing else rendered
        while self.lines < len(finished):
            self._finish_row(finished[self.lines])
        if growing:
            self._grow_row(rendered[-1])

    def _write_text(self, text: str) -> None:
        """Write text on the row being written, which stays open."""
        if text:
            self.write(text)
            self.row_text += text

    def _finish_row(self, row: str) -> None:
        """Write the rest of a row that has settled, then move below it."""
        rest, beyond = self._beyond(row)
        self.write(rest + "\n")
        self.row_text = ""
        self.partial = beyond
        self.lines += 1

    def _grow_row(self, row: str) -> None:
        """Write what a growing row has of settled, continuing the row in place."""
        rest, beyond = self._beyond(row)
        self._write_text(rest)
        self.partial = beyond or row

    def _beyond(self, row: str) -> Tuple[str, str]:
        """What of ``row`` is not written yet, and what is written past its end.

        A row that grows after a wrap may end before what was already written,
        or start after it; both follow from the characters both share. Only the
        space a wrap dropped is allowed to differ, and it is not written twice.
        """
        written = self.partial
        while written.startswith(" ") and not row.startswith(" "):
            written = written[1:]
        shared = 0
        while (
            shared < len(written)
            and shared < len(row)
            and written[shared] == row[shared]
        ):
            shared += 1
        if shared == len(row):
            return "", written[shared:]
        return row[shared:], ""


# The escapes the screen is drawn with. The cursor moves inside the line being
# written and nothing above that line is touched, so the terminal keeps its own
# scrollback, its own selection and its own clipboard.
UP_ROW = "\x1b[%dA"
DOWN_ROW = "\x1b[%dB"
FORWARD = "\x1b[%dC"
START_OF_ROW = "\r"
ERASE_BELOW = "\x1b[J"
ERASE_ROW = "\x1b[K"
NEXT_ROW = "\r\n"
HOME_AND_CLEAR = "\x1b[H\x1b[2J"

# The styling a written piece carries, which takes no cells of its own.
STYLE = re.compile(r"\x1b\[[0-9;]*m")


def visible_width(text: str) -> int:
    """The cells ``text`` takes on the terminal, the styling around it not counted."""
    return cell_width(STYLE.sub("", text))


class ScreenPainter:
    """The session drawn on a terminal: a journal above, the live part below.

    Everything the session has to say — the turns of the conversation, the
    agent's answers as they arrive and the state of the work — is written once,
    in the order it happened, so the terminal's own scrollback keeps it, its own
    pointer selects it and its own clipboard copies it. The only parts drawn
    again in place are the working-state section, the question waiting for the
    owner, the framed input window under them and the two-row block directly
    below it, and they are drawn again only when what they hold changed: an idle
    session, a scrolled or selected screen and a window that kept its size write
    nothing at all. A change that stays inside the working-state section or the
    block is drawn in those rows, with nothing above or between them written, so
    a selection outside them and the text being typed are untouched.
    A window that changed size lays the whole of them out again for the size it
    now has, from their first row down to the bottom of the screen, so no row of
    the previous layout stays on the screen.
    """

    def __init__(
        self,
        write,
        width: int = 80,
        identity: Sequence[str] = (),
        history: Optional[int] = None,
    ) -> None:
        self.write = write
        self.journal = LogPainter(self._collect, width, drawn=True)
        # The journal text being prepared: rendering grows with what is new in
        # the conversation, so it happens beside the live part and outside the
        # lock the input line is drawn under.
        self._staged: List[str] = []
        self.journal_lock = threading.Lock()
        self.paint_lock = threading.Lock()
        self.journal_revision: Optional[int] = None
        # The startup identity block, written once above everything else the
        # session has to say and never written again.
        self.identity = list(identity)
        self.identity_written = False
        # How many leading blocks of the composition are the history the
        # session restored from an earlier run, or ``None`` when there is none
        # to bound. The first screen shows a bounded recent part of it, the rest
        # above the identity in the terminal's own scrollback.
        self.history = history
        self.started = False
        # The section and the input line as they stand on the screen, and the
        # caret inside them.
        self.region: List[str] = []
        self.caret = (0, 0)
        # The size the live part was laid out for, so a window that changed
        # size is laid out again instead of being left as it was.
        self.size: Optional[Tuple[int, int]] = None
        # The blank rows the opening screen leaves under the live part, so the
        # state that lands as the session opens fills them without scrolling
        # the identity off the top of the screen.
        self.startup_tail = 0
        # How many journal rows were written and how tall the live part stands,
        # so once the content fills the window the live part stays anchored at
        # its bottom instead of leaving blank rows under it when it gets
        # shorter.
        self.journal_rows = 0
        self.live_rows = 0

    def _collect(self, text: str) -> None:
        self._staged.append(text)

    def _history_lines(
        self,
        composition: "Composition",
        count: int,
        width: int,
        height: Optional[int] = None,
    ) -> Tuple[List[str], bool]:
        """The restored history as the journal would write it, and whether it
        opened the dialog."""
        historical = Composition(composition.labels, composition.style)
        historical.blocks = list(composition.blocks[:count])
        chunks: List[str] = []
        painter = LogPainter(chunks.append, width, drawn=True)
        painter.paint(historical, height)
        painter.flush_running(historical)
        return "".join(chunks).splitlines(), painter.dialog_shown

    @staticmethod
    def _display_rows(lines: Sequence[str], width: int) -> List[int]:
        """How many terminal rows each already-styled line takes at ``width``."""
        return [
            len(cell_rows(STYLE.sub("", line), width))
            for line in lines
        ]

    def _follow_rows(
        self,
        composition: "Composition",
        count: int,
        width: int,
        dialog: bool,
        height: Optional[int] = None,
    ) -> int:
        """How many rows the journal writes here after the restored history."""
        tail = Composition(composition.labels, composition.style)
        tail.blocks = list(composition.blocks[count:])
        tail.work = list(composition.work)
        tail.project_state = list(composition.project_state)
        chunks: List[str] = []
        painter = LogPainter(chunks.append, width, drawn=True)
        painter.dialog_shown = dialog
        painter.paint(tail, height)
        painter.flush_running(tail)
        lines = "".join(chunks).splitlines()
        return sum(self._display_rows(lines, width))

    @staticmethod
    def _lines_text(lines: Sequence[str]) -> str:
        return "".join(line + "\n" for line in lines)

    def _begin(
        self,
        composition: "Composition",
        width: int,
        height: int,
        region: Sequence[str],
    ) -> str:
        """What is written above the journal on the first drawing of a session.

        The identity opens the session. When the restored history would fill
        more of the window than the identity, the working state and the live
        region leave, the older part is written above the identity, where the
        terminal's own scrollback keeps it, and only a bounded recent part is
        written below it. A restored history that fits is left whole.
        """
        identity = ""
        if self.identity and not self.identity_written:
            self.identity_written = True
            identity = "\n".join(self.identity) + "\n"
        count = min(self.history or 0, len(composition.blocks))
        if count <= 0:
            return identity
        history, dialog = self._history_lines(composition, count, width, height)
        if not history:
            return identity
        follow = self._follow_rows(composition, count, width, dialog, height)
        room = height - len(self.identity) - follow - len(region)
        rows = self._display_rows(history, width)
        # The state the session reads as it opens and the rows of its section
        # land just after the opening screen; when the state is not yet part of
        # the journal, the history leaves them their room so the identity stays
        # the first row of the screen.
        opening = 0 if follow else min(OPENING_STATE_ROWS, max(0, room - 3))
        if sum(rows) + opening <= room:
            # The whole restored history fits the screen beside the identity,
            # the state and the live region: the opening screen is unchanged.
            return identity
        # The spare rows give way before the newest turn does: a window that
        # has room for only a couple of rows of history keeps them.
        spare = min(STARTUP_SPARE_ROWS, max(0, room - 3))
        allowed = max(0, room - spare)
        recent_count = 0
        used = 0
        for line_rows in reversed(rows):
            if used + line_rows > allowed:
                break
            used += line_rows
            recent_count += 1
        older = history[: len(history) - recent_count]
        recent = history[len(history) - recent_count:] if recent_count else []
        self.journal.block = count
        self.journal.item = 0
        self.journal.lines = 0
        self.journal.partial = ""
        self.journal.tail = ""
        self.journal.open_text = ""
        self.journal.row_text = ""
        self.journal.dialog_shown = dialog
        self.journal.titled = False
        # The identity opens the visible screen and the newer entries follow it.
        # The rows the bound does not fill stay blank under the live part, so
        # the state the session reads as it opens lands there without scrolling
        # the identity off the screen and no older entry shows on it. The older
        # part is pushed into the terminal's own scrollback before the visible
        # screen is cleared and returned to its top, so it stays reachable while
        # the screen opens with the identity as its first row.
        self.startup_tail = max(
            0,
            height
            - len(self.identity)
            - used
            - follow
            - len(region),
        )
        posted = ""
        if older:
            posted = (
                self._lines_text(older)
                + "\n" * (max(1, height) + 1)
                + HOME_AND_CLEAR
            )
        return posted + identity + self._lines_text(recent)

    def paint(
        self,
        composition: "Composition",
        width: int,
        height: int,
        text: str,
        prompt: str,
        caret: int,
        echo: bool = False,
        input_state: Optional[Callable[[], Tuple[str, str, int]]] = None,
    ) -> None:
        """Write what is new, then draw the live part if it changed or the window did.

        An echo paint only draws the live part: the input line, the indicator
        and the section are laid out and changed without rendering the journal
        or waiting for a render already under way. A full paint renders the
        journal beside the live part and writes the two together, so a long
        transcript never holds the lock the input line is drawn under.
        """
        width = max(1, width)
        if (
            echo
            and self.started
            and self.size == (width, height)
            and self.journal.width == width
        ):
            self._paint_echo(
                composition, width, height, text, prompt, caret, input_state
            )
        else:
            self._paint_full(
                composition, width, height, text, prompt, caret, input_state
            )

    def _build_region(
        self,
        composition: "Composition",
        width: int,
        height: int,
        text: str,
        prompt: str,
        caret: int,
    ) -> Tuple[List[str], Tuple[int, int], int]:
        """The live part as it stands, the caret inside it and the work rows.

        The block keeps its two rows directly below the input window, so the
        frame around the text keeps room for them on every drawing.
        """
        limit = max(0, height - 1 - BLOCK_ROWS)
        waiting = composition.waiting_lines(width)
        # The messages still waiting their turn keep the rows the display
        # leaves above the input window and the block under it, the newest
        # rows nearest the window first, so a long message or several of them
        # never push the window or the block off the screen.
        waiting_room = max(0, limit - INPUT_MIN_ROWS)
        if len(waiting) > waiting_room:
            waiting = waiting[len(waiting) - waiting_room:] if waiting_room else []
        room = max(0, limit - INPUT_MIN_ROWS - len(waiting))
        running = composition.running_action_lines(width, room)
        section = composition.section_lines(width)
        indicator = composition.indicator_lines(width)
        question = composition.question_lines(width)
        suggestions = composition.suggestion_lines(width)
        # The input window is drawn whole; the running actions, the section,
        # the in-flight indicator, the question, the tasks and the commands
        # offered after a slash keep the rows the display has left above it,
        # so the frame around the text is never cut. The messages the owner
        # sent and whose requests have not started yet keep their full rows
        # too: they are never shortened or pushed away while the screen redraws
        # around them. The running actions come first: what is running stays
        # on the screen for as long as it runs, drawn in place as it moves.
        # The question comes before the indicator and the section: it is what
        # the keyboard is acting on, the indicator persists for the whole
        # request and the commands offered stand nearest the input window they
        # belong to. The state of the work is written into the journal where
        # it changed and never drawn again beside itself, so a row of it that
        # already says what it says is not written a second time.
        if len(running) > room:
            running = running[:room]
        room = max(0, room - len(running))
        if len(question) > room:
            question = question[:room]
        if len(indicator) > max(0, room - len(question)):
            indicator = indicator[:max(0, room - len(question))]
        if len(section) > max(0, room - len(question) - len(indicator)):
            section = section[:max(0, room - len(question) - len(indicator))]
        task_room = max(0, room - len(question) - len(indicator) - len(section))
        task_view = composition.task_view_lines(width, task_room)
        rest = max(0, task_room - len(task_view))
        if len(suggestions) > rest:
            suggestions = suggestions[:rest]
        rows = max(
            0,
            min(
                MAX_INPUT_ROWS + 2,
                limit
                - len(running)
                - len(section)
                - len(indicator)
                - len(question)
                - len(waiting)
                - len(task_view)
                - len(suggestions),
            ),
        )
        region, place = composition.input_lines(width, text, prompt, caret, rows)
        last = len(running) + len(section) + len(indicator)
        region = (
            running
            + section
            + indicator
            + question
            + waiting
            + task_view
            + suggestions
            + region
            + composition.block_lines(width)
        )
        place = (
            len(running)
            + len(section)
            + len(indicator)
            + len(question)
            + len(waiting)
            + len(task_view)
            + len(suggestions)
            + place[0],
            place[1],
        )
        return region, place, last

    def _anchored_region(
        self,
        region: List[str],
        place: Tuple[int, int],
        last: int,
        resized: bool,
        height: int,
        pending_rows: int,
    ) -> Tuple[List[str], Tuple[int, int], int]:
        """Keep the live part's bottom at the window's bottom once it is full.

        A live part that gets shorter while the content already fills the
        window would otherwise leave blank rows under it, so the input window
        would no longer stand at the bottom and a scrolled view would show it
        before the view reached the live part. The rows it gives up stay above
        it, where the next journal rows take their place, so the bottom stays
        where it was.
        """
        self.journal_rows += max(0, pending_rows)
        if resized:
            self.live_rows = len(region)
            return region, place, last
        if self.journal_rows + len(region) >= height:
            # New journal rows take the rows the live part gave up, so the
            # reserved rows above it shrink as those rows fill them.
            target = max(len(region), self.live_rows - max(0, pending_rows))
            pad = target - len(region)
            if pad:
                region = [""] * pad + list(region)
                place = (place[0] + pad, place[1])
                last += pad
        self.live_rows = len(region)
        return region, place, last

    def _paint_echo(
        self,
        composition: "Composition",
        width: int,
        height: int,
        text: str,
        prompt: str,
        caret: int,
        input_state: Optional[Callable[[], Tuple[str, str, int]]],
    ) -> None:
        """Draw the live part only, for a keystroke or another small change."""
        with self.paint_lock:
            if input_state is not None:
                text, prompt, caret = input_state()
            region, place, last = self._build_region(
                composition, width, height, text, prompt, caret
            )
            region, place, last = self._anchored_region(
                region, place, last, self.size != (width, height), height, 0
            )
            if region == self.region and place == self.caret:
                return
            if 0 <= place[0] < len(region):
                span = self.changed_work_rows(region, last)
                if span is not None:
                    self.redraw_work(span, region, place)
                    return
            self.draw("", "", region, place, False)

    def _paint_full(
        self,
        composition: "Composition",
        width: int,
        height: int,
        text: str,
        prompt: str,
        caret: int,
        input_state: Optional[Callable[[], Tuple[str, str, int]]],
    ) -> None:
        """Render what the journal grew, then write it with the live part."""
        with self.journal_lock:
            staged: List[str] = []
            self._staged = staged
            width_changed = width != self.journal.width
            if width_changed:
                # The rows were written at another width: what is not written
                # yet continues at the new width instead of being written twice,
                # and the row still growing ends where it stopped.
                self.journal.resize(width)
            open_row = self.journal.open_row()
            revision = composition.journal_revision
            dirty = (
                not self.started
                or width_changed
                or revision != self.journal_revision
            )
            preface = ""
            if not self.started:
                region0, _place0, _last0 = self._build_region(
                    composition, width, height, text, prompt, caret
                )
                # The identity opens the journal: it is written once, in the
                # same order as the rest, so the terminal's own scrollback keeps
                # it and its own pointer selects it. The restored history is
                # bounded here against the window the session opened on.
                preface = self._begin(composition, width, height, region0)
            if dirty:
                self.journal.paint(composition, height)
                self.journal_revision = revision
            pending = preface + "".join(staged)
            pending_rows = pending.count("\n")
            with self.paint_lock:
                if input_state is not None:
                    text, prompt, caret = input_state()
                resized = self.size != (width, height)
                self.size = (width, height)
                region, place, last = self._build_region(
                    composition, width, height, text, prompt, caret
                )
                region, place, last = self._anchored_region(
                    region, place, last, resized, height, pending_rows
                )
                if not self.started:
                    self.started = True
                if (
                    not pending
                    and not resized
                    and region == self.region
                    and place == self.caret
                ):
                    # Nothing arrived, the window kept its size and the live
                    # part holds what it held: the screen stays as it is, with
                    # a selection on it untouched.
                    return
                if (
                    not pending
                    and not resized
                    and 0 <= place[0] < len(region)
                ):
                    # Only the work area says something else: it is drawn again
                    # in its own rows, so no row outside it is written at all.
                    span = self.changed_work_rows(region, last)
                    if span is not None:
                        self.redraw_work(span, region, place)
                        return
                tail = self.startup_tail
                self.startup_tail = 0
                self.draw(
                    open_row if pending else "",
                    pending,
                    region,
                    place,
                    resized,
                    tail,
                )

    def changed_work_rows(
        self, region: List[str], last: int
    ) -> Optional[List[Tuple[int, int]]]:
        """The row spans the work area and the block changed, or ``None``.

        The work area is the rows before ``last`` and the block is the rows the
        live part keeps under the input window. Either can be drawn again by
        itself when the live part keeps its rows and only rows of those parts
        differ: they then change in place while every row outside them — the
        dialogue, the window with the text being typed and the caret in it —
        stays untouched.
        """
        if not self.region or len(region) != len(self.region):
            return None
        if not (0 <= self.caret[0] < len(region)):
            return None
        block_start = max(last, len(region) - BLOCK_ROWS)
        changed = [
            index
            for index in range(len(region))
            if region[index] != self.region[index]
        ]
        if not changed:
            return None
        spans: List[Tuple[int, int]] = []
        for index in changed:
            if not (index < last or index >= block_start):
                return None
            if spans and index == spans[-1][1]:
                spans[-1] = (spans[-1][0], index + 1)
            else:
                spans.append((index, index + 1))
        return spans

    def redraw_work(
        self,
        spans: Sequence[Tuple[int, int]],
        region: List[str],
        caret: Tuple[int, int],
    ) -> None:
        """Draw the changed rows of the work area and the block where they stand.

        The cursor goes to each row that changed, the row is written and cleared
        to its end, and the cursor is put back where the owner is typing. No
        other row is written, nothing is erased below them and the screen does
        not scroll, so text outside those rows — and a selection made over it —
        stays as it was, while a copy of those rows is what stands there now.
        """
        out: List[str] = []
        row = self.caret[0]
        for start, end in spans:
            for index in range(start, end):
                if index < row:
                    out.append(UP_ROW % (row - index))
                elif index > row:
                    out.append(DOWN_ROW % (index - row))
                out.append(START_OF_ROW)
                out.append(region[index])
                # The row may be shorter than the one it replaces: its old end
                # is cleared with it rather than left beside the new text.
                out.append(ERASE_ROW)
                row = index
        if row > caret[0]:
            out.append(UP_ROW % (row - caret[0]))
        elif row < caret[0]:
            out.append(DOWN_ROW % (caret[0] - row))
        out.append(START_OF_ROW)
        if caret[1] > 0:
            out.append(FORWARD % caret[1])
        self.region = list(region)
        self.caret = caret
        self.write("".join(out))

    def draw(
        self,
        open_row: str,
        pending: str,
        region: List[str],
        caret: Tuple[int, int],
        resized: bool = False,
        tail: int = 0,
    ) -> None:
        """Write what is new above, then draw the live part under it.

        What the journal grew is written where the session stopped writing, and
        only the rows of the section and the framed input window are written
        again, from the row the first of them starts on. Every row the session
        has finished keeps its content, so a selection made over it stays while
        the pointer moves and after it is released, and the terminal's own copy
        of the text is never destroyed. A window that changed size is laid out
        again in full: the whole live part is drawn from its own first row and
        everything below it is cleared, so no row of the previous layout stays
        on the screen.
        """
        out: List[str] = []
        if pending:
            if not self.region:
                # The first drawing of the session starts where the cursor is.
                out.append(START_OF_ROW)
                out.append(pending.replace("\n", NEXT_ROW))
                if not pending.endswith("\n"):
                    out.append(NEXT_ROW)
            elif open_row:
                # The row the journal is still growing takes what continues it.
                out.append(UP_ROW % (self.caret[0] + 1))
                out.append(START_OF_ROW)
                width = visible_width(open_row)
                if width < self.journal.width:
                    if width:
                        out.append(FORWARD % width)
                    head, end, rest = pending.partition("\n")
                else:
                    # The row filled its line: what continues it starts below.
                    head, end, rest = "", "\n", pending
                out.append(head)
                if end:
                    # The row ends here; everything below is written afresh.
                    out.append(NEXT_ROW + START_OF_ROW + ERASE_BELOW)
                    out.append(rest.replace("\n", NEXT_ROW))
                if not pending.endswith("\n"):
                    # The input line never starts on the row the journal is on.
                    out.append(NEXT_ROW)
                out.append(START_OF_ROW + ERASE_BELOW)
            else:
                # The journal is written where the input line stood.
                if self.caret[0]:
                    out.append(UP_ROW % self.caret[0])
                out.append(START_OF_ROW + ERASE_BELOW)
                # A line break in the journal returns to the start of the next
                # row, which a terminal in raw mode does not do for a newline.
                out.append(pending.replace("\n", NEXT_ROW))
                if not pending.endswith("\n"):
                    out.append(NEXT_ROW)
                out.append(START_OF_ROW + ERASE_BELOW)
            start = 0
        else:
            # Only the input line changed: keep the rows of it that did not.
            start = 0
            if self.region and resized:
                # The window changed size: every row of the live part is drawn
                # again from its own first row, so a row laid out for the old
                # size is not kept beside the rows of the new one.
                if self.caret[0]:
                    out.append(UP_ROW % self.caret[0])
            elif self.region:
                while (
                    start < len(self.region)
                    and start < len(region)
                    and self.region[start] == region[start]
                ):
                    start += 1
                if start > self.caret[0]:
                    # The caret sits above the rows that changed: draw them all
                    # from the top of the input line instead.
                    start = 0
                up = self.caret[0] - start
                if up > 0:
                    out.append(UP_ROW % up)
            out.append(START_OF_ROW + ERASE_BELOW)
        for index in range(start, len(region)):
            if index > start:
                out.append(NEXT_ROW)
            out.append(region[index])
        if tail > 0:
            # The reserved rows stay blank under the live part, so the state
            # that lands as the session opens takes them without scrolling the
            # identity off the top of the screen.
            out.append(NEXT_ROW * tail)
        back = len(region) - 1 - caret[0] + max(0, tail)
        if back > 0:
            out.append(UP_ROW % back)
        out.append(START_OF_ROW)
        if caret[1] > 0:
            out.append(FORWARD % caret[1])
        self.region = region
        self.caret = caret
        self.write("".join(out))
