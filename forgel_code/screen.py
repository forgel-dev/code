"""The composed screen of the session and the model behind it.

The screen is one composition of four regions: the dialog history, the current
answer, the work state and the input line. The model holds the content of each
region and the composition draws them without one overwriting another: the
answer grows while the owner types, the state is redrawn in place and the input
line stays at the bottom, reachable and legible. Moving through the dialog
shifts the conversation window and returning to the live tail shows the newest
content again. An agent's answer is drawn from the text it was written as, so the
same answer reads the same way while it arrives, in scrollback and after the
conversation is restored.
"""

from __future__ import annotations

import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import markup

# The kinds of content the session shows.
TEXT = "text"
NOTICE = "notice"
ACTION = "action"
PROPOSAL = "proposal"

# How the regions are laid out at most.
MAX_INPUT_ROWS = 6
MAX_STATE_ROWS = 8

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

# The markers a line of a proposal carries, so added and removed content stay
# distinguishable in a terminal that shows no colour at all.
DIFF_ADDED = "+"
DIFF_REMOVED = "-"

# How many rows of one file's diff are shown before the rest is stated.
PROPOSAL_PREVIEW_ROWS = 8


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


def _cell_pieces(line: str, room: int) -> List[Tuple[int, str]]:
    """Split one line into rows of at most ``room`` cells, keeping characters whole."""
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
    return [piece for _start, piece in _cell_pieces(line, max(1, width))]


def plain_lines(text: str, width: int) -> List[str]:
    """Text as display rows: its own line breaks kept, each line wrapped."""
    out: List[str] = []
    for line in text.split("\n"):
        out.extend(wrap_line(line, width))
    return out


def shorten(text: str, room: int) -> str:
    """Text cut to ``room`` cells, marked with an ellipsis when it was cut.

    A compact entry keeps what it shows inside its own line; the text it did
    not show is kept whole in the entry, so shortening loses nothing.
    """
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


class Block:
    """One turn of the dialog: the owner's message or the agent's answer."""

    def __init__(
        self,
        role: str,
        text: str = "",
        items: Optional[List[Item]] = None,
        state: str = LIVE,
    ) -> None:
        self.role = role
        self.text = text
        self.items: List[Item] = list(items or [])
        self.state = state


