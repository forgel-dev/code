"""The engine's commands offered after a slash, and the list the owner picks from.

A message whose first character is a slash names one of the engine's own
commands. The list shows the commands the client forwards, narrows to the ones
whose name begins with what the owner has typed, and lets the owner walk it with
the arrows and accept an entry with Enter. A command reached this way is
forwarded to the engine as the engine's own command, exactly as the same
command typed by hand is, so the client carries out nothing of it itself.

What the owner typed after the command name is never sent anywhere: accepting an
entry keeps that remainder in the input, because completing a command's
arguments is not this surface's work.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from .commands import FORWARDED

SLASH = "/"

# The commands the list offers: the engine's commands the client forwards, in
# the order :data:`forgel_code.commands.FORWARDED` gives them. The free-text
# entry point is not one of them, and no command the client cannot forward is.
COMMANDS = tuple(sorted(FORWARDED))


def typed(text: str) -> Optional[str]:
    """The command name being typed in ``text``; ``None`` when it names none.

    Only a slash that opens the message names a command, so a slash inside a
    sentence leaves the message ordinary text. The name ends at the first
    whitespace, which is where the owner stops typing it.
    """
    if not text.startswith(SLASH):
        return None
    rest = text[1:]
    for index, character in enumerate(rest):
        if character.isspace():
            return rest[:index]
    return rest


def remainder(text: str, name: str) -> str:
    """What the owner typed after the command name of ``text``, kept as typed."""
    query = typed(text) or ""
    return text[1 + len(query):]


class Suggestions:
    """Where the list of commands stands: its query, its highlight, its dismissal.

    The list follows the message as it stands: a slash that opens the message
    opens it, every further character narrows it and puts the highlight back on
    the first entry, and a message that no longer opens with a slash closes it.
    A list the owner dismissed stays closed until a new slash opens a message
    again, so dismissing it neither clears nor sends what was typed.
    """

    def __init__(self) -> None:
        # The name being typed while the list is open; ``None`` when it is closed.
        self.query: Optional[str] = None
        self.index = 0
        self.dismissed = False

    def follow(self, text: str) -> None:
        """Follow the message as it stands."""
        if not text.startswith(SLASH):
            self.dismissed = False
            self.query = None
            self.index = 0
            return
        if self.dismissed:
            self.query = None
            return
        query = typed(text)
        if query != self.query:
            self.query = query
            # The narrowed list starts again on its first entry.
            self.index = 0

    def opened(self) -> bool:
        """Whether the list is on the screen."""
        return self.query is not None

    def entries(self) -> List[str]:
        """The entries the list shows now."""
        if self.query is None:
            return []
        return [name for name in COMMANDS if name.startswith(self.query)]

    def highlighted(self) -> Optional[str]:
        """The entry the owner would run, or ``None`` when nothing matches."""
        found = self.entries()
        if not found:
            return None
        return found[min(self.index, len(found) - 1)]

    def move(self, step: int) -> None:
        """Move the highlight by ``step`` entries, stopping at either end."""
        count = len(self.entries())
        if count == 0:
            return
        self.index = max(0, min(count - 1, self.index + step))

    def dismiss(self) -> None:
        """Close the list; the message stays exactly as it was typed."""
        self.dismissed = True
        self.query = None

    def surface(self) -> Optional[Dict[str, object]]:
        """The list as the screen draws it, or ``None`` while it is closed."""
        if self.query is None:
            return None
        found = self.entries()
        return {"entries": found, "index": min(self.index, max(0, len(found) - 1))}
