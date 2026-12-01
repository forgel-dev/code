"""The terminal the session composes its screen on.

A terminal is the ordinary one the client was started from. When both its input
and its output are terminals the session takes the whole screen, paints the
composition in place and reads single keys as they are pressed. When they are
not — a redirected run, a test — the same composition is written as text and the
keys are read from the stream, so the session behaves the same way without a
terminal attached.
"""

from __future__ import annotations

import codecs
import os
import shutil
import sys
import threading
from typing import IO, List, Optional, Tuple

# The escape that enters and leaves a screen of the session's own.
ENTER_SCREEN = "\x1b[?1049h"
LEAVE_SCREEN = "\x1b[?1049l"
HIDE_CURSOR = "\x1b[?25l"
SHOW_CURSOR = "\x1b[?25h"
CLEAR = "\x1b[H\x1b[2J"
RESET = "\x1b[0m"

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
            self.out.write(text)
            self.out.flush()

    def enter(self) -> None:
        """Take the screen for the composition."""
        if not self.is_tty():
            return
        self._raw()
        self.entered = True
        self.write(ENTER_SCREEN + CLEAR + HIDE_CURSOR)

    def leave(self) -> None:
        """Give the terminal back exactly as it was found."""
        if not self.entered:
            return
        self.write(RESET + SHOW_CURSOR + LEAVE_SCREEN)
        self.entered = False
        self._cooked()

    def paint(self, lines: List[str], cursor: Optional[Tuple[int, int]] = None) -> None:
        """Draw the whole composition, then put the cursor where the caret is."""
        if not self.is_tty():
            return
        frame = "\r\n".join(lines)
        text = HIDE_CURSOR + CLEAR + frame
        if cursor is not None:
            row, column = cursor
            text += "\x1b[%d;%dH" % (row + 1, column + 1)
        text += SHOW_CURSOR
        self.write(text)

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
