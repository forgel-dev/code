"""Decode what a terminal sends into the keys the session understands.

The decoder is fed whatever a read returned and answers the keys it can name,
in order. A sequence that is not complete yet stays pending until the rest of
it arrives, so a terminal that hands over an escape sequence in two pieces is
still read correctly. A terminal that marks a pasted block as a paste hands it
over as one ``paste`` key carrying the text exactly as it was pasted, line
breaks included, and nothing of it is a send. A terminal that gives no separate
signal for a paste hands the text over as ordinary keystrokes: a line break that
further keys follow in what arrived together is content of the input window, and
a line break that is the last thing that arrived is the owner's own send.
"""

from __future__ import annotations

from typing import List, Optional

ESC = "\x1b"
PASTE_START = "\x1b[200~"
PASTE_END = "\x1b[201~"

# Control characters with a meaning of their own.
CONTROL = {
    "\x01": "home",
    "\x02": "left",
    "\x03": "interrupt",
    "\x04": "eof",
    "\x05": "end",
    "\x06": "right",
    "\x08": "backspace",
    "\x09": "tab",
    "\x0a": "newline",
    "\x0b": "kill-to-end",
    "\x0c": "redraw",
    "\x0d": "enter",
    "\x0e": "history-next",
    "\x0f": "action-details",
    "\x10": "history-previous",
    "\x15": "kill-to-start",
    "\x17": "kill-word-left",
    "\x19": "yank",
    "\x7f": "backspace",
}

# The letter a cursor sequence ends with, and the key it names.
FINAL_KEYS = {
    "A": "up",
    "B": "down",
    "C": "right",
    "D": "left",
    "H": "home",
    "F": "end",
    "Z": "backtab",
}

# The numbered cursor and editing sequences, and the key each names.
TILDE_KEYS = {
    "1": "home",
    "2": "insert",
    "3": "delete",
    "4": "end",
    "5": "page-up",
    "6": "page-down",
    "7": "home",
    "8": "end",
}

# The escape letter that follows Alt and names a whole-word operation.
ALT_KEYS = {
    "b": "word-left",
    "f": "word-right",
    "d": "kill-word-right",
    "k": "delete-line",
    "y": "yank",
}

# Modifier numbers of a cursor sequence: Ctrl and Alt make a word movement.
WORD_MODIFIERS = frozenset(["3", "5", "7"])

# The keys that stand for a line break of the text being composed.
LINE_BREAKS = frozenset(["enter", "newline"])


class Key:
    """One key the session acts on: its name, and the text it carried."""

    __slots__ = ("name", "text")

    def __init__(self, name: str, text: str = "") -> None:
        self.name = name
        self.text = text

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Key):
            return NotImplemented
        return self.name == other.name and self.text == other.text

    def __hash__(self) -> int:
        return hash((self.name, self.text))

    def __repr__(self) -> str:  # pragma: no cover - diagnostics
        return "Key(%r, %r)" % (self.name, self.text)


