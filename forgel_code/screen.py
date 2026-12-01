"""The composed screen of the session and the model behind it.

The screen is one composition of four regions: the dialog history, the current
answer, the work state and the input line. The model holds the content of each
region and the composition draws them without one overwriting another: the
answer grows while the owner types, the state is redrawn in place and the input
line stays at the bottom, reachable and legible. Moving through the dialog
shifts the conversation window and returning to the live tail shows the newest
content again.
"""

from __future__ import annotations

import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import markup

# The kinds of content the session shows.
TEXT = "text"
ACTION = "action"
CHANGE = "change"
DECISION = "decision"
NOTICE = "notice"

# How the regions are laid out at most.
MAX_INPUT_ROWS = 6
MAX_STATE_ROWS = 8

# The state of one answer.
LIVE = "live"
DONE = "done"
INTERRUPTED = "interrupted"
FAILED = "failed"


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


class Item:
    """One piece of an agent answer, kept in the order it happened."""

    def __init__(self, kind: str, data: Optional[Dict[str, Any]] = None) -> None:
        self.kind = kind
        self.data: Dict[str, Any] = dict(data or {})
        # How much of a growing text has already been drawn from this item.
        self.shown = 0

    def save(self) -> Dict[str, Any]:
        return {"kind": self.kind, "data": self.data}

    @classmethod
    def load(cls, entry: Dict[str, Any]) -> "Item":
        return cls(
            str(entry.get("kind") or NOTICE),
            entry.get("data") if isinstance(entry.get("data"), dict) else {},
        )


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

    def answer(self) -> str:
        """The text of the answer as it stands, for the restored dialog."""
        return "".join(
            item.data.get("text", "")
            for item in self.items
            if item.kind in (TEXT, NOTICE)
        )


