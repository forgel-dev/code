"""A pasted block fills the input window and goes out only when the owner sends it.

Every test drives the session the way the terminal does: the characters of one
read reach the client together. A terminal that marks a pasted block as a paste
hands it over as a paste, and no line break of it — a trailing one included —
is a send. A terminal that gives no separate signal for a paste hands the text
over as keystrokes: a line break that further keys follow in what arrived
together is content of the input window, and a line break that ends what arrived
is the owner's own send, which is the limitation the client's description of
pasting states. What the engine received is read from the stand-in engine's own
record, so a message the owner did not send is a failure and not an assumption
about the client.

The client itself is driven as well: it is started on a pseudo-terminal exactly
as the owner starts it, so its own keyboard handling and its own screen are what
the observation reads. Those runs are made both over the stand-in engine, whose
record shows exactly what the client handed to the engine, and over the engine
the client really runs, where the engine itself is what answers. A paste that
sends, a lost line of a pasted block and an Enter of the owner that stops
sending fail those runs.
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
import shutil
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
from forgel_code import __version__ as CLIENT_VERSION  # noqa: E402
from forgel_code.editor import Composer  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key, as_pasted, decode, is_pasted_block  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from tests.fake_daemon import close_session, start_daemon  # noqa: E402
from forgel_code.terminal import (  # noqa: E402
    PASTE_OFF,
    PASTE_ON,
    PASTE_QUERY,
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
    """A terminal whose keyboard is what the test hands it, one read at a time.

    ``marks`` is what the terminal answered when it was asked whether it marks a
    pasted block: a terminal that knows the paste marking hands a paste over as
    a paste, and one that does not hands its text over as keystrokes.
    ``marks=None`` is a terminal that never answered the question at all.
    """

    def __init__(self, out: io.StringIO, size=(60, 20), marks=None) -> None:
        super().__init__(out, out, size)
        self.reads = []
        self.paste_marks = marks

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
        self.daemon = start_daemon(self, self.home / "engine-home")
        os.environ.update(
            {
                "STREAM_SCRIPT": str(self.script_path),
                "STREAM_SAY_LOG": str(self.say_log),
                "FORGEL_CODE_HOME": str(self.home / "config"),
                "FORGEL_ENGINE": str(self.launcher),
                "FORGEL_HOME": str(self.daemon.home),
            }
        )
        self.daemon.env = dict(os.environ)
        self.script([{"text": "answered"}, {"final": {"ok": True}}])

    def restore(self, previous: dict) -> None:
        os.environ.clear()
        os.environ.update(previous)

    def script(self, steps) -> None:
        self.script_path.write_text(json.dumps(steps), encoding="utf-8")

    def session(self, marks=True) -> interactive.InteractiveSession:
        """A session on a terminal whose keyboard the test feeds."""
        self.screen = Screen()
        self.keyboard = Keyboard(self.screen, marks=marks)
        session = interactive.InteractiveSession(
            Engine(str(self.launcher)),
            Session(self.home / "config" / "session.json"),
            self.screen,
            self.screen,
            terminal=self.keyboard,
        )
        self.addCleanup(close_session, session)
        return session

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

    def test_only_the_breaks_inside_what_arrived_become_content(self) -> None:
        # The first break is followed by the pasted text, the last one ends it:
        # the text is content and that break is the owner's send.
        self.assertEqual(
            as_pasted(decode("one" + RETURN + "two" + RETURN)),
            [
                Key("char", "o"),
                Key("char", "n"),
                Key("char", "e"),
                Key("paste", "\n"),
                Key("char", "t"),
                Key("char", "w"),
                Key("char", "o"),
                Key("enter"),
            ],
        )

    def test_a_block_of_line_breaks_alone_keeps_its_breaks_and_sends_once(self) -> None:
        # A pasted block that is nothing but line breaks: all but its last one
        # are lines of the text, and the last one is the owner's send.
        self.assertEqual(
            as_pasted(decode(RETURN * 4)),
            [Key("paste", "\n"), Key("paste", "\n"), Key("paste", "\n"), Key("enter")],
        )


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

    def test_breaks_inside_what_arrived_are_content_and_send_nothing(self) -> None:
        # A terminal that gives no paste signal hands a two-line block over as
        # keystrokes: the break inside it is a line of the text, not a send.
        session = self.session(marks=False)
        self.arrival(session, "first line" + RETURN + "second line")

        self.assertEqual(session.composer.text(), "first line\nsecond line")
        self.assert_nothing_sent(session)
        self.assertIn(interactive.PROMPT + "first line", self.screen.text())
        self.assertIn("second line", self.screen.text())

    def test_a_break_that_ends_the_pasted_text_is_the_owners_send(self) -> None:
        # Where the terminal gives no separate signal for a paste, a paste
        # cannot be told from typing, so the break that ends the pasted text is
        # the owner's send — the limitation the client's description states.
        session = self.session(marks=False)
        self.arrival(session, "first line" + RETURN + "second line" + RETURN)

        self.assertTrue(session.wait_for_idle(30))
        self.assertEqual(self.sent(), ["first line\nsecond line"])
        self.assertEqual(session.composer.text(), "")

    def test_a_block_handed_over_in_pieces_arrives_whole_and_sends_nothing(self) -> None:
        session = self.session(marks=False)
        block = "\n".join("line %d " % index + "z" * 120 for index in range(60))
        data = block.replace("\n", RETURN)
        # A terminal hands a large paste over in whatever pieces it reads; the
        # pieces fall inside the text, never right after one of its breaks.
        cuts = [0]
        for position in range(700, len(data), 700):
            if data[position - 1] != RETURN:
                cuts.append(position)
        cuts.append(len(data))
        pieces = [data[start:stop] for start, stop in zip(cuts, cuts[1:])]
        self.assertGreater(len(pieces), 5)
        for piece in pieces:
            self.arrival(session, piece)

        self.assertEqual(session.composer.text(), block)
        self.assertEqual(len(session.composer.text()), len(block))
        self.assert_nothing_sent(session)

    def test_a_break_that_ends_a_piece_of_a_paste_is_the_owners_send(self) -> None:
        session = self.session(marks=False)
        # The terminal cut the paste right after its second line break, so that
        # break is the last thing that arrived and the owner's send.
        self.arrival(session, "first line" + RETURN + "second line" + RETURN)
        self.arrival(session, "third line")

        self.assertTrue(session.wait_for_idle(30))
        self.assertEqual(self.sent(), ["first line\nsecond line"])
        self.assertEqual(session.composer.text(), "third line")

    def test_a_terminal_that_never_answers_gets_the_lines_as_content(self) -> None:
        # A terminal that knows neither the marking nor the question it was
        # asked answers nothing. Nothing tells a paste from typing there, so the
        # break inside what arrived is a line of the text and sends nothing.
        session = self.session(marks=None)
        self.assertFalse(session.terminal.marks_pastes())
        self.arrival(session, "first line" + RETURN + "second line")

        self.assertEqual(session.composer.text(), "first line\nsecond line")
        self.assert_nothing_sent(session)

        self.arrival(session, RETURN)
        self.assertTrue(session.wait_for_idle(30))
        self.assertEqual(self.sent(), ["first line\nsecond line"])

    def test_a_marked_block_shows_an_unanswered_terminal_marks_pastes(self) -> None:
        # The terminal never answered, yet the block arrived marked: from then
        # on every key it hands over is the owner's own and none is rewritten.
        session = self.session(marks=None)
        self.arrival(session, pasted("one\ntwo"))
        self.assertTrue(session.terminal.marks_pastes())
        self.assertEqual(session.composer.text(), "one\ntwo")
        self.assert_nothing_sent(session)

        self.arrival(session, "hello" + RETURN + "hi")
        self.assertTrue(session.wait_for_idle(30))
        self.assertEqual(self.sent(), ["one\ntwohello"])
        self.assertEqual(session.composer.text(), "hi")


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

    def test_the_send_after_the_paste_carries_the_block_once(self) -> None:
        session = self.session(marks=False)
        self.arrival(session, "first line" + RETURN + "second line")
        self.assert_nothing_sent(session)

        self.arrival(session, RETURN)
        self.assertTrue(session.wait_for_idle(30))
        self.assertEqual(self.sent(), ["first line\nsecond line"])
        self.assertEqual(session.composer.text(), "")

    def test_the_send_right_after_a_marked_paste_is_the_owners_send(self) -> None:
        session = self.session()
        # The owner's own Enter is the next thing the terminal hands over once
        # the marked paste is through: it sends and waits for nothing else.
        self.keyboard.reads.extend([pasted("one\ntwo"), RETURN])
        for key in session.read_keys():
            session.dispatch(key)
        self.assertEqual(session.composer.text(), "one\ntwo")
        self.assert_nothing_sent(session)

        for key in session.read_keys():
            session.dispatch(key)
        self.assertTrue(session.wait_for_idle(30))
        self.assertEqual(self.sent(), ["one\ntwo"])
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

    def test_an_enter_followed_by_more_typing_still_sends(self) -> None:
        # The Enter and the keys pressed right after it reach the session in
        # one read when it was busy drawing. The terminal marks a paste as a
        # paste, so none of this is a line of one: the Enter sends what was
        # typed, exactly as it did before a paste was ever inserted.
        session = self.session()
        self.arrival(session, "hello" + RETURN + "hi")
        self.assertTrue(session.wait_for_idle(30))
        self.assertEqual(self.sent(), ["hello"])
        self.assertEqual(session.composer.text(), "hi")

    def test_an_enter_followed_by_an_editing_key_still_sends(self) -> None:
        session = self.session()
        self.arrival(session, "hello" + RETURN + LEFT)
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


class PasteWhileAReplyArrivesTest(PasteCase):
    """A paste made while the client waits for an answer waits for the next one."""

    def test_a_paste_during_a_reply_is_not_sent_with_that_exchange(self) -> None:
        # The engine answers slowly, so the paste lands while the reply runs.
        self.script([{"sleep": 0.6}, {"text": "answered"}, {"final": {"ok": True}}])
        session = self.session()
        self.arrival(session, "hello")
        self.arrival(session, RETURN)
        self.assertTrue(session.active, "the request never started")

        block = "first line\nsecond line"
        self.arrival(session, pasted(block))
        self.assertEqual(session.composer.text(), block)
        self.assertTrue(session.wait_for_idle(30))
        self.assertEqual(self.sent(), ["hello"])
        self.assertEqual(session.composer.text(), block)

        self.arrival(session, RETURN)
        self.assertTrue(session.wait_for_idle(30))
        self.assertEqual(len(self.sent()), 2)
        self.assertTrue(self.sent()[1].startswith(block))
        self.assertEqual(session.composer.text(), "")


class Client:
    """The real client, started on an ordinary terminal the way the owner starts it.

    The terminal answers the client's question about the paste marking the way
    the terminal of the environment does: ``paste_mode`` is the state it reports,
    ``1`` for a terminal that marks every pasted block and ``0`` for one that
    does not know the marking and so gives no separate signal for a paste.
    ``paste_mode=None`` is a terminal that does not know the question either and
    never answers it.
    """

    def __init__(
        self, size=(30, 80), env=None, cwd=None, paste_mode=1
    ) -> None:
        self.master, self.slave = pty.openpty()
        fcntl.ioctl(
            self.slave,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", size[0], size[1], 0, 0),
        )
        self.process = subprocess.Popen(
            [sys.executable, "-m", "forgel_code"],
            cwd=str(cwd if cwd is not None else ROOT),
            env=dict(os.environ if env is None else env),
            stdin=self.slave,
            stdout=self.slave,
            stderr=self.slave,
            start_new_session=True,
            close_fds=True,
        )
        self.buffer = ""
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.paste_mode = paste_mode
        self.answered = False

    def send(self, text: str) -> None:
        os.write(self.master, text.encode("utf-8"))

    def answer(self) -> None:
        """Answer the client's question about the paste marking, as a terminal does."""
        if self.answered or self.paste_mode is None or PASTE_QUERY not in self.buffer:
            return
        self.answered = True
        self.send("\x1b[?2004;%d$y" % self.paste_mode)

    def drain(self) -> None:
        """Take what the terminal has written so far, without waiting for more."""
        while True:
            ready, _writable, _failed = select.select([self.master], [], [], 0)
            if not ready:
                self.answer()
                return
            try:
                data = os.read(self.master, 65536)
            except OSError:  # pragma: no cover - the client went away
                return
            if not data:  # pragma: no cover - the client went away
                return
            self.buffer += self.decoder.decode(data)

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
            self.answer()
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
    """The client itself, on an ordinary terminal, as the owner starts it.

    The real client is started on a pseudo-terminal: it reads single keys in its
    own raw mode and draws its own screen, so the observation is the client's own
    terminal handling and its own input window. A paste that sends, a line of a
    pasted block that is lost and an Enter of the owner that stops sending are
    seen here and fail the run.
    """

    def start(self, paste_mode=1) -> "Client":
        """Start the real client and wait for its input line."""
        client = Client(paste_mode=paste_mode)
        self.addCleanup(client.close)
        client.read_until(
            lambda shown: interactive.PROMPT in shown,
            "the session never showed its input line",
        )
        self.assertTrue(
            PASTE_QUERY in client.buffer,
            "the client never asked whether a paste is marked",
        )
        if paste_mode is not None:
            self.assertTrue(client.answered, "the terminal never answered the question")
        return client

    def assert_waits_for_nothing(self, client: "Client") -> None:
        """The paste alone asked the engine for nothing and produced no answer."""
        self.assertEqual(self.sent(), [], "the paste sent a message")
        self.assertNotIn("answered", client.buffer, "the paste produced an answer")

    def test_a_pasted_block_fills_the_window_and_waits_for_the_owner(self) -> None:
        client = self.start()
        self.assertIn(PASTE_ON, client.buffer, "the terminal was not asked to mark a paste")

        block = "first line\nsecond line\nthird line"
        client.send(pasted(block))
        client.read_until(
            lambda shown: all(line in shown for line in block.split("\n")),
            "the pasted lines never arrived in the input window",
        )
        self.assert_waits_for_nothing(client)

        client.send(RETURN)
        client.read_until(
            lambda _shown: self.sent() == [block],
            "the pasted block never reached the engine as one message",
        )
        self.assertEqual(self.sent(), [block])

    def test_a_block_that_ends_with_a_break_waits_for_the_owner(self) -> None:
        client = self.start()
        block = "a paragraph pasted whole\n"
        client.send(pasted(block))
        client.read_until(
            lambda shown: "a paragraph pasted whole" in shown,
            "the pasted line never arrived in the input window",
        )
        self.assert_waits_for_nothing(client)

        client.send(RETURN)
        client.read_until(
            lambda _shown: self.sent() == [block],
            "the block that ends with a break never reached the engine",
        )
        self.assertEqual(self.sent(), [block])

    def test_a_pasted_line_is_edited_before_it_is_sent(self) -> None:
        client = self.start()
        client.send(pasted("one\ntwo\nthree"))
        client.read_until(
            lambda shown: "three" in shown,
            "the pasted lines never arrived in the input window",
        )
        # The caret walks back into an earlier pasted line and the owner types.
        client.send(UP)
        client.send("!")
        client.read_until(
            lambda shown: "two!" in shown,
            "the typed character never appeared inside the pasted line",
        )
        self.assert_waits_for_nothing(client)

        client.send(RETURN)
        client.read_until(
            lambda _shown: self.sent() == ["one\ntwo!\nthree"],
            "the edited block never reached the engine",
        )
        self.assertEqual(self.sent(), ["one\ntwo!\nthree"])

    def test_a_large_block_of_long_lines_arrives_complete(self) -> None:
        client = self.start()
        block = "\n".join("line %d " % index + "z" * 300 for index in range(40))
        client.send(pasted(block))
        client.read_until(
            lambda shown: "line 39 " in shown,
            "the pasted lines never arrived in the input window",
        )
        self.assert_waits_for_nothing(client)

        client.send(RETURN)
        client.read_until(
            lambda _shown: self.sent() == [block],
            "the large block did not reach the engine whole",
        )
        self.assertEqual(self.sent(), [block])

    def test_nothing_pasted_still_moves_and_sends_as_before(self) -> None:
        client = self.start()
        for character in "hello":
            client.send(character)
        client.read_until(lambda shown: "hello" in shown, "the typed text never appeared")
        client.send(LEFT)
        client.send("X")
        client.read_until(lambda shown: "hellXo" in shown, "the arrow never moved the caret")
        self.assertEqual(self.sent(), [])

        client.send(RETURN)
        client.read_until(
            lambda _shown: self.sent() == ["hellXo"],
            "the owner's Enter never carried the typed text out",
        )
        self.assertEqual(self.sent(), ["hellXo"])

    def test_an_enter_followed_by_more_typing_still_sends(self) -> None:
        # The Enter and the keys pressed right after it reach the client in one
        # read when it was busy drawing. The terminal marks pastes as pastes, so
        # the Enter stays the owner's send and the keys after it stay in the
        # input window for the next message.
        client = self.start()
        client.send("hello" + RETURN + "hi")
        client.read_until(
            lambda _shown: self.sent() == ["hello"],
            "the owner's Enter stopped carrying the typed text out",
        )
        self.assertEqual(self.sent(), ["hello"])
        client.read_until(
            lambda shown: interactive.PROMPT + "hi" in shown,
            "the keys after the send never reached the input window",
        )
        self.assertEqual(self.sent(), ["hello"])

    def test_without_a_paste_signal_the_lines_fill_the_window(self) -> None:
        # A terminal that does not know the paste marking cannot be told apart
        # from typing: its text arrives as ordinary keystrokes.
        client = self.start(paste_mode=0)
        lines = ["first line", "second line", "third line"]
        client.send(RETURN.join(lines))
        client.read_until(
            lambda shown: all(line in shown for line in lines),
            "the pasted lines never arrived in the input window",
        )
        self.assert_waits_for_nothing(client)

        # This terminal gives no signal that tells a paste from typing, so the
        # break the owner presses after the text is the send.
        client.send(RETURN)
        client.read_until(
            lambda _shown: self.sent() == ["\n".join(lines)],
            "the pasted text never reached the engine",
        )
        self.assertEqual(self.sent(), ["\n".join(lines)])

    def test_a_terminal_that_never_answers_gets_the_lines_as_content(self) -> None:
        # A terminal that knows neither the marking nor the question answers
        # nothing at all: the client never learns that a paste is marked, so the
        # line breaks of what arrived together are lines of the text and the
        # text waits in the input window instead of going out.
        client = self.start(paste_mode=None)
        lines = ["first line", "second line", "third line"]
        client.send(RETURN.join(lines))
        client.read_until(
            lambda shown: all(line in shown for line in lines),
            "the pasted lines never arrived in the input window",
        )
        self.assert_waits_for_nothing(client)
        self.assertIn(
            interactive.PROMPT + "first line",
            client.buffer,
            "the pasted text never filled the input window",
        )

        client.send(RETURN)
        client.read_until(
            lambda _shown: self.sent() == ["\n".join(lines)],
            "the composed text never reached the engine",
        )
        self.assertEqual(self.sent(), ["\n".join(lines)])


