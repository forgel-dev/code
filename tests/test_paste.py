"""A pasted block fills the input window and goes out only when the owner sends it.

Every test drives the session the way the terminal does: the characters of one
read reach the client together, so a paste is either a block the terminal marked
or a burst of keystrokes that carries the line breaks of a pasted block. What the
engine received is read from the stand-in engine's own record, so a message the
owner did not send is a failure and not an assumption about the client.
"""

from __future__ import annotations

import codecs
import fcntl
import io
import json
import os
import pty
import select
import shlex
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import interactive  # noqa: E402
from forgel_code.editor import Composer  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key, as_pasted, decode, is_pasted_block  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from forgel_code.terminal import (  # noqa: E402
    PASTE_OFF,
    PASTE_ON,
    RESET,
    SHOW_CURSOR,
    Terminal,
)
from tests.display import Display  # noqa: E402

# The stand-in engine, run as a child process exactly like the real executable.
STREAM_ENGINE = Path(__file__).resolve().parent / "stream_engine.py"

# What a terminal sends for a pasted block, and its line break as a keystroke.
PASTE_START = "\x1b[200~"
PASTE_END = "\x1b[201~"
RETURN = "\r"
UP = "\x1b[A"
LEFT = "\x1b[D"


def pasted(block: str) -> str:
    """What a terminal that marks a paste sends for ``block``."""
    return PASTE_START + block + PASTE_END


class Screen(io.StringIO):
    """Output that is a terminal: what is written is drawn on its display."""

    def __init__(self, columns: int = 60, lines: int = 20) -> None:
        super().__init__()
        self.display = Display(columns, lines)

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.display.write(text)
        return len(text)

    def text(self) -> str:
        """What the terminal shows."""
        return self.display.text()


class RecordingScreen(io.StringIO):
    """Output that is a terminal and keeps the bytes the session wrote."""

    def isatty(self) -> bool:
        return True


class Keyboard(Terminal):
    """A terminal whose keyboard is what the test hands it, one read at a time."""

    def __init__(self, out: io.StringIO, size=(60, 20)) -> None:
        super().__init__(out, out, size)
        self.reads = []

    def read(self, timeout: float = 0.0) -> str:
        return self.reads.pop(0) if self.reads else ""

    def is_tty(self) -> bool:
        return True


