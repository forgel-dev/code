"""The conversation of one working place, kept so it outlives the session.

The client shows a dialogue; this keeps it. Every turn is written as one whole
line the moment it is complete, so closing the terminal, restarting the machine
or an abrupt end of the client never takes away an exchange that was completed:
the next start in the same working place reads the turns back and continues
the same conversation.

A conversation belongs to the working place it was held in. The file that holds
it is named after that place, so turns of another place are never read here and
never take part in what the agent receives.

What is kept is the text the session showed, which is already masked, so a kept
conversation is subject to the same expectations as the live dialogue.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .screen import (
    ACTION,
    ACTION_NOT_COMPLETED,
    ACTION_STARTED,
    DONE,
    FAILED,
    INTERRUPTED,
    LIVE,
    Block,
    Item,
)

# The roles a kept line carries. ``PLACE`` is the header naming the working
# place the file belongs to; the other two are the turns of the dialogue.
PLACE = "place"
OWNER = "owner"
AGENT = "agent"

# The states a completed answer can be kept in. An answer that is still
# arriving is not a completed turn and is kept once it has ended.
STATES = frozenset([DONE, FAILED, INTERRUPTED])


def place_key(place: str) -> str:
    """The name a working place keeps its conversation under."""
    return hashlib.sha256(place.encode("utf-8")).hexdigest()[:32]


class Transcript:
    """The kept conversation of one working place, one line per completed turn.

    The cursor counts the turns already written, so the same turn is never
    written twice however often the caller asks. A line that cannot be read
    ends the reading: it is a turn that was still being written, and every turn
    before it was completed and stays readable.
    """

    def __init__(self, directory: Path, place: str) -> None:
        self.directory = Path(directory)
        self.place = os.path.abspath(place)
        self.path = self.directory / (place_key(self.place) + ".jsonl")
        self.written = 0
        # How many bytes of the file are whole turns; ``None`` until it is read.
        self.length: Optional[int] = None

    def load(self) -> List[Block]:
        """The turns kept for this place, in the order they happened.

        The file is written one whole line per turn. Text after the last line
        break is a turn that was still being written when the client ended: it
        is not a completed exchange, and the next writing starts from the end
        of the last one.
        """
        blocks: List[Block] = []
        self.length = 0
        try:
            data = self.path.read_bytes()
        except OSError:
            return blocks
        lines = data.split(b"\n")
        offset = 0
        for raw in lines[: len(lines) - 1]:
            try:
                record = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                break
            if not isinstance(record, dict):
                break
            offset += len(raw) + 1
            self.length = offset
            block = self._block(record)
            if block is not None:
                blocks.append(block)
        self.written = len(blocks)
        return blocks

    def sync(self, blocks: Sequence[Block]) -> int:
        """Keep the turns that have completed since the last call.

        Returns how many turns were written. A conversation that cannot be
        written is not an error of the dialogue: it stays usable and the next
        call tries again.
        """
        records = []
        advance = 0
        for block in list(blocks)[self.written:]:
            if block.role == AGENT and block.state == LIVE:
                # The answer is still arriving; it is kept once it has ended.
                break
            advance += 1
            record = self._record(block)
            if record is not None:
                records.append(record)
        if not records:
            self.written += advance
            return 0
        if not self._append(records):
            return 0
        self.written += advance
        return len(records)

    # -- one turn --------------------------------------------------------

    def _record(self, block: Block) -> Optional[Dict[str, Any]]:
        if getattr(block, "discarded", False):
            return None
        if block.role == OWNER:
            return {"role": OWNER, "text": block.text}
        if block.role != AGENT:
            return None
        return {
            "role": AGENT,
            "state": block.state if block.state in STATES else DONE,
            "items": [
                {"kind": item.kind, "data": item.data}
                for item in list(block.items)
            ],
        }

    def _block(self, record: Dict[str, Any]) -> Optional[Block]:
        role = record.get("role")
        if role == OWNER:
            text = record.get("text")
            return Block(OWNER, text=text) if isinstance(text, str) else None
        if role != AGENT:
            return None
        items = []
        for entry in record.get("items") or []:
            if not isinstance(entry, dict):
                continue
            kind = entry.get("kind")
            data = entry.get("data")
            if isinstance(kind, str) and isinstance(data, dict):
                if (
                    kind == ACTION
                    and data.get("outcome") == ACTION_STARTED
                ):
                    # The work that reported the action ended with the session
                    # it was kept in; a kept action that never reported its
                    # outcome is shown as not completed, never as running.
                    data = dict(data)
                    data["outcome"] = ACTION_NOT_COMPLETED
                items.append(Item(kind, data))
        state = record.get("state")
        return Block(AGENT, items=items, state=state if state in STATES else DONE)

    # -- keeping ---------------------------------------------------------

    def _append(self, records: Sequence[Dict[str, Any]]) -> bool:
        """Write the turns as whole lines, then make them survive a crash."""
        lines = []
        if not self.path.exists():
            # The place the file belongs to, so a kept conversation says which
            # working place it is the conversation of.
            lines.append(
                json.dumps({"role": PLACE, "place": self.place}, ensure_ascii=False)
            )
        for record in records:
            lines.append(json.dumps(record, ensure_ascii=False, default=str))
        data = ("\n".join(lines) + "\n").encode("utf-8")
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            self._cut_short_tail()
            with open(self.path, "ab") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            self.length = self.path.stat().st_size
        except OSError:
            return False
        return True

    def _cut_short_tail(self) -> None:
        """Drop a turn that an abrupt end left half written.

        Without this the next turn would be appended to that fragment and the
        whole rest of the conversation would be unreadable.
        """
        if self.length is None:
            return
        try:
            if self.path.stat().st_size > self.length:
                with open(self.path, "r+b") as handle:
                    handle.truncate(self.length)
        except OSError:
            # A file that cannot be repaired still takes the new turn; reading
            # it is what the next start will have to make of it.
            pass