class KeyDecoder:
    """Turn the characters of a terminal read into keys, keeping partial ones."""

    def __init__(self) -> None:
        self.pending = ""

    def feed(self, data: str) -> List[Key]:
        """The keys ``data`` completes, in order."""
        self.pending += data
        keys: List[Key] = []
        while self.pending:
            start = self.pending.startswith(PASTE_START)
            if start:
                end = self.pending.find(PASTE_END, len(PASTE_START))
                if end < 0:
                    # The paste is still arriving; nothing of it is acted on.
                    break
                block = self.pending[len(PASTE_START):end]
                keys.append(Key("paste", pasted_text(block)))
                self.pending = self.pending[end + len(PASTE_END):]
                continue
            if self.pending.startswith(ESC):
                consumed, key = self._escape(self.pending)
                if consumed == 0:
                    break
                self.pending = self.pending[consumed:]
                if key is not None:
                    keys.append(key)
                continue
            character = self.pending[0]
            self.pending = self.pending[1:]
            control = CONTROL.get(character)
            if control is not None:
                keys.append(Key(control))
            else:
                keys.append(Key("char", character))
        return keys

    def flush(self) -> List[Key]:
        """The keys a pending incomplete sequence completes, if any."""
        return self.feed("")

    # -- sequences ------------------------------------------------------

    def _escape(self, text: str) -> "tuple":
        """The characters one escape sequence consumed, and the key it names."""
        if len(text) == 1:
            # A lone escape is the Escape key; a longer sequence was not needed.
            return 1, Key("escape")
        following = text[1]
        if following == "[":
            return self._csi(text)
        if following == "O":
            return self._ss3(text)
        if following in ("\r", "\n"):
            return 2, Key("newline")
        if following == "\x7f" or following == "\x08":
            return 2, Key("kill-word-left")
        name = ALT_KEYS.get(following)
        if name is not None:
            return 2, Key(name)
        if following.isprintable():
            return 2, Key("char", following)
        return 2, None

    def _ss3(self, text: str) -> "tuple":
        if len(text) < 3:
            return 0, None
        name = FINAL_KEYS.get(text[2])
        return 3, (Key(name) if name is not None else None)

    def _csi(self, text: str) -> "tuple":
        """A control sequence: a final byte in ``@``..``~`` closes it."""
        index = 2
        while index < len(text) and not ("@" <= text[index] <= "~"):
            index += 1
        if index >= len(text):
            return 0, None
        final = text[index]
        body = text[2:index]
        consumed = index + 1
        # Modified sequences carry ``1;5`` style parameters: the last number
        # names the modifier, and a word movement when Ctrl or Alt is held.
        parameters = body.split(";") if body else [""]
        if final == "~":
            name = TILDE_KEYS.get(parameters[0])
            return consumed, (Key(name) if name is not None else None)
        key = FINAL_KEYS.get(final)
        if key is None:
            return consumed, None
        if len(parameters) > 1 and parameters[-1] in WORD_MODIFIERS:
            if key == "left":
                return consumed, Key("word-left")
            if key == "right":
                return consumed, Key("word-right")
            if key == "home":
                return consumed, Key("dialog-top")
            if key == "end":
                return consumed, Key("dialog-bottom")
        return consumed, Key(key)


def pasted_text(text: str) -> str:
    """The content of a pasted block: its line breaks are lines of the text.

    A terminal hands the line breaks of a pasted block over as returns, so both
    the break the clipboard added and the pair it wrote become one line break of
    the text, exactly where the owner pasted it.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


def is_pasted_block(keys: List[Key]) -> bool:
    """Whether the keys one read carried hold a line break of pasted text.

    A terminal that gives no separate signal for a paste hands the text over as
    ordinary keystrokes, so a line break of a pasted block arrives looking like
    the owner's own Enter. There the owner's Enter ends what was typed: nothing
    of the message is handed over after it, so a line break that other keys
    follow in the same read came from a pasted block. A line break that is the
    last key of what arrived is the owner's send. A terminal that marks pastes
    is never read this way: it says so, and every key it hands over is the
    owner's own.
    """
    breaks = [index for index, key in enumerate(keys) if key.name in LINE_BREAKS]
    return bool(breaks) and breaks[0] < len(keys) - 1


def as_pasted(keys: List[Key]) -> List[Key]:
    """The keys of what arrived together, the line breaks inside it as content.

    A line break that further keys follow in the same read is a line of the
    pasted text; one that is the last key of the read is the owner's own send
    and stays one, exactly as it behaves when nothing is pasted. This is what a
    terminal that gives no separate signal for a paste leaves to be worked out;
    a terminal that marks pastes sends the block as one ``paste`` key instead.
    """
    last = len(keys) - 1
    return [
        Key("paste", "\n") if key.name in LINE_BREAKS and index < last else key
        for index, key in enumerate(keys)
    ]


def decode(data: str) -> List[Key]:
    """The keys one complete piece of input carries."""
    decoder = KeyDecoder()
    keys = decoder.feed(data)
    keys.extend(decoder.flush())
    return keys


def name_of(key: Optional[Key]) -> str:
    """The name of a key, for a diagnostic or a test."""
    return "none" if key is None else key.name