class PasteCase(unittest.TestCase):
    """A session on a terminal, against the stand-in engine."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin_dir = self.home / "bin"
        self.bin_dir.mkdir()
        self.launcher = self.bin_dir / "forgel"
        self.launcher.write_text(
            '#!/bin/sh\nexec %s %s "$@"\n'
            % (shlex.quote(sys.executable), shlex.quote(str(STREAM_ENGINE))),
            encoding="utf-8",
        )
        self.launcher.chmod(
            self.launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        )
        self.say_log = self.home / "say.log"
        self.script_path = self.home / "script.json"
        previous = dict(os.environ)
        self.addCleanup(self.restore, previous)
        os.environ.update(
            {
                "STREAM_SCRIPT": str(self.script_path),
                "STREAM_SAY_LOG": str(self.say_log),
                "FORGEL_CODE_HOME": str(self.home / "config"),
                "FORGEL_ENGINE": str(self.launcher),
            }
        )
        self.script([{"text": "answered"}, {"final": {"ok": True}}])

    def restore(self, previous: dict) -> None:
        os.environ.clear()
        os.environ.update(previous)

    def script(self, steps) -> None:
        self.script_path.write_text(json.dumps(steps), encoding="utf-8")

    def session(self) -> interactive.InteractiveSession:
        """A session on a terminal whose keyboard the test feeds."""
        self.screen = Screen()
        self.keyboard = Keyboard(self.screen)
        return interactive.InteractiveSession(
            Engine(str(self.launcher)),
            Session(self.home / "config" / "session.json"),
            self.screen,
            self.screen,
            terminal=self.keyboard,
        )

    def sent(self):
        """The messages the engine was asked to carry out, in order."""
        if not self.say_log.exists():
            return []
        return [
            json.loads(line)["text"]
            for line in self.say_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def arrival(self, session, data: str) -> None:
        """Hand the session one read from its keyboard and act on what it carried."""
        self.keyboard.reads.append(data)
        for key in session.read_keys():
            session.dispatch(key)

    def assert_nothing_sent(self, session) -> None:
        """The session has asked for nothing and is not asking now."""
        self.assertFalse(session.active, "the paste started a request")
        self.assertEqual(self.sent(), [], "a message the owner did not send left")


class PastedKeysTest(unittest.TestCase):
    """The keys a paste produces, however the terminal hands it over."""

    def test_a_marked_paste_keeps_its_line_breaks(self) -> None:
        self.assertEqual(
            decode(pasted("first line\nsecond line")),
            [Key("paste", "first line\nsecond line")],
        )

    def test_line_breaks_the_terminal_sends_as_returns_become_lines(self) -> None:
        self.assertEqual(
            decode(pasted("one\r\ntwo\rthree")),
            [Key("paste", "one\ntwo\nthree")],
        )

    def test_a_block_whose_breaks_arrive_as_keystrokes_is_a_pasted_block(self) -> None:
        keys = decode("one" + RETURN + "two" + RETURN + "three")
        self.assertTrue(is_pasted_block(keys))
        composer = Composer()
        for key in as_pasted(keys):
            composer.handle(key)
        self.assertEqual(composer.text(), "one\ntwo\nthree")

    def test_a_two_line_paste_carrying_one_break_is_a_pasted_block(self) -> None:
        # The whole of a two-line clipboard, handed over as ordinary keystrokes.
        keys = decode("first line" + RETURN + "second line")
        self.assertTrue(is_pasted_block(keys))
        composer = Composer()
        for key in as_pasted(keys):
            composer.handle(key)
        self.assertEqual(composer.text(), "first line\nsecond line")

    def test_a_line_break_that_arrives_alone_stays_the_owners_send(self) -> None:
        # The owner's Enter ends what was typed: nothing follows it in the read,
        # so a break on its own, or one that ends the typed text, is the send.
        self.assertFalse(is_pasted_block(decode(RETURN)))
        self.assertFalse(is_pasted_block(decode("hello" + RETURN)))


class PasteFillsTheInputWindowTest(PasteCase):
    """A paste is content of the input window and nothing else."""

    def test_a_pasted_block_appears_whole_and_sends_nothing(self) -> None:
        session = self.session()
        block = "first line\nsecond line\nthird line"
        self.arrival(session, pasted(block))

        self.assertEqual(session.composer.text(), block)
        self.assert_nothing_sent(session)
        shown = self.screen.text()
        self.assertIn(interactive.PROMPT + "first line", shown)
        self.assertIn("second line", shown)
        self.assertIn("third line", shown)

    def test_a_paste_never_sends_whatever_breaks_it_carries(self) -> None:
        session = self.session()
        for block in ("one\ntwo", "a\nb\nc\n", "x\n" * 40, "\n\n\n"):
            self.arrival(session, pasted(block))
            self.assert_nothing_sent(session)
        self.assertEqual(session.composer.text(), "one\ntwoa\nb\nc\n" + "x\n" * 40 + "\n\n\n")

    def test_a_single_very_long_line_fills_the_window_and_sends_nothing(self) -> None:
        session = self.session()
        line = "x" * 8000
        self.arrival(session, pasted(line))
        self.assertEqual(session.composer.text(), line)
        self.assert_nothing_sent(session)
        self.assertIn(interactive.PROMPT + "xxx", self.screen.text())

    def test_a_large_block_of_long_lines_arrives_complete(self) -> None:
        session = self.session()
        block = "\n".join(
            "line %d " % index + "y" * 200 for index in range(80)
        )
        # A terminal hands a large paste over in whatever pieces it reads.
        data = pasted(block)
        cut = len(data) // 2
        self.arrival(session, data[:cut])
        self.arrival(session, data[cut:])

        self.assertEqual(session.composer.text(), block)
        self.assertEqual(len(session.composer.text()), len(block))
        self.assert_nothing_sent(session)

    def test_breaks_that_arrive_as_ordinary_keystrokes_send_nothing(self) -> None:
        session = self.session()
        self.arrival(session, "first line" + RETURN + "second line" + RETURN)

        self.assertEqual(session.composer.text(), "first line\nsecond line\n")
        self.assert_nothing_sent(session)
        self.assertIn(interactive.PROMPT + "first line", self.screen.text())

    def test_a_two_line_paste_carrying_one_break_sends_nothing(self) -> None:
        session = self.session()
        self.arrival(session, "first line" + RETURN + "second line")

        self.assertEqual(session.composer.text(), "first line\nsecond line")
        self.assert_nothing_sent(session)
        self.assertIn(interactive.PROMPT + "first line", self.screen.text())
        self.assertIn("second line", self.screen.text())

    def test_a_block_handed_over_in_pieces_arrives_whole_and_sends_nothing(self) -> None:
        session = self.session()
        # A terminal hands a large paste over in whatever pieces it reads.
        session.paste_burst = 5.0
        block = "\n".join("line %d " % index + "z" * 120 for index in range(60))
        data = block.replace("\n", RETURN)
        pieces = [data[start:start + 700] for start in range(0, len(data), 700)]
        self.assertGreater(len(pieces), 5)
        for piece in pieces:
            self.arrival(session, piece)

        self.assertEqual(session.composer.text(), block)
        self.assertEqual(len(session.composer.text()), len(block))
        self.assert_nothing_sent(session)

    def test_the_rest_of_a_block_a_piece_ended_at_a_break_is_still_content(self) -> None:
        session = self.session()
        session.paste_burst = 5.0
        # The terminal cut the paste right after its second line break.
        self.arrival(session, "first line" + RETURN + "second line" + RETURN)
        self.arrival(session, RETURN)

        self.assertEqual(session.composer.text(), "first line\nsecond line\n\n")
        self.assert_nothing_sent(session)


class SendByTheOwnerTest(PasteCase):
    """Only the owner's own send carries the input window out."""

    def test_the_send_delivers_the_pasted_block_as_one_message(self) -> None:
        session = self.session()
        block = "first line\nsecond line\nthird line"
        self.arrival(session, pasted(block))
        self.assert_nothing_sent(session)

        self.arrival(session, RETURN)
        self.assertTrue(session.wait_for_idle(30))
        self.assertEqual(self.sent(), [block])
        self.assertEqual(session.composer.text(), "")

    def test_a_block_that_ends_with_a_break_is_still_one_message(self) -> None:
        session = self.session()
        block = "a paragraph pasted whole\n"
        self.arrival(session, pasted(block))
        self.arrival(session, RETURN)
        self.assertTrue(session.wait_for_idle(30))
        self.assertEqual(self.sent(), [block])
        self.assertEqual(session.composer.text(), "")

    def test_the_send_with_an_empty_window_sends_nothing(self) -> None:
        session = self.session()
        self.arrival(session, RETURN)
        self.assert_nothing_sent(session)
        self.assertEqual(session.composer.text(), "")

    def test_the_send_after_the_paste_is_over_carries_the_block_once(self) -> None:
        session = self.session()
        # The pause between the paste and the owner's own Enter has passed.
        session.paste_burst = 0.0
        self.arrival(session, "first line" + RETURN + "second line")
        self.assert_nothing_sent(session)

        self.arrival(session, RETURN)
        self.assertTrue(session.wait_for_idle(30))
        self.assertEqual(self.sent(), ["first line\nsecond line"])
        self.assertEqual(session.composer.text(), "")

    def test_a_pasted_block_is_edited_like_typed_text(self) -> None:
        session = self.session()
        self.arrival(session, pasted("one\ntwo\nthree"))
        self.arrival(session, UP)
        self.arrival(session, "!")
        self.assertEqual(session.composer.text(), "one\ntwo!\nthree")
        self.assertIn("two!", self.screen.text())

        self.arrival(session, "\x7f")
        self.assertEqual(session.composer.text(), "one\ntwo\nthree")
        self.assert_nothing_sent(session)


