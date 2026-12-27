"""A typed character is displayed at the keystroke, whatever work is in flight.

The session runs its real input loop against a terminal with a real pipe as its
keyboard and a display as its screen. Every keystroke is written into that pipe
and timed until the character it carries is shown in the framed input window;
the background work a state can have in flight — a state read the daemon holds
open, a streaming reply, live work events, a background repaint and a long
transcript on the full screen — runs beside it and must never hold it back.
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import interactive, screen  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from forgel_code.terminal import Terminal  # noqa: E402
from tests.display import Display  # noqa: E402
from tests.fake_daemon import start_daemon  # noqa: E402

# The bound a keystroke must meet from the moment it reaches the client until
# the character is displayed in the input window.
ECHO_BOUND = 0.1
PROMPT = interactive.PROMPT


def wait_for(predicate, timeout: float = 15.0, interval: float = 0.002) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class TerminalOutput(io.StringIO):
    """Output that is a terminal: what is written is drawn on its display."""

    def __init__(self, columns: int = 80, lines: int = 16) -> None:
        super().__init__()
        self.display = Display(columns, lines)
        self._lock = threading.Lock()

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        with self._lock:
            self.display.write(text)
        return len(text)

    def flush(self) -> None:
        return None

    def visible(self) -> str:
        with self._lock:
            return self.display.text()

    def input_frame(self) -> str:
        """The rows of the framed input window, its borders set aside."""
        with self._lock:
            rows = list(self.display.history) + [
                "".join(row) for row in self.display.rows
            ]
        top = None
        for index, row in enumerate(rows):
            if screen.INPUT_TOP_LEFT in row:
                top = index
        if top is None:
            return ""
        body: list = []
        for row in rows[top + 1:]:
            if screen.INPUT_BOTTOM_LEFT in row:
                break
            body.append(row.strip(" " + screen.INPUT_SIDE))
        return "\n".join(body)

    def input_shows(self, typed: str) -> bool:
        """Whether the typed text stands in the input window as one piece."""
        if not typed:
            return PROMPT in self.input_frame()
        compact = " ".join(self.input_frame().split())
        expected = " ".join((PROMPT + typed).split())
        return expected in compact


class PipeInput:
    """A keyboard whose keys the test writes into a pipe."""

    def __init__(self, descriptor: int) -> None:
        self.descriptor = descriptor

    def isatty(self) -> bool:
        return True

    def fileno(self) -> int:
        return self.descriptor


class StateGate:
    """Holds the first real read of one state operation open until released."""

    def __init__(self, *names: str) -> None:
        self.names = set(names)
        self.entered = threading.Event()
        self.release = threading.Event()
        self._held = False

    def check(self, request) -> None:
        if not hasattr(request, "reply"):
            # The daemon's own event snapshots read the fixture without going
            # through a client request.
            return
        if self._held or request.name not in self.names:
            return
        self._held = True
        self.entered.set()
        self.release.wait(15.0)


def state_handler(state: dict, gate: StateGate = None):
    """A daemon whose state the test changes while the session runs."""

    def handler(request) -> bool:
        name = request.name
        if gate is not None:
            gate.check(request)
        if name == "project-for":
            request.result({"ok": True, "project": None})
            return True
        if name == "projects":
            request.result(
                {
                    "ok": True,
                    "projects": list(state.get("projects") or []),
                    "text": str(state.get("projects_text") or ""),
                }
            )
            return True
        if name == "tasks":
            request.result(
                {"ok": True, "tasks": list(state.get("tasks") or [])}
            )
            return True
        if name == "status":
            request.result(
                {
                    "ok": True,
                    "release": state.get("release")
                    or {"version": "0.1.0", "state": "open"},
                }
            )
            return True
        if name == "session":
            request.result(
                {
                    "ok": True,
                    "project": None,
                    "questions": list(state.get("questions") or []),
                }
            )
            return True
        if name == "say":
            action = state.get("say")
            if callable(action):
                action(request)
            else:
                request.result(
                    {"ok": True, "reply": state.get("reply") or "the agent answered"}
                )
            return True
        request.result({"ok": True})
        return True

    return handler


class TypingCase(unittest.TestCase):
    """A session whose keys reach it through its real terminal input loop."""

    columns = 80
    lines = 16

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.saved_env = dict(os.environ)
        self.addCleanup(self.restore_env)
        self.addCleanup(self.finish)

    def restore_env(self) -> None:
        os.environ.clear()
        os.environ.update(self.saved_env)

    def open(self, state: dict = None, gate: StateGate = None):
        self.state = dict(state or {})
        self.daemon = start_daemon(
            self,
            self.home / "engine-home",
            handler=state_handler(self.state, gate),
        )
        os.environ.clear()
        os.environ.update(
            {
                "NO_COLOR": "1",
                "TERM": "xterm-256color",
                "FORGEL_HOME": str(self.daemon.home),
                "FORGEL_CODE_HOME": str(self.home / "config"),
                "FORGEL_CODE_NO_DAEMON": "1",
            }
        )
        read_fd, self.write_fd = os.pipe()
        self.reader_fd = read_fd
        self.input = PipeInput(read_fd)
        self.output = TerminalOutput(self.columns, self.lines)
        self.session = interactive.InteractiveSession(
            Engine("forgel"),
            Session(self.home / "config" / "session.json"),
            self.output,
            self.input,
            terminal=Terminal(
                self.output,
                self.input,
                size=(self.columns, self.lines),
            ),
            place=str(self.home / "place"),
        )
        self.typed = ""
        self.outcome: list = []
        self.session_thread = threading.Thread(
            target=lambda: self.outcome.append(self.session.run()), daemon=True
        )
        self.session_thread.start()
        self.assertTrue(
            wait_for(lambda: PROMPT in self.output.visible()),
            "the session never drew its input window",
        )
        return self.session

    def finish(self) -> None:
        session = getattr(self, "session", None)
        if session is not None:
            session.stopped = True
            try:
                session.stop_feed_worker()
                session.join_state_reader()
            except Exception:
                pass
        write_fd = getattr(self, "write_fd", None)
        if write_fd is not None:
            try:
                os.close(write_fd)
            except OSError:
                pass
            self.write_fd = None
        thread = getattr(self, "session_thread", None)
        if thread is not None:
            thread.join(10)
        read_fd = getattr(self, "reader_fd", None)
        if read_fd is not None:
            try:
                os.close(read_fd)
            except OSError:
                pass
            self.reader_fd = None

    def type_key(self, character: str) -> float:
        """Write one character and measure until it stands in the input window."""
        self.typed += character
        return self.type_until(character, self.typed)

    def typed_text(self) -> str:
        """The text the input window holds after the prompt."""
        frame = self.output.input_frame()
        compact = " ".join(frame.split())
        marker = " ".join(PROMPT.split())
        if marker not in compact:
            return ""
        rest = compact.split(marker, 1)[1]
        return rest.strip()

    def type_until(self, data: str, expected: str) -> float:
        started = time.monotonic()
        os.write(self.write_fd, data.encode("utf-8"))
        shown = wait_for(
            lambda: self.output.input_shows(expected),
            timeout=5.0,
            interval=0.0005,
        )
        elapsed = time.monotonic() - started
        self.assertTrue(
            shown,
            "the typed text %r never appeared in the input window; the window "
            "held %r" % (expected, self.output.input_frame()),
        )
        return elapsed

    def type_quickly(self, text: str, expected: str) -> float:
        self.typed = expected
        started = time.monotonic()
        os.write(self.write_fd, text.encode("utf-8"))
        shown = wait_for(
            lambda: self.output.input_shows(expected),
            timeout=5.0,
            interval=0.0005,
        )
        elapsed = time.monotonic() - started
        self.assertTrue(
            shown,
            "the text %r never appeared in the input window; the window held %r"
            % (expected, self.output.input_frame()),
        )
        return elapsed


class IdleTypingTest(TypingCase):
    def test_a_keystroke_in_an_idle_session_is_displayed_under_the_bound(
        self,
    ) -> None:
        session = self.open()
        self.assertTrue(wait_for(lambda: session.section is not None))
        first = self.type_key("a")
        self.assertLess(
            first,
            ECHO_BOUND,
            "a typed character took %.3fs in an idle session" % first,
        )
        self.assertTrue(self.output.input_shows("a"))
        elapsed = self.type_key(" ")
        self.assertLess(elapsed, ECHO_BOUND)
        self.assertTrue(self.output.input_shows("a "))

    def test_a_sentence_typed_quickly_is_echoed_whole_and_in_order(self) -> None:
        self.open()
        sentence = "hello there, immediate echo"
        elapsed = self.type_quickly(sentence, sentence)
        self.assertLess(
            elapsed,
            ECHO_BOUND,
            "typing the sentence took %.3fs to appear" % elapsed,
        )
        self.assertEqual(self.typed_text(), sentence)


class BackgroundStateReadTest(TypingCase):
    def test_typing_is_displayed_while_a_state_read_is_held_open(self) -> None:
        gate = StateGate("projects")
        self.addCleanup(gate.release.set)
        self.open(
            {"projects_text": "engine report: the daemon is ready"},
            gate=gate,
        )
        self.assertTrue(
            gate.entered.wait(5),
            "the background state read never reached the daemon",
        )
        session = self.session
        sentence = "typed while the read is open"
        typed = ""
        for character in sentence:
            typed += character
            elapsed = self.type_key(character)
            self.assertFalse(
                gate.release.is_set(),
                "the held state read was released before the character",
            )
            self.assertLess(
                elapsed,
                ECHO_BOUND,
                "the character %r waited %.3fs on the state read"
                % (character, elapsed),
            )
            self.assertTrue(self.output.input_shows(typed))
        # A sentence sent in one burst during the same read stays whole and in
        # order as well.
        burst = " also sent whole"
        burst_elapsed = self.type_quickly(burst, sentence + burst)
        self.assertFalse(gate.release.is_set())
        self.assertLess(
            burst_elapsed,
            ECHO_BOUND,
            "a burst typed beside the state read took %.3fs" % burst_elapsed,
        )
        # The read was still open the whole time the sentence was typed.
        self.assertFalse(gate.release.is_set())
        self.assertEqual(self.typed_text(), sentence + burst)
        self.assertNotIn(
            "engine report: the daemon is ready",
            self.output.visible(),
            "the held read returned before it was released",
        )

        # Once the held read returns, the work it carries reaches the screen.
        gate.release.set()
        self.assertTrue(
            wait_for(
                lambda: "engine report: the daemon is ready"
                in self.output.visible()
            ),
            "the state the read returned never reached the screen",
        )
        self.assertTrue(self.output.input_shows(sentence + burst))


class StreamingAndLiveWorkTest(TypingCase):
    def test_typing_during_a_streaming_reply_and_live_events_meets_the_bound(
        self,
    ) -> None:
        started = threading.Event()
        release = threading.Event()

        def say(request) -> None:
            request.output({"kind": "text", "text": "the reply begins "})
            request.output(
                {
                    "kind": "action",
                    "tool": "read_file",
                    "target": "src/app.py",
                    "state": "running",
                    "id": "a-1",
                }
            )
            started.set()
            # Keep streaming pieces while the owner types beside them.
            count = 0
            request.output({"kind": "text", "text": "piece 0 "})
            while not release.wait(0.005):
                count += 1
                request.output({"kind": "text", "text": "piece %d " % count})
            request.output({"kind": "text", "text": "and the reply ends"})
            request.result({"ok": True})

        self.addCleanup(release.set)
        self.open(
            {
                "tasks": [
                    {"id": "t-1", "state": "running", "title": "open the entry point"}
                ],
                "release": {
                    "version": "0.1.0",
                    "state": "running",
                    "stage": "audit",
                },
                "say": say,
            }
        )
        # Start a request through the real terminal: the answer stays open.
        os.write(self.write_fd, b"go\r")
        self.assertTrue(
            wait_for(lambda: "the reply begins" in self.output.visible()),
            "the streaming reply never began",
        )
        self.assertTrue(started.wait(5))
        # Move the live work while the reply is still streaming.
        self.state["tasks"] = [
            {"id": "t-1", "state": "done", "title": "open the entry point"},
            {"id": "t-2", "state": "running", "title": "record the decision"},
        ]
        self.state["release"] = {
            "version": "0.1.0",
            "state": "running",
            "stage": "finalize",
        }
        sentence = "within the bound"
        typed = ""
        for character in sentence:
            typed += character
            elapsed = self.type_key(character)
            self.assertFalse(
                release.is_set(),
                "the streaming reply ended before the character was shown",
            )
            self.assertLess(
                elapsed,
                ECHO_BOUND,
                "the character %r waited %.3fs on the streaming reply"
                % (character, elapsed),
            )
            self.assertTrue(self.output.input_shows(typed))
        self.assertEqual(self.typed_text(), sentence)
        self.assertIn("piece 0", self.output.visible())
        # The live work event reached the screen while the reply streamed on.
        self.assertTrue(
            wait_for(
                lambda: "in progress: t-2 record the decision"
                in self.output.visible()
            ),
            "the live work event never reached the screen",
        )
        # The indicator of the in-flight action is on the screen beside it.
        self.assertIn("read_file", self.output.visible())

        release.set()
        self.assertTrue(
            wait_for(lambda: "and the reply ends" in self.output.visible()),
            "the streaming reply never finished on the screen",
        )
        self.assertTrue(self.output.input_shows(sentence))
        self.assertEqual(self.typed_text(), sentence)


class LongTranscriptTest(TypingCase):
    columns = 80
    lines = 12

    def test_typing_on_a_full_screen_does_not_grow_with_the_rows(self) -> None:
        def measure(rows: int) -> float:
            self.tearDown_cleanup()
            self.home = Path(tempfile.mkdtemp(dir=self.tmp.name))
            session = self.open()
            # A finished transcript of many rows above the input window.
            for index in range(rows):
                session.composition.add_owner("question %05d" % index)
                session.composition.add_answer(screen.DONE)
                session.composition.append_text("answer %05d" % index)
            session.paint()
            best = 5.0
            typed = ""
            for index in range(5):
                character = "abcdefghij"[index]
                typed += character
                best = min(best, self.type_key(character))
            self.assertTrue(self.output.input_shows(typed))
            return best

        small = measure(5)
        large = measure(1500)
        self.assertLess(
            small,
            ECHO_BOUND,
            "a keystroke on a small transcript took %.3fs" % small,
        )
        self.assertLess(
            large,
            ECHO_BOUND,
            "a keystroke on a full-screen transcript took %.3fs" % large,
        )
        self.assertLess(
            large,
            small + 0.05,
            "the echo time grew from %.3fs to %.3fs with the rows already "
            "displayed" % (small, large),
        )

    def test_typing_beside_a_long_live_answer_meets_the_bound(self) -> None:
        session = self.open()
        # A long live answer on the screen: rendering it grows with its length,
        # so a keystroke must not render it at all.
        long_answer = "\n".join(
            "row %05d of a long answer with *markdown* and `code`" % index
            for index in range(6000)
        )
        session.composition.add_answer(screen.LIVE)
        session.composition.append_text(long_answer)
        session.paint()
        self.assertIn("row 05999", self.output.visible())
        sentence = "fast beside a long answer"
        typed = ""
        for character in sentence:
            typed += character
            elapsed = self.type_key(character)
            self.assertLess(
                elapsed,
                ECHO_BOUND,
                "the character %r beside a long answer took %.3fs"
                % (character, elapsed),
            )
            self.assertTrue(self.output.input_shows(typed))
        self.assertEqual(self.typed_text(), sentence)

    def tearDown_cleanup(self) -> None:
        session = getattr(self, "session", None)
        if session is not None:
            session.stopped = True
            try:
                session.stop_feed_worker()
                session.join_state_reader()
            except Exception:
                pass
        write_fd = getattr(self, "write_fd", None)
        if write_fd is not None:
            try:
                os.close(write_fd)
            except OSError:
                pass
            self.write_fd = None
        thread = getattr(self, "session_thread", None)
        if thread is not None:
            thread.join(10)
        read_fd = getattr(self, "reader_fd", None)
        if read_fd is not None:
            try:
                os.close(read_fd)
            except OSError:
                pass
            self.reader_fd = None
        self.session = None


class BackgroundRepaintTest(TypingCase):
    def hold_render(self, marker: str):
        """Hold any rendering of a text carrying ``marker`` until released."""
        entered = threading.Event()
        release = threading.Event()
        original = screen.reply_lines

        def wrapped(text, width, style):
            if marker in text and not release.is_set():
                entered.set()
                release.wait(15)
            return original(text, width, style)

        screen.reply_lines = wrapped
        self.addCleanup(setattr, screen, "reply_lines", original)
        self.addCleanup(release.set)
        return entered, release

    def test_typing_is_displayed_while_a_background_repaint_is_held_open(
        self,
    ) -> None:
        session = self.open()
        entered, release = self.hold_render("HELD_BACKGROUND_REPAINT")
        session.composition.add_answer(screen.DONE)
        session.composition.append_text(
            "HELD_BACKGROUND_REPAINT " + " ".join("word" for _ in range(400))
        )
        repaint = threading.Thread(target=session.paint, daemon=True)
        repaint.start()
        self.assertTrue(
            entered.wait(5),
            "the background repaint never reached its rendering",
        )

        elapsed = self.type_key("k")
        self.assertFalse(
            release.is_set(),
            "the held background repaint finished before the character",
        )
        self.assertLess(
            elapsed,
            ECHO_BOUND,
            "a keystroke waited %.3fs on a background repaint" % elapsed,
        )
        self.assertTrue(self.output.input_shows("k"))

        release.set()
        repaint.join(10)
        self.assertTrue(
            wait_for(lambda: "HELD_BACKGROUND_REPAINT" in self.output.visible()),
            "the background repaint never reached the screen",
        )
        self.assertEqual(
            self.output.visible().count("HELD_BACKGROUND_REPAINT"),
            1,
            "the background repaint wrote its entry twice",
        )
        self.assertTrue(self.output.input_shows("k"))

    def test_typing_is_displayed_while_a_background_state_update_is_held(
        self,
    ) -> None:
        session = self.open()
        session.begin_indicator()
        entered, release = self.hold_render("HELD_UPDATE_ANSWER")
        session.composition.add_answer(screen.DONE)
        session.composition.append_text(
            "HELD_UPDATE_ANSWER " + " ".join("word" for _ in range(400))
        )

        def update() -> None:
            session.update_indicator("read_file src/app.py")
            session.sync_work()
            session.paint()

        updating = threading.Thread(target=update, daemon=True)
        updating.start()
        self.assertTrue(
            entered.wait(5),
            "the background state update never reached its repaint",
        )
        elapsed = self.type_key("u")
        self.assertFalse(release.is_set())
        self.assertLess(
            elapsed,
            ECHO_BOUND,
            "a keystroke waited %.3fs on a background state update" % elapsed,
        )
        self.assertTrue(self.output.input_shows("u"))

        release.set()
        updating.join(10)
        self.assertTrue(
            wait_for(lambda: "HELD_UPDATE_ANSWER" in self.output.visible()),
            "the background state update never reached the screen",
        )
        self.assertIn("read_file", self.output.visible())
        self.assertTrue(self.output.input_shows("u"))


if __name__ == "__main__":
    unittest.main()