class Composition:
    """What the four regions show, independent of how they are drawn."""

    def __init__(
        self, labels: Dict[str, str], style: str = markup.RAW
    ) -> None:
        self.labels = labels
        # How the agent's replies are presented: as they were written, or read
        # as their constructs, which the surface the owner reads decides.
        self.style = style
        self.blocks: List[Block] = []
        self.work: List[str] = []
        # How many conversation lines the owner has moved back from the tail.
        self.scroll = 0
        # The first conversation line the owner moved back to, kept in place
        # while content arrives at the tail.
        self.pinned: Optional[int] = None
        # Whether the entries of the actions show their whole target and result.
        self.action_details = False
        # Whether a proposal shows every line of its diff instead of a preview.
        self.diff_details = False
        self.revision = 0
        # How many lines the conversation took when it was last drawn.
        self.last_total = 0

    # -- content --------------------------------------------------------

    def touch(self) -> None:
        self.revision += 1

    def add_owner(self, text: str) -> Block:
        block = Block("owner", text=text)
        self.blocks.append(block)
        self.touch()
        return block

    def add_answer(self, state: str = LIVE) -> Block:
        block = Block("agent", state=state)
        self.blocks.append(block)
        self.touch()
        return block

    def live(self) -> Optional[Block]:
        """The answer the agent is composing, if one is."""
        if self.blocks and self.blocks[-1].role == "agent" and self.blocks[-1].state == LIVE:
            return self.blocks[-1]
        return None

    def answer_before(self) -> Optional[Block]:
        """The current answer: live, or the one that has just been completed."""
        if not self.blocks:
            return None
        block = self.blocks[-1]
        return block if block.role == "agent" else None

    def add(self, item: Item) -> Item:
        block = self.live()
        if block is None:
            block = self.add_answer()
        block.items.append(item)
        self.touch()
        return item

    def append_text(self, delta: str) -> None:
        block = self.live()
        if block is None:
            block = self.add_answer()
        if block.items and block.items[-1].kind == TEXT:
            block.items[-1].data["text"] = block.items[-1].data.get("text", "") + delta
        else:
            block.items.append(Item(TEXT, {"text": delta}))
        self.touch()

    def finish(self, state: str) -> Optional[Block]:
        block = self.live()
        if block is None:
            block = self.answer_before()
        if block is None:
            return None
        block.state = state
        if state == INTERRUPTED:
            block.items.append(Item(NOTICE, {"text": self.labels["interrupted"]}))
        self.touch()
        return block

    def set_work(self, lines: Sequence[str]) -> None:
        self.work = list(lines)
        self.touch()

    def set_labels(self, labels: Dict[str, str]) -> None:
        self.labels = labels
        self.touch()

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
                for field, value in data.items():
                    if value not in (None, ""):
                        item.data[field] = value
                self.touch()
                return item
        item = Item(ACTION, data)
        block.items.append(item)
        self.touch()
        return item

    def abandon_actions(self) -> bool:
        """Mark every entry still shown as started as not completed.

        A request that ends without a final outcome for an action leaves its
        entry marked as started for ever otherwise; the entry keeps its place
        and states that it never completed.
        """
        pending = [
            item
            for block in self.blocks
            for item in block.items
            if item.kind == ACTION
            and item.data.get("outcome") == ACTION_STARTED
        ]
        for item in pending:
            item.data["outcome"] = ACTION_NOT_COMPLETED
        if pending:
            self.touch()
        return bool(pending)

    def toggle_action_details(self) -> bool:
        """Show the whole target and result of every entry, or the compact form."""
        self.action_details = not self.action_details
        self.touch()
        return self.action_details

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

    def toggle_diff_details(self) -> bool:
        """Show every line of every proposal, or the stated preview again."""
        self.diff_details = not self.diff_details
        self.touch()
        return self.diff_details

    # -- drawing --------------------------------------------------------

    def item_lines(self, item: Item, width: int) -> List[str]:
        """The drawn form of one piece of an answer.

        The agent's text is read as the constructs it is written with unless the
        surface shows text alone, the session's own wording is shown as it is
        worded and an action as the entry naming it.
        """
        if item.kind == ACTION:
            return self.action_lines(item, width)
        if item.kind == PROPOSAL:
            return self.proposal_lines(item, width)
        if item.kind == TEXT:
            return reply_lines(item.data.get("text", ""), width, self.style)
        return plain_lines(item.data.get("text", ""), width)

    def action_outcome(self, data: Dict[str, Any]) -> str:
        """The session's own word for the state one action ended in."""
        outcome = str(data.get("outcome") or ACTION_DONE)
        return self.labels.get("action_outcome_" + outcome) or self.labels.get(
            "action_outcome_" + ACTION_DONE, outcome
        )

    def action_lines(self, item: Item, width: int) -> List[str]:
        """One action entry: what was done, on what, and how it ended.

        The compact entry stays on one line: a long target is shortened so the
        action and its outcome remain legible beside it. The expanded entry
        shows the whole target and the whole result, so nothing the run
        reported is lost.
        """
        data = item.data
        name = str(data.get("name") or "") or self.labels.get("action_unknown", "?")
        target = str(data.get("target") or "")
        reason = str(data.get("reason") or "")
        outcome = self.action_outcome(data)
        if self.action_details:
            return self.action_detail_lines(name, target, reason, outcome, width)
        head = ACTION_MARKER + " " + name
        tail = "  " + outcome
        if reason and data.get("outcome") in (ACTION_FAILED, ACTION_NOT_COMPLETED):
            # A failed action states why, in as few words as fit the entry.
            tail += " " + shorten(reason, max(8, width // 3))
        room = width - cell_width(head) - cell_width(tail) - 1
        # The target is never dropped from the entry: a line that does not fit
        # beside a long action name wraps instead.
        shown = shorten(target, max(8, room)) if target else ""
        return plain_lines(head + (" " + shown if shown else "") + tail, width)

    def action_detail_lines(
        self, name: str, target: str, reason: str, outcome: str, width: int
    ) -> List[str]:
        """One action entry with its whole target and result."""
        lines = plain_lines(ACTION_MARKER + " " + name + "  " + outcome, width)
        if target:
            lines.extend(self.field_lines("action_target", target, width))
        if reason:
            lines.extend(self.field_lines("result", reason, width))
        return lines

    def field_lines(self, key: str, value: str, width: int) -> List[str]:
        """One labelled field of an expanded entry, wrapped under its label."""
        prefix = "    " + self.labels.get(key, key) + " "
        room = max(8, width - cell_width(prefix))
        rows = plain_lines(value, room)
        out = [prefix + rows[0]]
        for row in rows[1:]:
            out.append(" " * cell_width(prefix) + row)
        return out

    # -- proposals ------------------------------------------------------

    def proposal_lines(self, item: Item, width: int) -> List[str]:
        """One proposal of file changes, as the owner reads it before deciding.

        Each affected file is shown with what it adds and what it removes, in
        the order the agent presented them, and the proposal states how many
        files it touches and how many lines it changes, per file and in total.
        """
        files = list(item.data.get("files") or [])
        added, removed = self.proposal_totals(files)
        counts = (len(files), added, removed)
        lines = plain_lines(self.labels["proposal_title"], width)
        lines.extend(plain_lines(self.labels["proposal_summary"] % counts, width))
        for entry in files:
            lines.extend(self.proposal_file_lines(entry, width))
        lines.extend(plain_lines(self.labels["proposal_total"] % counts, width))
        return lines

    def proposal_file_lines(self, entry: Dict[str, Any], width: int) -> List[str]:
        """One file of a proposal: its name, its counts and its own diff.

        A diff taller than the preview is never shortened silently: the rows it
        does not show are counted and the whole diff stays one key away. A part
        of a proposal that cannot be displayed is named instead of being shown
        as complete.
        """
        rows = list(entry.get("rows") or [])
        added = sum(1 for row in rows if row[0] == DIFF_ADDED)
        removed = sum(1 for row in rows if row[0] == DIFF_REMOVED)
        name = str(entry.get("name") or "") or self.labels["proposal_unnamed"]
        head = name + "  " + self.labels["proposal_file_counts"] % (added, removed)
        lines = plain_lines(head, width)
        if entry.get("missing") is not None:
            reason = str(entry.get("missing") or "") or self.labels[
                "proposal_missing_generic"
            ]
            lines.extend(plain_lines(self.labels["proposal_missing"] % reason, width))
            return lines
        drawn: List[str] = []
        for row in rows:
            drawn.extend(plain_lines(row[0] + " " + row[1], width))
        if self.diff_details:
            lines.extend(drawn)
            if len(drawn) > PROPOSAL_PREVIEW_ROWS:
                lines.extend(
                    plain_lines(self.labels["proposal_all_shown"] % len(drawn), width)
                )
            return lines
        if len(drawn) <= PROPOSAL_PREVIEW_ROWS:
            lines.extend(drawn)
            return lines
        lines.extend(drawn[:PROPOSAL_PREVIEW_ROWS])
        lines.extend(
            plain_lines(
                self.labels["proposal_hidden"]
                % (len(drawn) - PROPOSAL_PREVIEW_ROWS),
                width,
            )
        )
        return lines

    def answer_lines(self, width: int) -> List[str]:
        block = self.answer_before()
        if block is None:
            return []
        return self.answer_lines_of(block, width)

    def owner_lines(self, block: Block, width: int) -> List[str]:
        prefix = self.labels["you"] + " "
        room = max(8, width - len(prefix))
        lines = plain_lines(block.text, room)
        out = [prefix + lines[0]]
        for line in lines[1:]:
            out.append(" " * len(prefix) + line)
        return out

    def conversation(self, width: int) -> List[str]:
        """The dialog history and the current answer, in one continuous column."""
        answer_block = self.answer_before()
        history_blocks = (
            self.blocks[:-1] if answer_block is not None else list(self.blocks)
        )
        history: List[str] = []
        for block in history_blocks:
            if block.role == "owner":
                history.extend(self.owner_lines(block, width))
            else:
                history.extend(self.answer_lines_of(block, width))
        answer = (
            self.answer_lines_of(answer_block, width)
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
        self.last_total = len(out)
        return out

    def answer_lines_of(self, block: Block, width: int) -> List[str]:
        lines: List[str] = []
        for item in block.items:
            lines.extend(self.item_lines(item, width))
        if block.state == INTERRUPTED and not any(
            item.kind == NOTICE for item in block.items
        ):
            lines.append(self.labels["interrupted"])
        return lines

    def state_lines(self, width: int) -> List[str]:
        out: List[str] = []
        for line in self.work:
            out.extend(plain_lines(line, width))
        return out

    def input_lines(
        self, width: int, text: str, prompt: str, caret: int
    ) -> Tuple[List[str], Tuple[int, int]]:
        """The input region and where the caret sits inside it.

        ``caret`` is the caret position in the composed text; the region is
        drawn from it, so a multi-line message keeps the line being edited in
        sight.
        """
        prompt_width = cell_width(prompt)
        room = max(1, width - prompt_width)
        rows: List[str] = []
        caret_row = 0
        caret_column = 0
        offset = 0
        row_count = 0
        for line in text.split("\n"):
            pieces = _cell_pieces(line, room)
            if 0 <= caret - offset <= len(line):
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
            rows.extend(piece for _start, piece in pieces)
            row_count += len(pieces)
            offset += len(line) + 1  # the line break the text carries
        if not rows:
            rows = [""]
        window_start = max(0, caret_row - MAX_INPUT_ROWS + 1)
        window = rows[window_start:window_start + MAX_INPUT_ROWS]
        rendered = []
        for index, row in enumerate(window):
            head = prompt if index == 0 else " " * prompt_width
            rendered.append(head + row)
        cursor = (
            caret_row - window_start,
            prompt_width + caret_column,
        )
        return rendered, cursor

    def frame(
        self,
        width: int,
        height: int,
        text: str,
        prompt: str,
        caret: int,
    ) -> Tuple[List[str], Tuple[int, int]]:
        """The whole composition and the place the caret goes."""
        input_region, cursor = self.input_lines(width, text, prompt, caret)
        state = self.state_lines(width)
        if len(state) > MAX_STATE_ROWS:
            state = state[-MAX_STATE_ROWS:]
        # The input and the state never push the composition past the display:
        # the window around the caret is kept, then the state, then the dialog.
        available = max(1, height - 1)
        input_budget = max(1, available - 1)
        if len(input_region) > input_budget:
            start = min(
                max(0, cursor[0] - input_budget + 1),
                len(input_region) - input_budget,
            )
            input_region = input_region[start:start + input_budget]
            cursor = (cursor[0] - start, cursor[1])
        state_budget = max(0, available - len(input_region) - 1)
        if len(state) > state_budget:
            state = state[-state_budget:] if state_budget else []
        conversation = self.conversation(width)
        reserved = len(input_region) + len(state) + 1
        room = max(0, height - reserved)
        total = len(conversation)
        self.scroll = max(0, min(self.scroll, max(0, total - 1)))
        if self.scroll == 0:
            # At the live tail the window follows the newest content.
            self.pinned = None
            start = max(0, total - room)
        elif self.pinned is None:
            # Moving back chooses the lines the owner wants to keep in view.
            start = max(0, total - room - self.scroll)
            self.pinned = start
        else:
            # Content that arrives at the tail never moves that view.
            start = min(self.pinned, max(0, total - 1))
        window = conversation[start:start + room]
        if start > 0 and window:
            window[0] = self.labels["above"] % (start,)
        lines = list(window)
        lines.append(_title(self.labels["state"], width))
        lines.extend(state)
        lines.extend(input_region)
        return lines, (len(lines) - len(input_region) + cursor[0], cursor[1])

    def scroll_by(self, lines: int) -> None:
        """Move through the dialog by ``lines``; zero is the live tail."""
        self.scroll = max(0, min(self.scroll + lines, max(0, self.last_total - 1)))
        # A new place in the dialog is chosen from the live tail again.
        self.pinned = None
        self.touch()

    def to_live(self) -> None:
        self.scroll = 0
        self.pinned = None
        self.touch()


# -- drawing one piece --------------------------------------------------


def _title(text: str, width: int) -> str:
    room = max(0, min(width, 60) - len(text) - 4)
    return "── " + text + " " + "─" * room


class LogPainter:
    """The composition written as text for output that is not a terminal.

    What is new is written once and in order, so a redirected run reads like
    the screen did: the owner's message, then the answer as it grows, the
    agent's actions with it, then the state. A line that is still growing, and
    an action that is still running, are held back until they settle, so a
    partly arrived paragraph or a starting entry is never shown twice.
    """

    def __init__(self, write, width: int = 80) -> None:
        self.write = write
        self.width = width
        self.block = 0
        self.item = 0
        self.lines = 0
        self.tail = ""
        self.dialog_shown = False
        self.work = ""

    def paint(self, composition: "Composition") -> None:
        while self.block < len(composition.blocks):
            block = composition.blocks[self.block]
            if block.role == "agent" and block.items and self.item == 0 and not self.tail:
                self.write(_title(composition.labels["answer"], self.width) + "\n")
            elif block.role == "owner" and not self.dialog_shown:
                self.dialog_shown = True
                self.write(_title(composition.labels["dialog"], self.width) + "\n")
            self._block(block, composition)
            if block.role == "agent" and block.state == LIVE:
                break
            self.block += 1
            self.item = 0
            self.lines = 0
        work = "\n".join(composition.work)
        if work != self.work:
            self.work = work
            if work:
                self.write(work + "\n")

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
            if (
                item.kind == ACTION
                and block.state == LIVE
                and self.item == len(block.items) - 1
                and item.data.get("outcome") == ACTION_STARTED
            ):
                # The entry is written once its outcome is known, so a
                # started entry never stays behind a settled one.
                return
            live = (
                block.state == LIVE
                and self.item == len(block.items) - 1
                and item.kind == TEXT
            )
            if item.kind == TEXT:
                self._text(item.data.get("text", ""), live)
                if live:
                    return
            else:
                if self.tail:
                    self.write("\n")
                    self.tail = ""
                for line in composition.item_lines(item, self.width):
                    self.write(line + "\n")
            self.item += 1
            self.lines = 0

    def _text(self, text: str, live: bool) -> None:
        """Write the part of a text that is already settled, then its last line.

        The last line of a growing text is written as it stands and completed
        on the next step, so a partly arrived answer is visible while it is
        still arriving and no line is shown twice.
        """
        rendered = plain_lines(text, self.width)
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