class TypingStaysAsItWasTest(PasteCase):
    """Everything that worked before the change still works."""

    def test_typed_characters_and_the_send_still_work(self) -> None:
        session = self.session()
        for character in "hello":
            self.arrival(session, character)
        self.assertEqual(session.composer.text(), "hello")
        self.assert_nothing_sent(session)

        self.arrival(session, RETURN)
        self.assertTrue(session.wait_for_idle(30))
        self.assertEqual(self.sent(), ["hello"])
        self.assertEqual(session.composer.text(), "")

    def test_a_line_break_that_arrives_alone_carries_the_typed_text_out(self) -> None:
        session = self.session()
        # The word arrives as one read, the Enter as the next one, on its own.
        self.arrival(session, "hello")
        self.assert_nothing_sent(session)

        self.arrival(session, RETURN)
        self.assertTrue(session.wait_for_idle(30))
        self.assertEqual(self.sent(), ["hello"])
        self.assertEqual(session.composer.text(), "")

    def test_moving_between_lines_and_editing_inside_one_is_unchanged(self) -> None:
        session = self.session()
        self.arrival(session, pasted("one\ntwo"))
        self.arrival(session, UP)
        self.arrival(session, LEFT)
        self.arrival(session, "X")
        self.assertEqual(session.composer.text(), "onXe\ntwo")
        self.assertEqual(session.composer.caret(), 3)
        self.assert_nothing_sent(session)