# The engine the client really runs with, when one is installed. A terminal run
# over it is the whole product stack: the client starts that engine itself,
# exactly as the owner's session starts it, and nothing of the engine is stood in
# for. A message the owner sends in a place that belongs to no project is refused
# by the engine itself, so pressing Enter proves the message reached the engine
# without any model being asked.
INSTALLED_ENGINE = shutil.which("forgel")


class RealEngineTerminalTest(unittest.TestCase):
    """The real client in a real terminal, over the engine it really runs.

    The client is started on a pseudo-terminal exactly as the owner starts it,
    and the engine it talks to is the installed Forgel engine rather than a
    stand-in. Every observation is read from what the terminal showed. A paste
    that sends, a line of a pasted block that is lost and an Enter of the owner
    that stops sending fail these runs.
    """

    def setUp(self) -> None:
        if not INSTALLED_ENGINE:
            self.skipTest("no Forgel engine is installed to run against")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.env = dict(os.environ)
        self.env.pop("NO_COLOR", None)
        self.env.update(
            {
                "HOME": str(self.home),
                "FORGEL_CODE_HOME": str(self.home / "config"),
                "FORGEL_ENGINE": INSTALLED_ENGINE,
                "TERM": "xterm-256color",
            }
        )
        self.addCleanup(self.stop_daemon)

    def stop_daemon(self) -> None:
        """Stop the local daemon the client started for this run."""
        try:
            subprocess.run(
                [INSTALLED_ENGINE, "daemon", "--stop", "--json"],
                env=self.env,
                capture_output=True,
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    def start(self) -> "Client":
        """Start the real client over the real engine, ready for a message."""
        client = Client(env=self.env)
        self.addCleanup(client.close)
        client.read_until(
            lambda shown: interactive.PROMPT in shown
            and "state: ready for the next message" in shown,
            "the session never became ready for a message",
            timeout=120.0,
        )
        self.assertIn(
            "Forgel Code " + CLIENT_VERSION,
            client.buffer,
            "the run is not the client under test",
        )
        return client

    def paste(self, client: "Client", block: str, size: int = 1024) -> None:
        """Paste a block the way a terminal hands a large one over."""
        data = pasted(block)
        for start in range(0, len(data), size):
            client.send(data[start:start + size])
            client.drain()

    @staticmethod
    def sent_message(shown: str, first_line: str) -> str:
        """What the terminal shows after the message the owner sent, if it did."""
        index = shown.find("you " + first_line)
        return "" if index < 0 else shown[index:]

    @classmethod
    def refused_by_engine(cls, shown: str, first_line: str) -> bool:
        """The sent message reached the engine and was refused by it.

        A failure to reach the daemon at all is not the engine refusing the
        message, so it never counts as the message having reached the engine.
        """
        sent = cls.sent_message(shown, first_line)
        return (
            "failed:" in sent
            and "the Forgel daemon is unavailable" not in sent
        )

    def assert_waits_for_the_owner(
        self, client: "Client", first_line: str, since: int
    ) -> None:
        """The paste alone sent nothing and left no answer to wait for."""
        after = client.buffer[since:]
        self.assertNotIn(
            "you " + first_line, after, "the paste sent the message itself"
        )
        self.assertNotIn(
            "state: the agent is working",
            after,
            "the paste left the client waiting for an answer",
        )
        self.assertIn(
            "state: ready for the next message",
            client.buffer,
            "the client stopped being ready for the next message",
        )

    def test_a_pasted_block_waits_and_goes_out_once_the_owner_sends_it(self) -> None:
        client = self.start()
        since = len(client.buffer)
        block = "first line\nsecond line\nthird line"
        self.paste(client, block)
        client.read_until(
            lambda shown: all(line in shown for line in block.split("\n")),
            "the pasted lines never arrived in the input window",
        )
        self.assert_waits_for_the_owner(client, "first line", since)

        client.send(RETURN)
        shown = client.read_until(
            lambda shown: self.refused_by_engine(shown, "first line"),
            "the message the owner sent never reached the engine",
        )
        sent = self.sent_message(shown, "first line")
        self.assertEqual(
            shown.count("you first line"), 1, "more than one message went out"
        )
        self.assertIn("second line", sent)
        self.assertIn("third line", sent)

    def test_a_block_that_ends_with_a_break_waits_for_the_owner(self) -> None:
        client = self.start()
        since = len(client.buffer)
        block = "a paragraph pasted whole\n"
        self.paste(client, block)
        client.read_until(
            lambda shown: "a paragraph pasted whole" in shown,
            "the pasted line never arrived in the input window",
        )
        self.assert_waits_for_the_owner(client, "a paragraph pasted whole", since)

        client.send(RETURN)
        shown = client.read_until(
            lambda shown: self.refused_by_engine(
                shown, "a paragraph pasted whole"
            ),
            "the paste that ends with a break never reached the engine once",
        )
        self.assertEqual(shown.count("you a paragraph pasted whole"), 1)

    def test_a_pasted_line_is_edited_before_it_is_sent(self) -> None:
        client = self.start()
        since = len(client.buffer)
        self.paste(client, "one\ntwo\nthree")
        client.read_until(
            lambda shown: "three" in shown,
            "the pasted lines never arrived in the input window",
        )
        client.send(UP)
        client.send("!")
        client.read_until(
            lambda shown: "two!" in shown,
            "the typed character never appeared inside the pasted line",
        )
        self.assert_waits_for_the_owner(client, "one", since)

        client.send(RETURN)
        shown = client.read_until(
            lambda shown: self.refused_by_engine(shown, "one"),
            "the edited block never reached the engine",
        )
        sent = self.sent_message(shown, "one")
        self.assertIn("two!", sent)
        self.assertIn("three", sent)
        self.assertEqual(shown.count("you one"), 1)

    def test_a_large_block_of_long_lines_arrives_complete(self) -> None:
        client = self.start()
        since = len(client.buffer)
        lines = ["line %d " % index + "z" * 200 for index in range(30)]
        self.paste(client, "\n".join(lines))
        client.read_until(
            lambda shown: "line 29 " in shown,
            "the pasted lines never arrived in the input window",
        )
        self.assert_waits_for_the_owner(client, "line 0 ", since)

        client.send(RETURN)
        shown = client.read_until(
            lambda shown: self.refused_by_engine(shown, "line 0 "),
            "the large block never reached the engine",
            timeout=120.0,
        )
        sent = self.sent_message(shown, "line 0 ")
        self.assertIn("line 15 ", sent)
        self.assertIn("line 29 ", sent)

    def test_nothing_pasted_still_moves_and_sends_as_before(self) -> None:
        client = self.start()
        since = len(client.buffer)
        for character in "hello":
            client.send(character)
        client.read_until(lambda shown: "hello" in shown, "the typed text never appeared")
        client.send(LEFT)
        client.send("X")
        client.read_until(lambda shown: "hellXo" in shown, "the arrow never moved the caret")
        self.assert_waits_for_the_owner(client, "hellXo", since)

        client.send(RETURN)
        shown = client.read_until(
            lambda shown: self.refused_by_engine(shown, "hellXo"),
            "the owner's Enter never carried the typed text out",
        )
        self.assertEqual(shown.count("you hellXo"), 1)


class AskedToMarkPastesTest(unittest.TestCase):
    """The terminal is asked whether it marks a paste, and its word decides.

    A terminal that answers that it does not know the paste marking gives no
    separate signal for a paste; the session works the lines of such a paste out
    of the keystrokes. A terminal that knows the marking marks every pasted
    block, so every key it hands over is the owner's own and none of it is
    taken for a line of anything.
    """

    def terminal(self, reads) -> Terminal:
        out = RecordingScreen()

        class Answering(Terminal):
            def is_tty(self) -> bool:
                return True

            def _read_tty(self, timeout: float = 0.0) -> str:
                return reads.pop(0) if reads else ""

        terminal = Answering(out, out, size=(40, 12))
        terminal.enter()
        self.assertIn(PASTE_QUERY, out.getvalue(), "the terminal was not asked")
        return terminal

    def test_a_terminal_that_knows_the_marking_marks_its_pastes(self) -> None:
        terminal = self.terminal(["\x1b[?2004;1$y"])
        self.assertFalse(terminal.marks_pastes())
        self.assertEqual(terminal.read(), "")
        self.assertTrue(terminal.marks_pastes())

    def test_a_terminal_that_does_not_know_it_gives_no_paste_signal(self) -> None:
        terminal = self.terminal(["\x1b[?2004;0$y"])
        self.assertEqual(terminal.read(), "")
        self.assertFalse(terminal.marks_pastes())

    def test_an_answer_split_over_reads_is_understood_and_carries_no_key(self) -> None:
        terminal = self.terminal(["\x1b[?2004", ";0$y"])
        self.assertEqual(terminal.read(), "")
        self.assertEqual(terminal.read(), "")
        self.assertFalse(terminal.marks_pastes())

    def test_an_unanswered_terminal_is_not_taken_to_mark_pastes(self) -> None:
        # No answer has arrived: the client cannot know a paste is marked, so it
        # makes no such claim and works the lines of what arrived together out
        # of the keystrokes themselves.
        terminal = self.terminal([])
        self.assertFalse(terminal.marks_pastes())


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