class Composition:
    """What the four regions show, independent of how they are drawn."""

    def __init__(self, labels: Dict[str, str]) -> None:
        self.labels = labels
        self.blocks: List[Block] = []
        self.work: List[str] = []
        # How many conversation lines the owner has moved back from the tail.
        self.scroll = 0
        self.revision = 0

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

    # -- drawing --------------------------------------------------------

    def item_lines(
        self, item: Item, width: int, styled: bool
    ) -> List[str]:
        """The drawn form of one piece of an answer."""
        if item.kind == TEXT:
            return markup.render(item.data.get("text", ""), width, styled)
        if item.kind == NOTICE:
            # The session's own wording is shown exactly as it is written.
            return _plain_lines(item.data.get("text", ""), width, styled)
        if item.kind == ACTION:
            return _action_lines(item.data, width, styled, self.labels)
        if item.kind == CHANGE:
            return _change_lines(item.data, width, styled)
        if item.kind == DECISION:
            return _decision_lines(item.data, width, styled, self.labels)
        return []

    def answer_lines(self, width: int, styled: bool) -> List[str]:
        block = self.answer_before()
        if block is None:
            return []
        lines: List[str] = []
        for item in block.items:
            lines.extend(self.item_lines(item, width, styled))
        if block.state == FAILED and not lines:
            lines.append(self.labels["failed"])
        return lines

    def owner_lines(self, block: Block, width: int, styled: bool) -> List[str]:
        prefix = self.labels["you"] + " "
        room = max(8, width - len(prefix))
        lines = markup.wrap(markup.inline(block.text, ("bold",)), room)
        out = [prefix + markup.stylise(lines[0], styled)]
        for line in lines[1:]:
            out.append(" " * len(prefix) + markup.stylise(line, styled))
        return out

    def conversation(self, width: int, styled: bool) -> List[str]:
        """The dialog history and the current answer, in one continuous column."""
        answer_block = self.answer_before()
        history_blocks = (
            self.blocks[:-1] if answer_block is not None else list(self.blocks)
        )
        history: List[str] = []
        for block in history_blocks:
            if block.role == "owner":
                history.extend(self.owner_lines(block, width, styled))
            else:
                history.extend(self.answer_lines_of(block, width, styled))
        answer = (
            self.answer_lines_of(answer_block, width, styled)
            if answer_block is not None
            else []
        )
        out: List[str] = []
        if history:
            out.append(_title(self.labels["dialog"], width, styled))
            out.extend(history)
        if answer:
            out.append(_title(self.labels["answer"], width, styled))
            out.extend(answer)
        self.last_total = len(out)
        return out

    def answer_lines_of(
        self, block: Block, width: int, styled: bool
    ) -> List[str]:
        lines: List[str] = []
        for item in block.items:
            lines.extend(self.item_lines(item, width, styled))
        if block.state == INTERRUPTED and not any(
            item.kind == NOTICE for item in block.items
        ):
            lines.append(self.labels["interrupted"])
        return lines

    def state_lines(self, width: int, styled: bool) -> List[str]:
        out: List[str] = []
        for line in self.work:
            out.extend(markup.render(line, width, styled))
        return out

    def input_lines(
        self, width: int, styled: bool, text: str, prompt: str, caret: int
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
            rendered.append(markup.stylise([(head + row, ("bold",))], styled))
        cursor = (
            caret_row - window_start,
            prompt_width + caret_column,
        )
        return rendered, cursor

    def frame(
        self,
        width: int,
        height: int,
        styled: bool,
        text: str,
        prompt: str,
        caret: int,
    ) -> Tuple[List[str], Tuple[int, int]]:
        """The whole composition and the place the caret goes."""
        input_region, cursor = self.input_lines(width, styled, text, prompt, caret)
        state = self.state_lines(width, styled)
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
        conversation = self.conversation(width, styled)
        reserved = len(input_region) + len(state) + 1
        room = max(0, height - reserved)
        total = len(conversation)
        self.scroll = max(0, min(self.scroll, max(0, total - 1)))
        start = max(0, total - room - self.scroll)
        window = conversation[start:start + room]
        if start > 0 and window:
            window[0] = markup.stylise(
                [(self.labels["above"] % (start,), ("dim",))], styled
            )
        lines = list(window)
        lines.append(_title(self.labels["state"], width, styled))
        lines.extend(state)
        lines.extend(input_region)
        return lines, (len(lines) - len(input_region) + cursor[0], cursor[1])

    def scroll_by(self, lines: int) -> None:
        """Move through the dialog by ``lines``; zero is the live tail."""
        total = getattr(self, "last_total", 0)
        self.scroll = max(0, min(self.scroll + lines, max(0, total - 1)))
        self.touch()

    def to_live(self) -> None:
        self.scroll = 0
        self.touch()

    # -- saving ---------------------------------------------------------

    def save_blocks(self) -> List[Dict[str, Any]]:
        """The dialog as it is saved: each block in its own entry."""
        entries: List[Dict[str, Any]] = []
        for block in self.blocks:
            if block.role == "owner":
                entries.append({"kind": "owner", "text": block.text})
            else:
                entries.append(
                    {
                        "kind": "answer",
                        "state": block.state,
                        "items": [item.save() for item in block.items],
                    }
                )
        return entries

    def restore(self, entries: Sequence[Dict[str, Any]]) -> None:
        """Show a saved dialog again."""
        for entry in entries:
            if entry.get("kind") == "owner":
                self.blocks.append(Block("owner", text=str(entry.get("text") or "")))
            elif entry.get("kind") == "answer":
                items = [
                    Item.load(item)
                    for item in entry.get("items") or []
                    if isinstance(item, dict)
                ]
                state = str(entry.get("state") or DONE)
                self.blocks.append(Block("agent", items=items, state=state))
        self.touch()


# -- drawing one piece --------------------------------------------------


def _plain_lines(text: str, width: int, styled: bool) -> List[str]:
    """Lines of the session's own wording: wrapped, never reinterpreted."""
    out: List[str] = []
    for line in text.split("\n"):
        if not line:
            out.append("")
            continue
        out.extend(
            markup.stylise(chunk, styled) for chunk in markup.wrap([(line, ())], width)
        )
    return out


def _title(text: str, width: int, styled: bool) -> str:
    room = max(0, min(width, 60) - len(text) - 4)
    return markup.stylise([("── " + text + " " + "─" * room, ("dim",))], styled)


def _action_lines(
    data: Dict[str, Any], width: int, styled: bool, labels: Dict[str, str]
) -> List[str]:
    name = str(data.get("name") or data.get("action") or "")
    target = str(data.get("target") or "")
    result = str(data.get("result") or "")
    head = markup.stylise([("→ " + (name or "?"), ("bold",))], styled)
    if target:
        head += markup.stylise([(" " + target, ("meta",))], styled)
    lines = [head]
    if result:
        marker = labels["result"]
        room = max(8, width - 2)
        for chunk in markup.wrap(markup.inline(result), room):
            lines.append(
                "  "
                + markup.stylise([(marker + " ", ("dim",))], styled)
                + markup.stylise(chunk, styled)
            )
    return lines


def _change_lines(
    data: Dict[str, Any], width: int, styled: bool
) -> List[str]:
    path = str(data.get("path") or "")
    diff = str(data.get("diff") or "")
    if not diff and ("before" in data or "after" in data):
        diff = markup.diff_between(
            str(data.get("before") or ""), str(data.get("after") or ""), path
        )
    if not diff:
        return markup.render(path or "", width, styled)
    return markup.render_diff(diff, width, styled, path)


def _decision_lines(
    data: Dict[str, Any], width: int, styled: bool, labels: Dict[str, str]
) -> List[str]:
    prompt = str(data.get("prompt") or data.get("question") or "")
    lines = [
        markup.stylise([(labels["decision"] + ": ", ("bold",))], styled)
        + markup.stylise(chunk, styled)
        for chunk in markup.wrap(markup.inline(prompt), max(8, width - 12))
    ]
    outcome = data.get("outcome")
    if outcome:
        answer = labels["accepted"] if outcome == "accept" else labels["rejected"]
        lines.append(
            markup.stylise([(labels["decision_outcome"] % answer, ("dim",))], styled)
        )
    else:
        lines.append(
            markup.stylise([(labels["decision_hint"], ("dim",))], styled)
        )
    return lines


class LogPainter:
    """The composition written as text for output that is not a terminal.

    What is new is written once and in order, so a redirected run reads like
    the screen did: the owner's message, then the answer as it grows, then the
    actions and changes that happened, then the state. A line that is still
    growing is held back until the next one starts, so a partly arrived
    paragraph is never shown twice.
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
                self.write(_title(composition.labels["answer"], self.width, False) + "\n")
            elif block.role == "owner" and not self.dialog_shown:
                self.dialog_shown = True
                self.write(_title(composition.labels["dialog"], self.width, False) + "\n")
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
            for line in composition.owner_lines(block, self.width, False):
                self.write(line + "\n")
            return
        while self.item < len(block.items):
            item = block.items[self.item]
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
                for line in composition.item_lines(item, self.width, False):
                    self.write(line + "\n")
            self.item += 1
            self.lines = 0

    def _text(self, text: str, live: bool) -> None:
        """Write the part of a text that is already settled, then its last line.

        The last line of a growing text is written as it stands and completed
        on the next step, so a partly arrived answer is visible while it is
        still arriving and no line is shown twice.
        """
        rendered = markup.render(text, self.width, False)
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