class Client:
    """The real client, started on an ordinary terminal the way the owner starts it."""

    def __init__(self, size=(30, 80)) -> None:
        self.master, self.slave = pty.openpty()
        fcntl.ioctl(
            self.slave,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", size[0], size[1], 0, 0),
        )
        self.process = subprocess.Popen(
            [sys.executable, "-m", "forgel_code"],
            cwd=str(ROOT),
            env=dict(os.environ),
            stdin=self.slave,
            stdout=self.slave,
            stderr=self.slave,
            start_new_session=True,
            close_fds=True,
        )
        self.buffer = ""
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def send(self, text: str) -> None:
        os.write(self.master, text.encode("utf-8"))

    def read_until(self, predicate, description: str, timeout: float = 60.0) -> str:
        """Read the terminal until what it shows satisfies ``predicate``."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ready, _writable, _failed = select.select([self.master], [], [], 0.1)
            if ready:
                try:
                    data = os.read(self.master, 65536)
                except OSError:  # pragma: no cover - the client went away
                    break
                if not data:  # pragma: no cover - the client went away
                    break
                self.buffer += self.decoder.decode(data)
            if predicate(self.buffer):
                return self.buffer
            if self.process.poll() is not None:  # pragma: no cover - client died
                break
        raise AssertionError(
            "%s\nThe terminal showed:\n%s" % (description, self.buffer[-2000:])
        )

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:  # pragma: no cover - stubborn client
                self.process.kill()
                self.process.wait(timeout=5)
        for descriptor in (self.master, self.slave):
            try:
                os.close(descriptor)
            except OSError:  # pragma: no cover - already closed
                pass


class RealTerminalPasteTest(PasteCase):
    """The client itself, on an ordinary terminal, as the owner starts it."""

    def test_a_pasted_block_fills_the_window_and_waits_for_the_owner(self) -> None:
        client = Client()
        self.addCleanup(client.close)
        client.read_until(
            lambda shown: interactive.PROMPT in shown,
            "the session never showed its input line",
        )
        self.assertIn(PASTE_ON, client.buffer, "the terminal was not asked to mark a paste")

        block = "first line\nsecond line\nthird line"
        client.send(pasted(block))
        client.read_until(
            lambda shown: all(line in shown for line in block.split("\n")),
            "the pasted lines never arrived in the input window",
        )
        # The paste alone sent nothing: the owner decides when the block goes out.
        self.assertEqual(self.sent(), [])

        client.send(RETURN)
        client.read_until(
            lambda _shown: self.sent() == [block],
            "the pasted block never reached the engine as one message",
        )
        self.assertEqual(self.sent(), [block])

    def test_breaks_that_arrive_as_ordinary_keystrokes_do_not_send_either(self) -> None:
        client = Client()
        self.addCleanup(client.close)
        client.read_until(
            lambda shown: interactive.PROMPT in shown,
            "the session never showed its input line",
        )
        lines = ["first line", "second line", "third line"]
        client.send(RETURN.join(lines) + RETURN)
        client.read_until(
            lambda shown: all(line in shown for line in lines),
            "the pasted lines never arrived in the input window",
        )
        self.assertEqual(self.sent(), [])

        # The pause before the owner's own send has passed.
        time.sleep(0.2)
        client.send(RETURN)
        message = "".join(line + "\n" for line in lines)
        client.read_until(
            lambda _shown: self.sent() == [message],
            "the pasted block never reached the engine as one message",
        )
        self.assertEqual(self.sent(), [message])

    def test_a_two_line_paste_carrying_one_break_waits_for_the_owner(self) -> None:
        client = Client()
        self.addCleanup(client.close)
        client.read_until(
            lambda shown: interactive.PROMPT in shown,
            "the session never showed its input line",
        )
        block = "first line\nsecond line"
        client.send("first line" + RETURN + "second line")
        client.read_until(
            lambda shown: all(line in shown for line in block.split("\n")),
            "the pasted lines never arrived in the input window",
        )
        self.assertEqual(self.sent(), [])

        # The pause before the owner's own send has passed.
        time.sleep(0.2)
        client.send(RETURN)
        client.read_until(
            lambda _shown: self.sent() == [block],
            "the pasted block never reached the engine as one message",
        )
        self.assertEqual(self.sent(), [block])


class TerminalPasteModeTest(unittest.TestCase):
    """The terminal is asked to mark a paste, and is given back as it was found."""

    def test_a_terminal_is_asked_to_mark_a_paste_and_given_it_back(self) -> None:
        out = RecordingScreen()
        terminal = Terminal(out, out, size=(40, 12))
        terminal.enter()
        self.assertIn(PASTE_ON, out.getvalue())

        terminal.leave()
        raw = out.getvalue()
        self.assertIn(PASTE_OFF, raw)
        self.assertTrue(raw.endswith(RESET + SHOW_CURSOR + "\r\n"))

    def test_a_stream_that_is_not_a_terminal_is_asked_for_nothing(self) -> None:
        out = io.StringIO()
        terminal = Terminal(out, io.StringIO())
        terminal.enter()
        terminal.leave()
        self.assertEqual(out.getvalue(), "")
