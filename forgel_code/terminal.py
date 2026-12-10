"""The terminal the session composes its screen on.

A terminal is the ordinary one the client was started from. When both its input
and its output are terminals the session reads single keys as they are pressed
and draws on the terminal it was started on, leaving the terminal's own
scrollback, pointer and clipboard to do what they do for any other output. When
they are not — a redirected run, a test — the same composition is written as
text and the keys are read from the stream, so the session behaves the same way
without a terminal attached.

The screen of the session is the terminal's own screen: it takes no alternate
screen of its own and never clears what it has written, so earlier output stays
in the terminal's scrollback and a selection of it stays selected.
"""

from __future__ import annotations

import codecs
import os
import shutil
import sys
import threading
from typing import IO, Optional, Tuple

# What the session asks of the terminal it draws on.
RESET = "\x1b[0m"
SHOW_CURSOR = "\x1b[?25h"

# The bracketed paste mode: with it on, a terminal marks a pasted block as a
# block of text instead of handing it over as keystrokes that could send it.
PASTE_ON = "\x1b[?2004h"
PASTE_OFF = "\x1b[?2004l"

# The width and height of a screen the terminal does not report.
FALLBACK_SIZE = (80, 24)

# How long one read of the keyboard waits before the loop may repaint.
READ_TIMEOUT = 0.1


class Terminal:
    """The streams, the size and the control of the terminal in use."""

    def __init__(
        self,
        out: Optional[IO[str]] = None,
        inp: Optional[IO[str]] = None,
        size: Optional[Tuple[int, int]] = None,
    ) -> None:
        self.out = out if out is not None else sys.stdout
        self.inp = inp if inp is not None else sys.stdin
        self.size_override = size
        self.lock = threading.Lock()
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.entered = False
        # Whether the terminal was already given back: nothing is written to a
        # terminal the session left, so the row and the cursor it left stand.
        self.left = False
        self.eof = False
        self._saved: Optional[list] = None

    # -- capabilities ---------------------------------------------------

    def is_tty(self) -> bool:
        """Whether both streams are terminals the session can draw on."""
        try:
            return bool(self.out.isatty() and self.inp.isatty())
        except (AttributeError, ValueError):
            return False

    def size(self) -> Tuple[int, int]:
        """The visible width and height, in characters."""
        if self.size_override is not None:
            return self.size_override
        columns, lines = shutil.get_terminal_size(FALLBACK_SIZE)
        return max(20, columns), max(6, lines)

    def colour(self) -> bool:
        """Whether the terminal can be relied on to show colour and attributes.

        A terminal the owner asked not to colour, and one that states it cannot,
        still reads: what is presented there is carried by characters alone.
        """
        if not self.is_tty():
            return False
        if os.environ.get("NO_COLOR"):
            return False
        return os.environ.get("TERM", "").strip().lower() != "dumb"

    # -- controlling the screen -----------------------------------------

    def write(self, text: str) -> None:
        with self.lock:
            if self.left:
                # A terminal the session gave back is not drawn on again: a
                # drawing that arrives late leaves no row and no caret behind.
                return
            self.out.write(text)
            self.out.flush()

    def enter(self) -> None:
        """Take the keyboard and draw on the terminal as it is."""
        if not self.is_tty():
            return
        self.left = False
        self._raw()
        self.entered = True
        # A pasted block is asked to arrive as a block of text: the terminal
        # marks it, so none of its line breaks is read as the owner's own send.
        self.write(PASTE_ON)

    def leave(self) -> None:
        """Give the terminal back with its settings as they were found."""
        if not self.entered:
            return
        # The session ends on a line of its own, so the next output of the
        # terminal starts below what the session showed, and its styling is
        # given back as it was found. From here on nothing else is written, so
        # what the session left is the last thing the terminal shows.
        with self.lock:
            if self.left:
                return
            self.left = True
            self.out.write(PASTE_OFF + RESET + SHOW_CURSOR + "\r\n")
            self.out.flush()
            self.entered = False
        self._cooked()

    # -- reading keys ---------------------------------------------------

    def read(self, timeout: float = READ_TIMEOUT) -> str:
        """The characters that arrived, decoded; empty when none did."""
        if not self.is_tty():
            return self._read_stream(timeout)
        return self._read_tty(timeout)

    def _read_stream(self, timeout: float) -> str:
        """Read a stream that is not a terminal, waiting at most ``timeout``."""
        try:
            descriptor = self.inp.fileno()
        except (AttributeError, OSError, ValueError):
            try:
                chunk = self.inp.read(1)
            except (OSError, ValueError):  # pragma: no cover - closed input
                self.eof = True
                return ""
            if not chunk:
                self.eof = True
            return chunk
        import select

        try:
            ready, _writable, _failed = select.select([descriptor], [], [], timeout)
        except (OSError, ValueError):  # pragma: no cover - closed input
            self.eof = True
            return ""
        if not ready:
            return ""
        try:
            data = os.read(descriptor, 4096)
        except OSError:  # pragma: no cover - closed input
            self.eof = True
            return ""
        if not data:
            self.eof = True
            return ""
        return self.decoder.decode(data)

    def _read_tty(self, timeout: float) -> str:
        import select

        try:
            ready, _writable, _failed = select.select(
                [self.inp.fileno()], [], [], timeout
            )
        except (OSError, ValueError):  # pragma: no cover - closed terminal
            return ""
        if not ready:
            return ""
        try:
            data = os.read(self.inp.fileno(), 4096)
        except OSError:  # pragma: no cover - closed terminal
            return ""
        if not data:
            return ""
        return self.decoder.decode(data)

    # -- raw mode -------------------------------------------------------

    def _raw(self) -> None:
        try:
            import termios
            import tty
        except ImportError:  # pragma: no cover - not a POSIX terminal
            return
        try:
            descriptor = self.inp.fileno()
            self._saved = termios.tcgetattr(descriptor)
            tty.setraw(descriptor)
            # A raw terminal hands over typed characters; the session decides
            # what Ctrl+C, Ctrl+D and a line break mean instead.
            attributes = termios.tcgetattr(descriptor)
            attributes[3] &= ~termios.IXON
            termios.tcsetattr(descriptor, termios.TCSADRAIN, attributes)
        except (OSError, ValueError, termios.error):  # pragma: no cover
            self._saved = None

    def _cooked(self) -> None:
        if self._saved is None:
            return
        try:
            import termios

            termios.tcsetattr(self.inp.fileno(), termios.TCSADRAIN, self._saved)
        except (OSError, ValueError, termios.error):  # pragma: no cover
            pass
        self._saved = None
