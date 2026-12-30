"""The whole-session delivery proof: the installed client on an ordinary terminal.

One continuous session covers every owner-visible behaviour the release audit
has to see, and fails when any of them is withdrawn:

* an answer that arrives while the input line stays usable, with the message
  typed during it handled afterwards in the same session;
* the agent's actions in the order they happened, each with what it acted on and
  how it ended, a started entry settling into its outcome and an unfinished one
  marked as not completed;
* a proposed change shown as one diff per affected file, decided with one key
  inside the session, with a rejection applying nothing;
* a reply drawn as marked-up text: a heading, a list, emphasis, inline code, a
  fenced code block, a table and a quote;
* the conversation restored after the client is started again in the same
  working place and continued with its earlier turns, while another working
  place keeps its own conversation;
* a project taken from the startup folder, resumed inside that session: the
  resume is accepted, everything shown as resumed state is that project's, no
  invalid-request rejection appears anywhere in the session, and a resume the
  engine refuses is stated in plain words while the session stays usable and
  the terminal is given back as it was found;
* the running work and its progress: the task being worked on and the stage a
  release has reached are named in the working-state section while the request
  runs, follow the work as it moves, keep the section in its place and its two
  rows, and settle on the outcome the work reached — while scrolling and typing
  keep writing nothing outside that section and the input line;
* the caret over a long message: Down and Up walk every row the input window
  draws the message in, reach the end and the beginning of the text, edit the
  text past the wrap, and keep the message while a submitted one could be
  recalled — at the width the window is drawn with and again once it is redrawn
  at another width;
* the agent's questions: a question already waiting when the session opens,
  drawn from the state the session reads at its first moment with no request
  sent; one question shown with its prompt, its ready-made
  answers with their explanations and a free-text answer while the request that
  asked it still runs, its answer delivered to exactly that question — picked
  from the answers or typed instead; three questions waiting at once, named by
  one identifier as an engine may name a whole set, shown as one ordered list
  that states which one is being answered and how many still wait, each answered
  in turn with only its own decision delivered and the others left waiting; a
  question that accepts several answers with entries markable together and
  typed words delivered beside them; a request that printed its own answer and
  still reads its input for a question it asked, answered in the engine's own
  record after that answer; and a question a finished request left
  unanswered, still shown and still waiting with no request in flight, whose
  answer is delivered nowhere and recorded against no other question;
* the two project modes: with no project set the report the session opens with
  and the report a request produces both show the work of every project, the
  daemon's own message appears whatever project it belongs to, a change of one
  project's work leaves the other projects' messages and the earlier report
  where they were, and the session still states that no project is set, while
  with a project set from the startup folder only that project's messages
  appear and a message of another project or of no project at all never does.

The client under test is the copy the real ``install.sh`` installed for ordinary
use. It is started by name from a working place unrelated to the source tree, on
a pseudo-terminal — the ordinary terminal the owner starts it from — and every
observation is read from what that terminal showed, never from the client's
internals. The engine is the project's stand-in for the recorded engine contract
(``tests/delivery_engine.py``); the engine side is not what this proof is about.
"""

from __future__ import annotations

import codecs
import fcntl
import importlib.util
import itertools
import json
import os
import pty
import queue
import shlex
import struct
import subprocess
import sys
import termios
import threading
import time
import unittest
from pathlib import Path

from forgel_code import screen
from tests.display import Display
from tests.fake_daemon import start_daemon
from tests.test_install import ROOT, _run
from tests.test_release_audit_installed import InstalledCase

# The stand-in engine, run as a child process exactly like the real executable.
ENGINE = Path(__file__).resolve().parent / "delivery_engine.py"

# The engine version the observed session ran against.
ENGINE_VERSION = "0.5.0"

# What the owner sees: the client's prompt and the titles of its four areas.
PROMPT = "forgel> "
DIALOG_TITLE = "── dialog"
ANSWER_TITLE = "── answer"
STATE_TITLE = "── state"

# The constructs a marked-up reply is drawn as, and the markup that must not be
# shown once it is drawn.
HEADING_MARK = "▌ "
BULLET = "• "
QUOTE_MARK = "│"
FENCE_OPEN = "┌"
FENCE_CLOSE = "└"
TABLE_BAR = "│"
TABLE_CROSS = "┼"

# The keys a reader of the screen uses: the terminal pages and the session's own
# interrupt.
PAGE_UP = "\x1b[5~"
PAGE_DOWN = "\x1b[6~"
INTERRUPT = "\x1b"

# The keys that move the caret over the message being composed.
UP = "\x1b[A"
DOWN = "\x1b[B"
LEFT = "\x1b[D"
KILL_TO_START = "\x15"
EOF = "\x04"

# The key that marks one entry of a question that accepts several answers.
TAB = "\t"

# How the working-state section begins a row, whatever it is saying.
SECTION_PREFIXES = (
    "in progress: ",
    "completed ",
    "queued ",
    "release stage: ",
    "no task in progress",
    "no project selected",
    "failed: ",
    "interrupted: ",
    "the work failed",
    "the work was interrupted",
)

# How long the proof waits for one visible step before it fails.
WAIT = 60.0

# How long a check waits for the question state it asserts, and how often it
# reads it again. A state that is already there is taken at once; one that never
# appears fails the check at this limit instead of passing quietly or waiting
# without end.
QUESTION_STATE_WAIT = 20.0
QUESTION_STATE_INTERVAL = 0.02

_DELIVERY_MODULES = itertools.count()


class _DeliveryInterrupted(Exception):
    """The owner stopped the request while its scenario was running."""


class _DeliveryOutput:
    """Turn the scenario's emitted objects into daemon output and result frames."""

    def __init__(self, request) -> None:
        self.request = request
        self.buffer = ""
        self.terminal_sent = False

    def write(self, text: str) -> int:
        self.buffer += text
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            if line.strip() and not self.terminal_sent:
                self._emit(json.loads(line))
        return len(text)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        return None

    def _emit(self, payload) -> None:
        if "ok" in payload:
            self.terminal_sent = True
            if self.request.name == "command":
                self.request.send_frame(
                    {
                        "type": "output",
                        "stream": "stdout",
                        "data": json.dumps(payload, ensure_ascii=False),
                    }
                )
                self.request.result(
                    {"exit_code": 0 if payload.get("ok") is not False else 1}
                )
                return
            if payload.get("ok") is False:
                error = payload.get("error")
                if isinstance(error, dict):
                    code = str(error.get("code") or "operation_failed")
                    message = str(error.get("message") or "")
                    extras = {
                        key: value
                        for key, value in error.items()
                        if key not in ("code", "message")
                    }
                    self.request.error(code, message, **extras)
                else:
                    self.request.error(
                        "operation_failed", str(error or "the request failed")
                    )
            else:
                self.request.result(dict(payload))
            return
        try:
            self.request.output(dict(payload))
        except OSError:
            pass


class _DeliveryInput:
    """Feed the owner's answers to the scenario that waits for its input."""

    def __init__(self, request) -> None:
        self.request = request

    def stopped(self) -> bool:
        """Whether the owner stopped the request the scenario runs for."""
        return self.request.interrupted.is_set()

    def readline(self) -> str:
        if not self.request.answerable:
            return ""
        while True:
            if self.request.interrupted.is_set():
                raise _DeliveryInterrupted()
            try:
                data = self.request.inputs.get(timeout=0.05)
            except queue.Empty:
                continue
            if data == "\x00EOF\x00":
                return ""
            return data if data.endswith("\n") else data + "\n"


def _load_delivery(env: dict):
    """Load a fresh delivery scenario bound to one session's environment."""
    name = "delivery_session_%d" % next(_DELIVERY_MODULES)
    spec = importlib.util.spec_from_file_location(name, ENGINE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ENV = env
    module.VERSION = env.get("DELIVERY_ENGINE_VERSION", "0.5.0")
    module.LIVE = env.get("DELIVERY_LIVE_STATE") or ""
    module.QUESTIONS = env.get("DELIVERY_QUESTIONS") or ""
    module.PROJECTS = env.get("DELIVERY_PROJECTS") or ""
    return module


def _delivery_argv(name: str, params: dict) -> list:
    if name == "command":
        return [str(item) for item in params.get("argv") or []] + ["--json"]
    argv = [name]
    project = params.get("project")
    if name == "say":
        argv.extend(["--text", str(params.get("text") or "")])
    elif name == "answer":
        if params.get("question_id"):
            argv.extend(["--question", str(params["question_id"])])
        for option in params.get("options") or []:
            argv.extend(["--option", str(option)])
        if params.get("text"):
            argv.extend(["--text", str(params["text"])])
    elif name == "project-for":
        argv.append(str(params.get("folder") or ""))
    elif name == "use":
        argv.append(str(project or ""))
        argv.append("--json")
        return argv
    if project and name in ("say", "tasks", "status", "session", "answer", "plan"):
        argv.extend(["--project", str(project)])
    argv.append("--json")
    return argv


def delivery_handler(env: dict):
    """A daemon handler running the delivery scenario with one session's env."""

    def handler(request) -> bool:
        delivery = _load_delivery(env)
        output = _DeliveryOutput(request)
        delivery.OUT = output
        delivery.IN = _DeliveryInput(request)
        delivery.REQUEST_PROJECT = str(request.params.get("project") or "")
        if request.name == "say" and "wait for the lock" in str(
            request.params.get("text") or ""
        ):
            # Stopping the work ends it: the engine stops reporting a running
            # task before the stop reaches the client, so a read made as the
            # work ends sees the state the stop left.
            request.on_interrupt.append(lambda: delivery.publish(tasks=[]))
        argv = _delivery_argv(request.name, request.params)
        try:
            delivery.main(argv)
        except (_DeliveryInterrupted, SystemExit):
            pass
        except Exception as exc:
            if not output.terminal_sent:
                request.error("operation_failed", str(exc))
        finally:
            delivery.OUT = None
            delivery.IN = None
        if not output.terminal_sent and not request.interrupted.is_set():
            request.result({"ok": True})
        return True

    return handler


def wait_for_question_states(
    states_of, expected, description: str, timeout: float = QUESTION_STATE_WAIT
):
    """The question states once they are exactly ``expected``.

    The engine records an answer before it settles the question it was given
    for, so the state a check asserts is waited for and then reported as it was
    observed. A state file that is empty or not yet written when it is first
    read is read again until it holds a state within the bound. A state that
    does not appear within the bound fails the check and names the state that
    was waited for beside the state that was observed.
    """
    deadline = time.monotonic() + timeout
    observed = None
    while True:
        try:
            observed = states_of()
        except (OSError, ValueError):
            pass
        else:
            if observed == expected:
                return observed
        if time.monotonic() >= deadline:
            raise AssertionError(
                "%s\nThe question state waited for: %r\n"
                "The question state observed instead: %r"
                % (description, expected, observed)
            )
        time.sleep(QUESTION_STATE_INTERVAL)


def _record(path: Path):
    """The JSON records a log holds, ignoring a line still being written."""
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            records.append(json.loads(line))
        except ValueError:
            continue
    return records


class TerminalSession:
    """One session on an ordinary terminal: its screen, its keys and its process.

    The terminal is a real pseudo-terminal with a keyboard, a display and a
    window size, so the client reads single keys and draws the same journal and
    live region an owner sees. The proof reads that display: what the terminal
    shows, and the rows the client wrote that scrolled off the top.
    """

    def __init__(self, argv, cwd, env, size=(100, 100)) -> None:
        self.master, self.slave = pty.openpty()
        fcntl.ioctl(
            self.slave,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", size[0], size[1], 0, 0),
        )
        # The terminal as the session finds it, to compare after it leaves.
        self.found = self.attributes()
        self.process = subprocess.Popen(
            [str(argument) for argument in argv],
            cwd=str(cwd),
            env=env,
            stdin=self.slave,
            stdout=self.slave,
            stderr=self.slave,
            start_new_session=True,
            close_fds=True,
        )
        self.buffer = ""
        self.display = Display(size[1], size[0])
        self.lock = threading.Lock()
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    # -- the display -----------------------------------------------------

    def _read(self) -> None:
        while True:
            try:
                data = os.read(self.master, 65536)
            except OSError:
                return
            if not data:
                return
            text = self.decoder.decode(data)
            with self.lock:
                self.buffer += text
                self.display.write(text)

    def attributes(self):
        """The terminal's current settings, read from an end that is a terminal."""
        for descriptor in (self.master, self.slave):
            try:
                return termios.tcgetattr(descriptor)
            except termios.error:
                continue
        return None

    def raw(self) -> str:
        """Everything the client wrote to the terminal."""
        with self.lock:
            return self.buffer

    def screen(self) -> str:
        """What the terminal shows now, and the rows that scrolled off it."""
        with self.lock:
            return self.display.text()

    def caret_place(self) -> tuple:
        """The row of the message the caret stands on, and its column.

        The caret is the terminal's own cursor, positioned by the session where
        the owner is writing; the row counts from the first row of the message
        inside the framed input window.
        """
        with self.lock:
            shown = self.display.text().split("\n")
            top = max(
                index
                for index, row in enumerate(shown)
                if row.rstrip().startswith(screen.INPUT_TOP_LEFT)
            )
            row = len(self.display.history) + self.display.row - top - 1
            return row, self.display.column

    def resize(self, size) -> None:
        """Give the terminal another window size, as a redrawn window does."""
        fcntl.ioctl(
            self.master,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", size[0], size[1], 0, 0),
        )

    def stable(self) -> str:
        """The screen once no further output is arriving."""
        last = self.raw()
        deadline = time.monotonic() + WAIT
        while time.monotonic() < deadline:
            time.sleep(0.15)
            current = self.raw()
            if current == last:
                return self.screen()
            last = current
        raise AssertionError("the terminal never settled:\n%s" % self.screen())

    # -- the keyboard ----------------------------------------------------

    def send(self, text: str) -> None:
        os.write(self.master, text.encode("utf-8"))

    def type_line(self, text: str) -> None:
        self.send(text + "\r")

    # -- waiting ---------------------------------------------------------

    def wait_for(self, predicate, description: str, timeout: float = WAIT) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            shown = self.screen()
            if predicate(shown):
                return shown
            if self.process.poll() is not None:
                break
            time.sleep(0.02)
        raise AssertionError("%s\nThe terminal showed:\n%s" % (description, self.screen()))

    def wait_for_text(self, *fragments: str) -> str:
        return self.wait_for(
            lambda shown: all(fragment in shown for fragment in fragments),
            "the terminal never showed: %s" % ", ".join(fragments),
        )

    def wait_for_input(self) -> str:
        return self.wait_for(
            lambda shown: any(
                line.startswith(screen.INPUT_SIDE) and PROMPT in line
                for line in shown.split("\n")
            ),
            "the session never showed its input line",
        )

    def wait(self, timeout: float = WAIT) -> int:
        try:
            return self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.process.kill()
            raise AssertionError("the client did not end after leaving the session")

    # -- cleanup ---------------------------------------------------------

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover - stubborn client
                self.process.kill()
                self.process.wait(timeout=5)
        for descriptor in (self.master, self.slave):
            try:
                os.close(descriptor)
            except OSError:  # pragma: no cover - already closed
                pass


class WholeSessionProofTest(InstalledCase):
    """One session with the installed copy, on an ordinary terminal."""

    def setUp(self) -> None:
        super().setUp()
        # This scenario installs its own copy: the conversation it keeps must not
        # be shared with another scenario.
        self.installed()
        observation = self.base / "observation"
        self.workplace = observation / "workplace"
        self.workplace.mkdir(parents=True)
        self.other_place = observation / "other-place"
        self.other_place.mkdir()
        self.engine_bin = observation / "engine"
        self.engine_bin.mkdir()
        launcher = self.engine_bin / "forgel"
        launcher.write_text(
            '#!/bin/sh\nexec %s %s "$@"\n'
            % (shlex.quote(sys.executable), shlex.quote(str(ENGINE))),
            encoding="utf-8",
        )
        launcher.chmod(0o755)
        self.say_log = observation / "say.log"
        self.answer_log = observation / "answer.log"
        self.open_marker = observation / "still-answering"
        self.live_state = observation / "live.json"
        # The questions the engine keeps waiting for, and the projects the
        # daemon reports, live beside the conversation and survive a request.
        self.questions_state = observation / "questions.json"
        self.daemon_projects = observation / "projects.json"
        self.addCleanup(lambda: self.open_marker.unlink(missing_ok=True))
        # The working place holds a file a rejected proposal would change.
        (self.workplace / "notes.md").write_text("the old note\n", encoding="utf-8")

        env = self.terminal_environment()
        env.pop("NO_COLOR", None)
        env["TERM"] = "xterm-256color"
        # One bounded engine call, so a stuck stand-in fails the proof instead
        # of holding it past the suite's bound.
        env["FORGEL_CODE_TIMEOUT"] = "60"
        # A new terminal: the installed command and the engine reachable by name,
        # and nothing pointing at the source tree.
        env["PATH"] = os.pathsep.join(
            [str(self.bin_dir), str(self.engine_bin), env.get("PATH", "")]
        )
        env.update(
            {
                "DELIVERY_ENGINE_VERSION": ENGINE_VERSION,
                "DELIVERY_SAY_LOG": str(self.say_log),
                "DELIVERY_ANSWER_LOG": str(self.answer_log),
                "DELIVERY_OPEN_MARKER": str(self.open_marker),
                "DELIVERY_LIVE_STATE": str(self.live_state),
                "DELIVERY_APPLY_ROOT": str(self.workplace),
                "DELIVERY_QUESTIONS": str(self.questions_state),
                "DELIVERY_PROJECTS": str(self.daemon_projects),
            }
        )
        self.terminal_env = env
        self.sessions = []

    def tearDown(self) -> None:
        for session in self.sessions:
            session.close()

    # -- helpers ---------------------------------------------------------

    def start_session(self, place: Path, env=None, size=(100, 100)) -> TerminalSession:
        session_env = dict(env if env is not None else self.terminal_env)
        daemon_home = self.base / (
            "session-engine-home-%d" % (len(self.sessions) + 1)
        )
        daemon = start_daemon(
            self,
            daemon_home,
            handler=delivery_handler(session_env),
            env=session_env,
        )
        session_env["FORGEL_HOME"] = str(daemon.home)
        session = TerminalSession(["forgel-code"], place, session_env, size)
        self.sessions.append(session)
        session.wait_for_input()
        # The session took the ordinary terminal: keys reach it one at a time
        # and nothing is echoed behind its back.
        settings = session.attributes()
        self.assertIsNotNone(settings, "the terminal could not be read")
        self.assertFalse(
            settings[3] & (termios.ICANON | termios.ECHO),
            "the session did not take the terminal for single keys",
        )
        return session

    def leaves_the_terminal_as_it_found_it(self, session: TerminalSession) -> None:
        """The keyboard is given back, and the output it showed stays readable."""
        raw = session.raw()
        self.assertTrue(
            raw.endswith("\x1b[0m\x1b[?25h\r\n"),
            "the session left the cursor hidden or the terminal mid-line: %r"
            % raw[-120:],
        )
        self.assertEqual(
            session.attributes(),
            session.found,
            "the terminal was not given back in the state it was found in",
        )
        # The session does not take the terminal's screen away from the owner:
        # what it wrote stays on the terminal, in its own scrollback.
        self.assertIn(PROMPT, session.screen())

    def say_requests(self):
        return _record(self.say_log)

    def starts(self):
        return [record for record in self.say_requests() if record.get("event") == "start"]

    def ends(self):
        return [record for record in self.say_requests() if record.get("event") == "end"]

    def decisions(self):
        return _record(self.answer_log)

    def question_states(self):
        """The state of every question the engine keeps, as it is right now.

        The engine records an answer before it settles the question it was given
        for, so the two are read one after the other and never at once.
        """
        return [
            question.get("state")
            for question in json.loads(
                self.questions_state.read_text(encoding="utf-8")
            )
        ]

    # -- reading the screen ----------------------------------------------

    def parts(self, shown: str):
        """The screen as its journal, its section rows and its input row.

        The section stands directly above the framed input window, so what the
        section says is read from the rows that touch that frame; everything
        above them is the journal. The in-flight indicator is a live row of its
        own as well: it belongs to neither the journal nor the section, so it is
        skipped while the section rows are read.
        """
        rows = [row.rstrip() for row in shown.split("\n")]
        top = len(rows)
        for index in range(len(rows) - 1, -1, -1):
            if rows[index].startswith(screen.INPUT_TOP_LEFT):
                top = index
                break
        index = top - 1
        section = []
        while index >= 0 and (
            rows[index] == ""
            or rows[index].startswith(SECTION_PREFIXES)
            or (
                rows[index].startswith(screen.INDICATOR_MARKER + " ")
                and "current action:" in rows[index]
            )
        ):
            if rows[index].startswith(SECTION_PREFIXES):
                section.insert(0, rows[index])
            index -= 1
        input_row = rows[top + 1] if top + 1 < len(rows) else ""
        return rows[: index + 1], section, input_row

    def section(self, shown: str):
        return self.parts(shown)[1]

    def flat(self, shown: str) -> str:
        """What a screen says, with its rows joined back into one text."""
        return " ".join(shown.split())

    def wait_for_section(self, session, *fragments: str) -> str:
        """The screen once the section says all of ``fragments``."""
        return session.wait_for(
            lambda shown: any(
                all(fragment in row for fragment in fragments)
                for row in self.section(shown)
            ),
            "the working-state section never said: %s" % ", ".join(fragments),
        )

    def assert_compact(self, shown: str, where: str) -> None:
        section = self.section(shown)
        self.assertLessEqual(len(section), 2, "%s:\n%s" % (where, shown))

    def input_rows(self, shown: str):
        """The rows inside the framed input window, its border removed."""
        rows = [row.rstrip() for row in shown.split("\n")]
        top = max(
            index
            for index, row in enumerate(rows)
            if row.startswith(screen.INPUT_TOP_LEFT)
        )
        bottom = next(
            index
            for index in range(top + 1, len(rows))
            if rows[index].startswith(screen.INPUT_BOTTOM_LEFT)
        )
        return rows[top + 1:bottom]

    def drawn_window(self, shown: str):
        """The rows the framed input window draws, exactly as the terminal has them."""
        try:
            return self.input_rows(shown)
        except (ValueError, StopIteration):
            return []

    def window_rows(self, message: str, width: int):
        """The rows the input window draws for ``message`` at ``width``.

        A drawn row is its frame, the space after it, the head the window gives
        the row — the prompt on the first row and a blank head as wide as the
        prompt on the rows after it — the text the row carries and the cells
        that fill the row to the window's width. Nothing is compared away: the
        rows come out as the message has to appear on the terminal.
        """
        room = screen.input_room(width, PROMPT)
        prompt_width = screen.cell_width(PROMPT)
        pieces = [
            message[start:start + room] for start in range(0, len(message), room)
        ]
        drawn = []
        for index, piece in enumerate(pieces):
            head = PROMPT if index == 0 else " " * prompt_width
            content = head + piece
            drawn.append(
                screen.INPUT_SIDE
                + " "
                + content
                + " " * (width - screen.INPUT_MARGIN - screen.cell_width(content))
                + " "
                + screen.INPUT_SIDE
            )
        return drawn

    def message_rows(self, shown: str):
        """The message the input window draws, one row at a time.

        The rows are read from the window itself: its border is taken away, the
        prompt that heads the first row and the blank head that heads the rows
        after it are dropped, and the cells that only fill a row to the window's
        width are dropped. Every character and every space that was typed stays,
        in the row the window drew it in.
        """
        try:
            rows = self.input_rows(shown)
        except (ValueError, StopIteration):
            return []
        heads = [PROMPT] + [" " * screen.cell_width(PROMPT)] * (len(rows) - 1)
        drawn = []
        for row, head in zip(rows, heads):
            if not (
                row.startswith(screen.INPUT_SIDE + " " + head)
                and row.endswith(" " + screen.INPUT_SIDE)
            ):
                return []
            drawn.append(
                row[len(screen.INPUT_SIDE) + 1 + len(head):-2].rstrip(" ")
            )
        return drawn

    def wait_for_caret(self, session, row: int, column: int = -1) -> None:
        """The caret once it stands on the given row of the message, and column."""
        deadline = time.monotonic() + WAIT
        while time.monotonic() < deadline:
            place = session.caret_place()
            if place[0] == row and (column < 0 or place[1] == column):
                return
            time.sleep(0.02)
        raise AssertionError(
            "the caret never reached row %d (column %d) of the message; it stood "
            "at %r\nThe terminal showed:\n%s"
            % (row, column, session.caret_place(), session.screen())
        )

    # -- the proof -------------------------------------------------------

    def test_the_caret_walks_the_rows_a_long_message_is_drawn_in(self) -> None:
        """The owner moves the caret over every drawn row of one long message."""
        height, width = 30, 60
        session = self.start_session(self.workplace, size=(height, width))

        # One message is submitted first, so the history holds a message that
        # could be recalled over the text being composed.
        session.type_line("just checking")
        session.wait_for_text("Understood.")
        session.wait_for_text("state: ready for the next message")

        # One long message, drawn over three rows: the row it starts on, a row
        # the wrap made and the row that carries its end. It is typed once, and
        # the rows the window draws are compared with the rows the typed message
        # has to produce, frame and fill included: a character or a space that
        # went missing while it was typed is a row that does not match.
        room = screen.input_room(width, PROMPT)
        first = "first row marker "
        last = "last row marker"
        typed_message = first + "a" * (room - len(first)) + "b" * room + last
        session.send(typed_message)
        expected_rows = self.window_rows(typed_message, width)
        drawn = session.wait_for(
            lambda shown: self.drawn_window(shown) == expected_rows,
            "the input window never drew the message that was typed",
        )
        self.assertEqual(self.drawn_window(drawn), expected_rows)
        self.assertEqual(len(self.drawn_window(drawn)), 3)

        # Up from the end walks into the row the wrap made and keeps the
        # message: the text there is placed under the caret and edited.
        session.send(UP)
        self.wait_for_caret(session, 1)
        session.send("MIDDLE")
        typed = session.wait_for_text("MIDDLE")
        message = self.message_rows(typed)
        self.assertNotIn(
            "just checking",
            "\n".join(message),
            "the message being composed was replaced by a submitted one",
        )
        marked = [row for row in message if "MIDDLE" in row]
        self.assertEqual(len(marked), 1, typed)
        self.assertTrue(
            marked[0].endswith("b"),
            "the text past the wrap was not the text that was edited:\n%s" % typed,
        )
        self.assertTrue(
            message[-1].endswith(last),
            "the caret left the message while it moved inside it:\n%s" % typed,
        )

        # Down from the last drawn row reaches the end of the message text.
        session.send(DOWN)
        self.wait_for_caret(session, 2)
        session.send("!")
        ended = session.wait_for_text(last + "!")
        self.assertTrue(
            self.message_rows(ended)[-1].endswith(last + "!"),
            "the end of the message was not reachable from the last row:\n%s" % ended,
        )

        # Up from the end walks the rows back and reaches the beginning.
        session.send(UP)
        self.wait_for_caret(session, 1)
        session.send(UP)
        self.wait_for_caret(session, 0)
        session.send(UP)
        self.wait_for_caret(session, 0, 2 + screen.cell_width(PROMPT))
        session.send("^")
        started = session.wait_for_text("^" + first)
        self.assertTrue(
            self.message_rows(started)[0].startswith("^" + first),
            "the beginning of the message was not reachable from the first row:\n%s"
            % started,
        )
        self.assertNotIn("just checking", "\n".join(self.message_rows(started)))

        # The window is redrawn at another width: the same message is drawn in
        # other rows, and the caret follows those rows to the end as well.
        narrowed = 44
        session.resize((height, narrowed))
        session.send(LEFT)
        session.wait_for(
            lambda shown: len(self.input_rows(shown)) == 4,
            "the input window was not drawn at its new width",
        )
        for row in (1, 2, 3):
            session.send(DOWN)
            self.wait_for_caret(session, row)
        # The row the message ends on is where the caret lands, at its end.
        end = (
            2
            + screen.cell_width(PROMPT)
            + len(self.message_rows(session.screen())[-1])
        )
        session.send(DOWN)
        self.wait_for_caret(session, 3, end)
        session.send("#")
        redrawn = session.wait_for(
            lambda shown: any(
                row.endswith(last + "!#") for row in self.message_rows(shown)
            ),
            "the end of the message was not reachable once the window was redrawn",
        )
        self.assertNotIn("just checking", "\n".join(self.message_rows(redrawn)))

        # The message reaches the engine as the input window drew it: every
        # character and every space that was typed, in the same order.
        handed = "".join(self.message_rows(session.screen()))
        session.send("\r")
        session.wait_for(
            lambda _shown: len(self.ends()) >= 2,
            "the message typed into the window never reached the engine",
        )
        self.assertEqual(
            self.starts()[-1]["text"].split("\n", 1)[0],
            handed,
            "the message that reached the engine was not the message that was typed",
        )

        # The message is cleared with the session's own editing keys, and the
        # session is left with the terminal given back as it was found.
        session.send(KILL_TO_START)
        session.send(EOF)
        self.assertEqual(session.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(session)

    def test_one_session_shows_every_owner_visible_behaviour(self) -> None:
        # The copy under test is the installed one, started from a place that is
        # not the source it was installed from.
        for path in (self.workplace, self.other_place, self.bin_dir):
            for origin in (ROOT, self.source):
                self.assertFalse(
                    str(path).startswith(str(origin) + os.sep),
                    "%s is inside the source tree %s it was installed from"
                    % (path, origin),
                )
        reported = _run(["forgel-code", "--version"], self.other_place, self.terminal_env)
        self.assertEqual(reported.returncode, 0, reported.stderr)
        self.assertRegex(reported.stdout.splitlines()[0], r"^forgel-code \S+$")

        session = self.start_session(self.workplace)
        opening = session.screen()
        self.assertIn(STATE_TITLE, opening)
        self.assertIn("state: ready for the next message", opening)

        # -- an answer that arrives while the owner keeps typing ----------
        session.type_line("inspect the entry point")
        partial = session.wait_for(
            lambda shown: "The entry point opens the settings file" in shown
            and "state: the agent is working" in shown,
            "the answer was not shown while it was still being produced",
        )
        self.assertTrue(
            self.open_marker.exists(),
            "the whole answer was only shown once the request had ended",
        )
        self.assertNotIn(
            "The tests around it still need work",
            partial,
            "the proof never caught the answer before it was complete",
        )
        self.assertIn("• read_file src/entry.py  done", partial)

        # The owner types the next message key by key while the answer is still
        # being produced: every character is visible in the input window within
        # the established bound, and the rest of the answer keeps arriving on
        # the screen while the owner is still typing.
        message = "write it down while the answer is still arriving on the screen"
        key_bound = 0.1
        later_answer = "The tests around it still need work"
        arrived_at = None
        shown = ""

        def input_holds(text: str) -> bool:
            """Whether the input window shows ``text`` with the caret after it."""
            rows = [row.rstrip() for row in shown.split("\n")]
            tops = [
                index
                for index, row in enumerate(rows)
                if row.startswith(screen.INPUT_TOP_LEFT)
            ]
            if not tops:
                return False
            top = max(tops)
            bottom = next(
                (
                    index
                    for index in range(top + 1, len(rows))
                    if rows[index].startswith(screen.INPUT_BOTTOM_LEFT)
                ),
                None,
            )
            if bottom is None or bottom - top != 2:
                return False
            row = rows[top + 1]
            head = screen.INPUT_SIDE + " " + PROMPT
            tail = " " + screen.INPUT_SIDE
            if not (row.startswith(head) and row.endswith(tail)):
                return False
            content = row[len(head): -len(tail)]
            return (
                content.startswith(text)
                and content[len(text):].strip(" ") == ""
                and session.caret_place()[1]
                == 2 + screen.cell_width(PROMPT) + len(text)
            )

        for index, character in enumerate(message):
            prefix = message[: index + 1]
            started = time.monotonic()
            session.send(character)
            deadline = started + 5.0
            while time.monotonic() < deadline:
                shown = session.screen()
                if input_holds(prefix):
                    break
                time.sleep(0.002)
            else:
                raise AssertionError(
                    "the typed character %r never appeared in the input window:\n%s"
                    % (character, session.screen())
                )
            elapsed = time.monotonic() - started
            self.assertLess(
                elapsed,
                key_bound,
                "the typed character %r was shown only %.3fs after its keystroke "
                "while the answer was arriving" % (character, elapsed),
            )
            if index == 0:
                self.assertTrue(
                    self.open_marker.exists(),
                    "typing was only possible after the answer had ended",
                )
                self.assertIn("state: the agent is working", shown)
            if later_answer in self.flat(shown) and arrived_at is None:
                arrived_at = index
            if index + 1 < len(message):
                # The next key follows before the session reads an idle moment,
                # so the answer has to keep arriving while the owner types.
                time.sleep(0.055)
        self.assertIsNotNone(
            arrived_at,
            "the rest of the answer never arrived on the screen while the "
            "owner was still typing",
        )
        self.assertLess(
            arrived_at,
            len(message) - 1,
            "the rest of the answer arrived only once the owner stopped typing",
        )
        self.assertEqual(self.message_rows(shown), [message])

        # Once the answer ends the screen shows the complete answer while the
        # typed text still stands in the input window, unsent and unaltered,
        # and nothing already shown above it was repeated or rewritten.
        complete = session.wait_for(
            lambda shown: later_answer in self.flat(shown)
            and "state: ready for the next message" in shown,
            "the complete answer never reached the screen after the answer ended",
        )
        self.assertEqual(
            self.message_rows(complete),
            [message],
            "the typed message did not stand whole in the input window once "
            "the answer had ended",
        )
        self.assertEqual(
            self.flat(complete).count("The entry point opens the settings file"),
            1,
            "a row already shown above the input window was repeated",
        )
        self.assertEqual(
            self.flat(complete).count(later_answer),
            1,
            "a row of the answer already shown was repeated",
        )
        self.assertEqual(
            self.flat(complete).count("• read_file src/entry.py done"),
            1,
            "an action row already shown above the input window was repeated",
        )
        self.assertIn(
            "project: none (no project is set) · no release under way",
            self.flat(complete),
            "the block below the input window stopped showing the work state",
        )
        self.assertIn(
            "no task under way · no project is set",
            self.flat(complete),
            "the block below the input window stopped showing the task state",
        )
        session.send("\r")

        # The typed message is still sent unchanged, and its request starts
        # only once the first answer has ended.
        session.wait_for(
            lambda _shown: len(self.starts()) >= 2,
            "the typed message never reached the agent",
        )
        starts, ends = self.starts(), self.ends()
        self.assertEqual(starts[0]["text"], "inspect the entry point")
        self.assertEqual(
            starts[1]["text"].split("\n", 1)[0],
            message,
            "the message that reached the agent was not the one that was typed",
        )
        self.assertGreaterEqual(
            starts[1]["time"],
            ends[0]["time"],
            "the second message was sent before the first answer had ended",
        )

        # -- a proposed change, decided inside the session ---------------
        proposed = session.wait_for(
            lambda shown: all(
                fragment in shown
                for fragment in (
                    "proposed changes",
                    "src/app.py",
                    "docs/readme.md",
                    "+ print('hello')",
                    "- print('goodbye')",
                    "+ the introduction",
                    "state: waiting for your decision on 2 file(s)",
                )
            ),
            "the proposed change was not shown as one diff per file",
        )
        # One diff per affected file, the added and removed lines told apart by
        # their markers alone rather than by colour.
        self.assertIn("src/app.py  +1 / -1", proposed)
        self.assertIn("docs/readme.md  +1 / -0", proposed)
        self.assertIn("a — accept, r — reject", proposed)

        session.send("a")
        decided = session.wait_for_text(
            "accepted: 2 file(s)",
            "The change is applied and the conversation continues.",
        )
        self.assertIn("src/app.py", decided)
        self.assertEqual(
            self.decisions(), [{"proposal": "p-1", "decision": "accept"}]
        )
        self.assertEqual(
            (self.workplace / "src" / "app.py").read_text(encoding="utf-8"),
            "print('hello')\n",
        )
        self.assertEqual(
            (self.workplace / "docs" / "readme.md").read_text(encoding="utf-8"),
            "the introduction\n",
        )

        # -- the four areas, and a reply drawn as marked-up text ----------
        session.wait_for_text("state: ready for the next message")
        marked = session.stable()
        # The dialog history, the current answer, the work state and the input
        # line are on the terminal at the same time, each in its own area.
        for title in (DIALOG_TITLE, ANSWER_TITLE, STATE_TITLE):
            self.assertIn(title, marked, "the session did not show its areas at once")
        rows = marked.split("\n")
        self.assertTrue(
            any(PROMPT in line for line in rows),
            "the input line was not on the terminal with the other areas",
        )
        # The input window is framed: the row being typed stands between a
        # border above it and a border below it.
        prompt_row = next(index for index, line in enumerate(rows) if PROMPT in line)
        self.assertTrue(
            rows[prompt_row - 1].startswith(FENCE_OPEN)
            and rows[prompt_row + 1].startswith(FENCE_CLOSE)
            and rows[prompt_row].startswith(TABLE_BAR),
            "the input window was not enclosed by its border:\n%s" % marked,
        )
        self.assertIn("• read_file src/entry.py  done", marked)
        self.assertIn("• search docs  not completed", marked)
        self.assertEqual(marked.count("read_file"), 1, "a started entry stayed behind")
        self.assertNotIn("running", marked, "a started entry stayed behind")
        self.assertIn(HEADING_MARK + "Release notes", marked)
        self.assertIn(BULLET + "the heading is a heading", marked)
        self.assertIn(BULLET + "the list is a list", marked)
        self.assertIn("The entry point now reads forgel-code structured output", marked)
        self.assertIn("emphasis and a list.", marked)
        self.assertTrue(
            any(line.startswith(FENCE_OPEN + " python") for line in marked.split("\n")),
            marked,
        )
        self.assertIn("  def greet(name):", marked)
        self.assertTrue(
            any(line.startswith(FENCE_CLOSE) for line in marked.split("\n")), marked
        )
        table = [
            line for line in marked.split("\n") if TABLE_BAR in line and "kind" in line
        ]
        self.assertTrue(table, marked)
        self.assertIn("name", table[0])
        self.assertIn(TABLE_CROSS, marked)
        self.assertTrue(
            any("first" in line and TABLE_BAR in line for line in marked.split("\n")),
            marked,
        )
        self.assertIn(QUOTE_MARK + " a quoted line of advice", marked)
        # Emphasis and inline code were carried by the terminal's styling, not
        # only by their words.
        frame = session.raw()
        self.assertIn("\x1b[3memphasis\x1b[0m", frame)
        self.assertIn("\x1b[1mstructured\x1b[0m", frame)
        self.assertIn("\x1b[36mforgel-code\x1b[0m", frame)
        # Each of the four areas is drawn in a colour of its own: the project,
        # the task list, the current work and the input window.
        for region in (
            "\x1b[36mproject:",
            "\x1b[32mno task in progress",
            "\x1b[35m" + STATE_TITLE,
            "\x1b[33m" + TABLE_BAR + " " + PROMPT.rstrip(),
        ):
            self.assertIn(region, frame, "an area was drawn without its own colour")
        # None of the characters that marked those constructs is shown.
        for line in marked.split("\n"):
            self.assertNotIn("`", line, line)
            self.assertNotIn("**", line, line)
            self.assertNotIn("|", line, line)
            self.assertFalse(line.lstrip().startswith("#"), line)
            self.assertFalse(line.lstrip().startswith("> "), line)

        # -- a rejection applies nothing, and the conversation continues --
        session.type_line("change the notes")
        session.wait_for(
            lambda shown: "notes.md" in shown
            and "state: waiting for your decision on 1 file(s)" in shown,
            "the second proposed change was not shown",
        )
        self.assertEqual(
            (self.workplace / "notes.md").read_text(encoding="utf-8"),
            "the old note\n",
        )
        session.send("r")
        rejected = session.wait_for_text(
            "rejected: 1 file(s)",
            "Nothing was applied; the files stay as they were.",
        )
        self.assertIn("nothing was applied", rejected)
        self.assertEqual(
            self.decisions(),
            [
                {"proposal": "p-1", "decision": "accept"},
                {"proposal": "p-2", "decision": "reject"},
            ],
        )
        self.assertEqual(
            (self.workplace / "notes.md").read_text(encoding="utf-8"),
            "the old note\n",
            "a rejected proposal was applied",
        )
        self.assertFalse(
            (self.workplace / "a note").exists(), "a rejected proposal wrote a file"
        )

        # -- leaving gives the terminal back ------------------------------
        session.type_line("exit")
        self.assertEqual(session.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(session)

        # -- the conversation is restored and continued -------------------
        again = self.start_session(self.workplace)
        restored = again.stable()
        turns = ("inspect the entry point", message, "change the notes")
        positions = []
        for message in turns:
            turn = "you " + message
            self.assertEqual(
                sum(1 for line in restored.split("\n") if turn in line),
                1,
                "the restored conversation did not show %r once:\n%s"
                % (turn, restored),
            )
            positions.append(
                next(
                    index
                    for index, line in enumerate(restored.split("\n"))
                    if turn in line
                )
            )
        self.assertEqual(positions, sorted(positions), "the restored turns are out of order")
        # The earlier turns are shown as they were: the actions with their
        # outcomes, the decision taken on each proposal, the marked-up reply.
        self.assertIn("• read_file src/entry.py  done", restored)
        self.assertIn("• search docs  not completed", restored)
        self.assertIn("accepted: 2 file(s)", restored)
        self.assertIn("rejected: 1 file(s)", restored)
        self.assertIn(HEADING_MARK + "Release notes", restored)

        # -- a message of several lines arrives whole ----------------------
        # The block fills the input window and sends nothing by itself; the
        # owner's own Enter delivers exactly the lines that were pasted, in
        # their order and untrimmed, with the earlier turns behind them.
        message = "\n".join(
            [
                "keep going",
                "the second line of the message",
                "the third line, kept whole",
            ]
        )
        again.send("\x1b[200~" + message + "\x1b[201~")
        filled = again.wait_for(
            lambda shown: "the third line, kept whole" in shown,
            "the pasted block never filled the input window",
        )
        self.assertNotIn(
            "you keep going", again.raw(), "the paste sent the message itself"
        )
        self.assertIn("state: ready for the next message", filled)
        again.send("\r")
        again.wait_for_text("Continuing the same conversation after the restart.")
        handed = self.starts()[-1]["text"]
        # The next message is answered inside the same conversation: the
        # message travels first and whole, and the earlier turns come with it
        # in the order they happened, each with what it held — the words, the
        # actions with their results and the decision taken on each proposal.
        self.assertTrue(
            handed.startswith(message + "\n\nEarlier turns of this conversation,"),
            "the many-lined message did not reach the engine whole and in order",
        )
        positions = []
        for turn in turns:
            self.assertIn(
                turn, handed, "an earlier turn of the conversation was not carried"
            )
            positions.append(handed.index(turn))
        self.assertEqual(
            positions, sorted(positions), "the carried turns are out of order"
        )
        self.assertIn("action: read_file src/entry.py [done]", handed)
        self.assertIn("action: search docs [not completed]", handed)
        self.assertIn("proposes changes to: src/app.py", handed)
        self.assertIn("[accept]", handed)
        self.assertIn("proposes changes to: notes.md", handed)
        self.assertIn("[reject]", handed)

        again.type_line("exit")
        self.assertEqual(again.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(again)

        # -- another working place keeps its own conversation --------------
        elsewhere = self.start_session(self.other_place)
        other = elsewhere.stable()
        for turn in turns:
            self.assertNotIn(turn, other, "a turn of another working place was shown")
        self.assertNotIn(DIALOG_TITLE, other)

        elsewhere.type_line("hello elsewhere")
        elsewhere.wait_for_text("This working place has no earlier turns.")
        handed = self.starts()[-1]["text"]
        self.assertTrue(handed.startswith("hello elsewhere"))
        self.assertNotIn("inspect the entry point", handed)
        self.assertNotIn("Earlier turns of this conversation", handed)

        elsewhere.type_line("exit")
        self.assertEqual(elsewhere.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(elsewhere)

    def test_a_session_in_a_selected_project_resumes_for_that_project(self) -> None:
        """The command step runs inside a session the owner has put in a project."""

        def flat(text: str) -> str:
            """What a screen says, with its rows joined back into one text."""
            return " ".join(text.split())

        def joined(text: str) -> str:
            """What a screen says with every break between its rows removed."""
            return "".join(text.split())

        selected_env = dict(self.terminal_env)
        selected_env["DELIVERY_FOLDER_PROJECT"] = "acme"
        session = self.start_session(self.workplace, selected_env)
        # The session starts in the project of its startup folder.
        selected = session.wait_for(
            lambda shown: "project: acme" in flat(shown)
            and "acme entry point" in flat(shown),
            "the session never showed the work of the selected project",
        )
        self.assertNotIn(
            "open the entry point",
            flat(selected),
            "another project's task was shown for the selected project",
        )

        # The owner asks to resume inside that project session.
        session.type_line("/resume")
        resumed = session.wait_for(
            lambda shown: "The work is resumed." in flat(shown),
            "the session never accepted the resume of the selected project",
        )
        self.assertIn("project: acme", flat(resumed))
        self.assertIn("acme entry point", flat(resumed))
        self.assertIn("acme release notes", flat(resumed))
        self.assertNotIn(
            "open the entry point",
            flat(resumed),
            "another project's task was shown as resumed state",
        )
        said = joined(session.raw())
        for rejection in ("failed:", "unrecognizedarguments", "invalid"):
            self.assertNotIn(
                rejection,
                said,
                "the resume inside the project session was reported as a "
                "rejection: %s" % rejection,
            )

        # The resumed session still takes a message and leaves the terminal back.
        session.type_line("just checking")
        session.wait_for_text("Understood.")
        session.type_line("exit")
        self.assertEqual(session.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(session)

        # A resume the engine refuses is stated in plain words, and the session
        # stays usable until the owner leaves it.
        refusing = dict(selected_env)
        refusing["DELIVERY_REFUSE_RESUME"] = "1"
        refused = self.start_session(self.workplace, refusing)
        refused.wait_for(
            lambda shown: "acme entry point" in flat(shown),
            "the refusing session never showed the selected project",
        )
        refused.type_line("/resume")
        stated = refused.wait_for(
            lambda shown: "failed:" in flat(shown)
            and "Theworkcannotberesumed" in joined(shown),
            "the refused resume was not stated in plain words",
        )
        self.assertIn("next step:", flat(stated))
        self.assertIn(
            "installationownerhasstoppedit",
            joined(stated),
            "the stated reason was not the engine's own",
        )
        self.assertIn(
            "acme entry point",
            flat(stated),
            "the session stopped showing its project after the refused resume",
        )
        # The answer of the earlier session is already part of this session's
        # restored conversation, so the next message is waited for by its own
        # answer: one more than the screen held, never one it already showed.
        before = flat(refused.screen()).count("Understood.")
        refused.type_line("just checking")
        refused.wait_for(
            lambda shown: flat(shown).count("Understood.") > before,
            "the refused session never answered the next message",
        )
        refused.type_line("exit")
        self.assertEqual(refused.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(refused)

        # A command of the engine's own that does not answer does not hold the
        # session open either: the owner leaves, and the session ends and gives
        # the terminal back without waiting for that command.
        holding = dict(selected_env)
        holding["DELIVERY_STALL_COMMAND"] = "resume"
        release = self.base / "observation" / "release-the-command"
        holding["DELIVERY_RELEASE_COMMAND"] = str(release)
        self.addCleanup(lambda: release.unlink(missing_ok=True))
        leaving = self.start_session(self.workplace, holding)
        leaving.wait_for(
            lambda shown: "acme entry point" in flat(shown),
            "the leaving session never showed the selected project",
        )
        leaving.type_line("/resume")
        leaving.wait_for(
            lambda shown: "the agent is working" in flat(shown),
            "the command the owner left never reached the engine",
        )
        leaving.type_line("exit")
        self.assertEqual(leaving.wait(timeout=30), 0)
        self.leaves_the_terminal_as_it_found_it(leaving)
        # The command the owner left comes back later; the session already ended.
        release.write_text("go", encoding="utf-8")

        # With no project selected, resume behaves as it did before the change.
        plain_env = dict(self.terminal_env)
        plain_env["FORGEL_CODE_HOME"] = str(self.base / "observation" / "plain")
        plain = self.start_session(self.other_place, plain_env)
        plain.type_line("/resume")
        plain_stated = plain.wait_for(
            lambda shown: "The work is resumed." in flat(shown)
            and "no task in progress" in flat(shown),
            "resume in a session with no project selected did not settle on "
            "its empty task state",
        )
        self.assertIn("no task in progress", flat(plain_stated))
        for rejection in ("failed:", "unrecognizedarguments", "invalid"):
            self.assertNotIn(
                rejection,
                joined(plain.raw()),
                "resume with no project selected was reported as a rejection: %s"
                % rejection,
            )
        plain.type_line("exit")
        self.assertEqual(plain.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(plain)

    def test_the_running_work_and_its_progress_are_shown_live(self) -> None:
        """One session watches its work and a release move while they happen."""
        live_env = dict(self.terminal_env)
        live_env["DELIVERY_FOLDER_PROJECT"] = "acme"
        session = self.start_session(self.workplace, live_env)
        # The session starts in the project whose work is watched.
        session.wait_for(
            lambda shown: "project: acme" in " ".join(shown.split()),
            "the session never showed the selected project",
        )

        # -- a release whose stage advances while it runs -----------------
        session.type_line("run the release")
        audit = self.wait_for_section(session, "release stage: audit")
        self.assertTrue(
            self.open_marker.exists(),
            "the stage the release reached was only shown once it had ended",
        )
        self.assert_compact(audit, "the section grew while a release ran")
        journal, section, _input = self.parts(audit)
        self.assertIn("release stage: audit", section[0])
        self.assertIn("▸ release stage: audit", audit)

        finalize = self.wait_for_section(session, "release stage: finalize")
        self.assert_compact(finalize, "the section grew while a release ran")
        final_section = self.parts(finalize)[1]
        self.assertNotIn(
            "release stage: audit",
            "\n".join(final_section),
            "the stage the release left behind stayed in the section",
        )
        # The stage the release left stays in the scrollback as the activity
        # entry it was reported as, and the new stage joins it in order.
        journal_after = self.parts(finalize)[0]
        self.assertEqual(journal_after[: len(journal)], journal)
        self.assertIn("▸ release stage: finalize", "\n".join(journal_after))
        self.assertIn("▸ release stage: audit", finalize)

        publishing = self.wait_for_section(session, "release stage: publish")
        self.assert_compact(publishing, "the section grew while a release ran")
        publish_section = self.parts(publishing)[1]
        self.assertNotIn("release stage: audit", "\n".join(publish_section))
        self.assertNotIn("release stage: finalize", "\n".join(publish_section))
        self.assertIn("▸ release stage: publish", publishing)
        self.assertIn("▸ release stage: audit", publishing)
        self.assertIn("▸ release stage: finalize", publishing)
        self.assertEqual(
            self.parts(publishing)[0][: len(journal_after)],
            journal_after,
            "the earlier activity entries were overwritten by later progress",
        )

        settled = session.wait_for(
            lambda shown: "The release is published." in shown
            and not any("release stage:" in row for row in self.section(shown)),
            "the section never settled once the release had ended",
        )
        self.assert_compact(settled, "the section grew after the release ended")

        # -- the task being worked on moves, while the owner keeps typing --
        session.type_line("move the work")
        session.wait_for(
            lambda _shown: self.open_marker.exists(),
            "the request never reached the agent",
        )
        for character in "notes":
            session.send(character)
        typed = session.wait_for(
            lambda shown: self.message_rows(shown) == ["notes"],
            "characters typed while the work ran never appeared in the input line",
        )
        self.assertTrue(
            self.open_marker.exists(),
            "typing was only possible once the work had ended",
        )
        first = self.wait_for_section(session, "in progress: a-1 acme entry point")
        self.assertTrue(
            self.open_marker.exists(),
            "the task in progress was only shown once the work had ended",
        )
        self.assert_compact(first, "the section grew while work ran")
        journal, section, input_row = self.parts(first)
        self.assertTrue(section[0].startswith("in progress: a-1"), section)
        self.assertIn("notes", input_row)
        self.assertEqual(self.parts(typed)[2], input_row)

        second = self.wait_for_section(session, "in progress: a-3 acme release notes")
        self.assert_compact(second, "the section grew while work ran")
        journal_after, section_after, input_after = self.parts(second)
        self.assertTrue(section_after[0].startswith("in progress: a-3"), section_after)
        self.assertIn("completed 2, last: a-2 acme settings", section_after[1])
        self.assertNotIn("in progress: a-1", second)
        self.assertEqual(
            input_after, input_row, "the progress took away the text being typed"
        )
        self.assertIn("notes", input_after)
        self.assertEqual(
            journal_after[: len(journal)],
            journal,
            "an earlier row of the journal was overwritten by the progress",
        )
        progress = "\n".join(journal_after[len(journal):])
        self.assertIn("▸ task a-1 acme entry point: running → done", progress)
        self.assertIn("▸ task a-3 acme release notes: queued → running", progress)

        # -- a long request: scrolling writes nothing, and it settles ------
        session.type_line("wait for the lock")
        session.wait_for(
            lambda _shown: self.open_marker.exists(),
            "the request never reached the agent",
        )
        waiting = self.wait_for_section(session, "in progress: a-1 acme entry point")
        self.assert_compact(waiting, "the section grew while work ran")
        written = session.raw()
        for key in (PAGE_UP, PAGE_DOWN):
            session.send(key)
        time.sleep(0.3)
        self.assertEqual(
            session.raw(),
            written,
            "scrolling while the work ran made the session write to the screen",
        )

        session.send(INTERRUPT)
        interrupted = session.wait_for(
            lambda shown: any(
                row.startswith("interrupted: a-1 acme entry point")
                for row in self.section(shown)
            ),
            "the interrupted work was not shown as interrupted",
        )
        self.assertNotIn(
            "in progress: a-1",
            interrupted,
            "the interrupted work was still shown as running",
        )
        self.assertIn("interrupted, the shown part stays", interrupted)
        self.assert_compact(interrupted, "the section grew after the work ended")

        # The text typed during the work is still there: the owner clears it and
        # the session takes the next message.
        for _character in "notes":
            session.send("\x7f")

        # -- work that ends in failure is shown as failed ------------------
        session.type_line("fail the work")
        failed = session.wait_for(
            lambda shown: any(
                row.startswith("failed: a-1 acme entry point")
                for row in self.section(shown)
            ),
            "the work that ended in failure was not shown as failed",
        )
        self.assertNotIn(
            "in progress: a-1",
            failed,
            "work that ended in failure was still shown as running",
        )
        self.assertIn("failed: the engine did not complete the request.", failed)
        self.assert_compact(failed, "the section grew after the work ended")

        # -- the terminal is given back as it was found --------------------
        session.type_line("exit")
        self.assertEqual(session.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(session)

    def test_a_question_is_shown_and_its_answer_reaches_the_agent(self) -> None:
        """One question, picked or typed, while the request that asked it waits."""
        session = self.start_session(self.workplace)

        # -- one question, shown whole while the agent waits ---------------
        session.type_line("ask for the database")
        asked = session.wait_for(
            lambda shown: all(
                fragment in self.flat(shown)
                for fragment in (
                    "question from the agent",
                    "which database should the service use?",
                    screen.QUESTION_PICK + "Postgres — the managed instance",
                    "SQLite — one file beside the code",
                    "your own answer: (type it here)",
                    "state: waiting for your answer to 1 question(s)",
                )
            ),
            "the question was not shown with its prompt, its answers, their "
            "explanations and a free-text answer",
        )
        self.assertTrue(
            self.open_marker.exists(),
            "the question was only shown once the request that asked it had ended",
        )
        self.assertEqual(
            self.decisions(), [], "an answer was delivered without the owner giving one"
        )

        # The second offered answer is picked, and exactly it reaches the agent.
        session.send(DOWN)
        session.send("\r")
        taken = session.wait_for(
            lambda shown: "The database decision is sqlite." in self.flat(shown)
            and "your own answer" not in self.flat(shown),
            "the agent did not continue with the answer the owner picked",
        )
        self.assertEqual(
            self.decisions(),
            [{"question": "q-database", "selected": ["sqlite"], "text": ""}],
            "the picked answer did not reach the question that asked it",
        )
        self.assertIn("answer taken:", self.flat(taken))
        self.assertIn("SQLite", self.flat(taken))

        # -- the free-text answer takes the place of the offered ones ------
        session.wait_for_text("state: ready for the next message")
        session.type_line("ask for the database")
        session.wait_for(
            lambda shown: screen.QUESTION_PICK
            + "which database should the service use?"
            in self.flat(shown)
            and "state: waiting for your answer to 1 question(s)" in self.flat(shown),
            "the next request never asked its question",
        )
        session.send("a file we already have")
        typed = session.wait_for(
            lambda shown: "your own answer: a file we already have" in self.flat(shown),
            "the words typed for the question were not shown in it",
        )
        # The offered answer that was marked gives way to the typed one, and the
        # offered answers are still there to go back to.
        self.assertNotIn(screen.QUESTION_PICK + "Postgres", self.flat(typed))
        self.assertIn("Postgres — the managed instance", self.flat(typed))
        self.assertEqual(
            self.decisions(),
            [{"question": "q-database", "selected": ["sqlite"], "text": ""}],
            "typing an answer delivered it before the owner confirmed it",
        )
        session.send("\r")
        session.wait_for(
            lambda shown: "The database decision is a file we already have."
            in self.flat(shown),
            "the agent did not continue with the words that were typed",
        )
        self.assertEqual(
            self.decisions()[1],
            {"question": "q-database", "selected": [], "text": "a file we already have"},
            "the typed answer did not reach the question that asked it",
        )

        session.type_line("exit")
        self.assertEqual(session.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(session)

    def test_two_waiting_questions_are_one_list_each_answered_in_turn(self) -> None:
        """Questions asked together, each answer delivered to its own question."""
        session = self.start_session(self.workplace)
        session.type_line("ask about the settings")
        listed = session.wait_for(
            lambda shown: all(
                fragment in self.flat(shown)
                for fragment in (
                    "question from the agent",
                    "1 of 3 · 2 still waiting",
                    "which port should it listen on?",
                    "8080 — the default port",
                    "9090 — a second service",
                    "which host should it bind to?",
                    "which database should the service use?",
                    "localhost — this machine only",
                    "0.0.0.0 — every interface",
                    "Postgres — the managed instance",
                    "your own answer: (type it here)",
                )
            ),
            "the questions waiting at once were not shown as one list that "
            "names the one being answered and the ones still waiting",
        )
        self.assertTrue(
            self.open_marker.exists(),
            "the questions were only shown once the request that asked them had ended",
        )
        self.assertEqual(
            self.decisions(), [], "an answer was delivered without the owner giving one"
        )
        shown = self.flat(listed)
        self.assertLess(
            shown.index("which port should it listen on?"),
            shown.index("which host should it bind to?"),
            "the waiting questions were not in the order they were asked",
        )
        self.assertLess(
            shown.index("which host should it bind to?"),
            shown.index("which database should the service use?"),
            "the waiting questions were not in the order they were asked",
        )

        # The owner types the answer to the first question only. The screen is
        # read as it is drawn, so the whole list is waited for: the typed answer
        # and the questions that still wait are shown by one and the same list.
        session.send("the port my colleague reserved")
        typed = session.wait_for(
            lambda shown: "your own answer: the port my colleague reserved"
            in self.flat(shown)
            and "1 of 3 · 2 still waiting" in self.flat(shown)
            and "which host should it bind to?" in self.flat(shown),
            "the typed answer was not shown in the question it was typed for "
            "with the questions that still wait",
        )
        self.assertIn("1 of 3 · 2 still waiting", self.flat(typed))
        self.assertIn("which host should it bind to?", self.flat(typed))
        self.assertEqual(self.decisions(), [], "typing alone delivered an answer")
        session.send("\r")
        first = session.wait_for(
            lambda shown: "decision 1 (which port should it listen on?): "
            "the port my colleague reserved." in self.flat(shown)
            and "2 of 3 · 1 still waiting" in self.flat(shown),
            "the questions still waiting were not shown after the first was answered",
        )
        self.assertEqual(
            self.decisions(),
            [
                {
                    "question": "q-settings",
                    "selected": [],
                    "text": "the port my colleague reserved",
                }
            ],
            "the typed answer did not reach exactly the question it was typed for",
        )
        # The answered question left the screen, and the other two still wait
        # with their own answers and their own free-text answer.
        self.assertNotIn("8080 — the default port", self.flat(first))
        self.assertNotIn("9090 — a second service", self.flat(first))
        self.assertNotIn(
            "your own answer: the port my colleague reserved", self.flat(first)
        )
        self.assertIn("localhost — this machine only", self.flat(first))
        self.assertIn("0.0.0.0 — every interface", self.flat(first))
        self.assertIn("your own answer: (type it here)", self.flat(first))

        # The second question is answered with its own ready-made answer; the
        # third one waits untouched and names itself as the last.
        session.send("\r")
        second = session.wait_for(
            lambda shown: "decision 2 (which host should it bind to?): localhost."
            in self.flat(shown)
            and "3 of 3 · 0 still waiting" in self.flat(shown),
            "the last question was not shown after the second was answered",
        )
        self.assertEqual(
            self.decisions()[1],
            {"question": "q-settings", "selected": ["localhost"], "text": ""},
            "the picked answer did not reach the question that asked it",
        )
        self.assertIn("Postgres — the managed instance", self.flat(second))
        self.assertIn("SQLite — one file beside the code", self.flat(second))
        self.assertNotIn("0.0.0.0 — every interface", self.flat(second))

        # The last question is answered with its second offered answer.
        session.send(DOWN)
        session.send("\r")
        session.wait_for(
            lambda shown: "decision 3 (which database should the service use?): "
            "sqlite." in self.flat(shown),
            "the agent did not continue after every question was answered",
        )
        self.assertEqual(
            self.decisions(),
            [
                {
                    "question": "q-settings",
                    "selected": [],
                    "text": "the port my colleague reserved",
                },
                {"question": "q-settings", "selected": ["localhost"], "text": ""},
                {"question": "q-settings", "selected": ["sqlite"], "text": ""},
            ],
            "an answer reached a question it was not given for",
        )
        session.wait_for_text("state: ready for the next message")
        self.assertNotIn("question from the agent", self.flat(session.stable()))

        session.type_line("exit")
        self.assertEqual(session.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(session)

    def test_a_question_the_engine_still_waits_for_is_answered(self) -> None:
        """The request's answer arrives, yet its waiting question is answered."""
        session = self.start_session(self.workplace)
        session.type_line("ask and hold the answer")
        session.wait_for(
            lambda shown: all(
                fragment in self.flat(shown)
                for fragment in (
                    "question from the agent",
                    "1 of 2 · 1 still waiting",
                    "which release should follow this one?",
                    "a patch release — the same feature set",
                    "which notes should be published?",
                    "your own answer: (type it here)",
                )
            ),
            "the two questions asked together were not shown as one list",
        )

        # The first question is answered, and the request's own answer arrives
        # while the second question still waits for its decision.
        session.send("\r")
        session.wait_for(
            lambda shown: "The release decision is patch." in self.flat(shown)
            and "which notes should be published?" in self.flat(shown),
            "the question the answered request still waits for stopped being shown",
        )
        self.assertEqual(
            self.decisions(),
            [{"question": "q-held", "selected": ["patch"], "text": ""}],
            "the picked answer did not reach exactly the question that asked it",
        )

        # The engine's output has ended and only its input carries decisions:
        # answering the question it still waits for reaches its own record.
        session.send(DOWN)
        session.send("\r")
        session.wait_for(
            lambda shown: len(self.decisions()) == 2,
            "the answer to the question the engine still waits for never reached "
            "its own record",
        )
        self.assertEqual(
            self.decisions(),
            [
                {"question": "q-held", "selected": ["patch"], "text": ""},
                {"question": "q-held", "selected": ["full"], "text": ""},
            ],
            "an answer was recorded against a question it was not given for",
        )
        session.wait_for(
            lambda shown: "question from the agent" not in self.flat(shown)
            and "state: ready for the next message" in self.flat(shown),
            "the session did not settle after the last question was answered",
        )

        session.type_line("exit")
        self.assertEqual(session.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(session)

    def test_a_question_left_by_a_finished_request_keeps_waiting(self) -> None:
        """A question pending with no request in flight stays, and is answered nowhere."""
        session = self.start_session(self.workplace)
        session.type_line("ask one and leave one")
        session.wait_for(
            lambda shown: all(
                fragment in self.flat(shown)
                for fragment in (
                    "question from the agent",
                    "1 of 2 · 1 still waiting",
                    "which release should follow this one?",
                    "a patch release — the same feature set",
                    "a minor release — one new feature",
                    "which notes should be published?",
                    "your own answer: (type it here)",
                )
            ),
            "the two questions asked together were not shown as one list",
        )
        self.assertTrue(
            self.open_marker.exists(),
            "the questions were only shown once the request that asked them had ended",
        )

        # The first question is answered and the request ends with the second one
        # still waiting for the owner.
        session.send("\r")
        waiting = session.wait_for(
            lambda shown: "The release decision is patch." in self.flat(shown)
            and "which notes should be published?" in self.flat(shown)
            and "still waiting" not in self.flat(shown),
            "the question the finished request left behind stopped being shown",
        )
        self.assertFalse(
            self.open_marker.exists(),
            "the request that left the question waiting never ended",
        )
        self.assertEqual(
            self.decisions(),
            [{"question": "q-next-release", "selected": ["patch"], "text": ""}],
            "the picked answer did not reach exactly the question that asked it",
        )
        remaining = self.flat(waiting)
        self.assertIn("state: waiting for your answer to 1 question(s)", remaining)
        self.assertIn("the short notes — one paragraph", remaining)
        self.assertIn("the full notes — every change", remaining)
        self.assertIn("your own answer: (type it here)", remaining)
        # The answered question left the screen with its own answers.
        self.assertNotIn("a patch release — the same feature set", remaining)
        self.assertNotIn("a minor release — one new feature", remaining)

        # Its answer cannot be delivered to a request that is no longer there:
        # nothing is recorded, and the question keeps its place and keeps waiting.
        session.send(DOWN)
        session.send("\r")
        tried = session.wait_for(
            lambda shown: "the answer could not be delivered" in self.flat(shown),
            "an answer given with no request in flight was not reported as "
            "undelivered",
        )
        self.assertEqual(
            self.decisions(),
            [{"question": "q-next-release", "selected": ["patch"], "text": ""}],
            "an answer was recorded against a request that was no longer waiting "
            "for it",
        )
        still = self.flat(tried)
        self.assertIn("which notes should be published?", still)
        self.assertIn("state: waiting for your answer to 1 question(s)", still)

        # Leaving the question sends nothing at all, and the session stays usable.
        session.send(INTERRUPT)
        left = session.wait_for_text("the question was left unanswered")
        self.assertNotIn("question from the agent", self.flat(left))
        self.assertEqual(
            self.decisions(),
            [{"question": "q-next-release", "selected": ["patch"], "text": ""}],
            "leaving the question delivered an answer on the owner's behalf",
        )

        session.type_line("exit")
        self.assertEqual(session.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(session)

    def test_a_multi_answer_question_marks_entries_together_with_typed_words(
        self,
    ) -> None:
        """Entries are marked one by one and reach the agent with the typed words."""
        session = self.start_session(self.workplace)
        session.type_line("ask which checks")
        session.wait_for(
            lambda shown: all(
                fragment in self.flat(shown)
                for fragment in (
                    "question from the agent",
                    "which checks should run?",
                    "several answers allowed",
                    screen.QUESTION_UNCHECKED + "Lint",
                    screen.QUESTION_UNCHECKED + "Unit tests",
                    screen.QUESTION_UNCHECKED + "End-to-end tests",
                    "your own answer: (type it here)",
                )
            ),
            "the question that accepts several answers was not shown with its "
            "independently markable entries and a free-text answer",
        )
        self.assertTrue(
            self.open_marker.exists(),
            "the question was only shown once the request that asked it had ended",
        )

        # Two entries are marked one after the other, and both stay marked.
        session.send(TAB)
        one = session.wait_for(
            lambda shown: screen.QUESTION_CHECKED + "Lint" in self.flat(shown),
            "the first entry was not marked",
        )
        self.assertIn(screen.QUESTION_UNCHECKED + "Unit tests", self.flat(one))
        session.send(DOWN)
        session.send(TAB)
        two = session.wait_for(
            lambda shown: screen.QUESTION_CHECKED + "Lint" in self.flat(shown)
            and screen.QUESTION_CHECKED + "Unit tests" in self.flat(shown)
            and screen.QUESTION_UNCHECKED + "End-to-end tests" in self.flat(shown),
            "the second entry was not marked beside the first",
        )
        self.assertEqual(
            self.flat(two).count(screen.QUESTION_CHECKED),
            2,
            "the entries marked at once were not both visible",
        )

        # Typed words stand beside the marked entries instead of replacing them.
        session.send("and the audit too")
        typed = session.wait_for(
            lambda shown: "your own answer: and the audit too" in self.flat(shown),
            "the free-text answer was not offered beside the marked entries",
        )
        self.assertIn(screen.QUESTION_CHECKED + "Lint", self.flat(typed))
        self.assertIn(screen.QUESTION_CHECKED + "Unit tests", self.flat(typed))
        self.assertEqual(self.decisions(), [], "typing alone delivered an answer")

        session.send("\r")
        session.wait_for(
            lambda shown: "The checks are lint, unit, and the audit too."
            in self.flat(shown),
            "the agent did not continue with the marked entries and the typed words",
        )
        self.assertEqual(
            self.decisions(),
            [
                {
                    "question": "q-checks",
                    "selected": ["lint", "unit"],
                    "text": "and the audit too",
                }
            ],
            "the delivered answer was not exactly the marked entries and the "
            "typed words",
        )

        session.type_line("exit")
        self.assertEqual(session.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(session)

    def test_a_question_the_engine_keeps_is_shown_at_rest_and_answered(self) -> None:
        """A question waiting in the engine reaches the screen with no request."""
        session = self.start_session(self.workplace)
        session.type_line("leave the questions with the engine")
        listed = session.wait_for(
            lambda shown: all(
                fragment in self.flat(shown)
                for fragment in (
                    "question from the agent",
                    "1 of 2 · 1 still waiting",
                    "which port should it listen on?",
                    "8080 — the default port",
                    "9090 — a second service",
                    "which host should it bind to?",
                    "localhost — this machine only",
                    "0.0.0.0 — every interface",
                    "your own answer: (type it here)",
                )
            ),
            "the questions the engine keeps waiting for were never shown",
        )
        # The request that asked them is over: they wait with no request in
        # flight, and nothing was delivered on the owner's behalf.
        self.assertFalse(
            self.open_marker.exists(), "the request that asked them never ended"
        )
        self.assertEqual(self.decisions(), [], "an answer was delivered unasked")
        shown = self.flat(listed)
        self.assertLess(
            shown.index("which port should it listen on?"),
            shown.index("which host should it bind to?"),
            "the waiting questions were not in the order they were asked",
        )

        # The first question is answered with its second ready-made answer, and
        # that answer is recorded against exactly that question.
        session.send(DOWN)
        session.send("\r")
        first = session.wait_for(
            lambda shown: "answer taken:" in self.flat(shown)
            and "2 of 2 · 0 still waiting" in self.flat(shown),
            "the answered question did not leave the list",
        )
        self.assertEqual(
            self.decisions(),
            [{"question": "q-waiting", "selected": ["9090"], "text": ""}],
            "the picked answer did not reach the question that asked it",
        )
        remaining = self.flat(first)
        self.assertNotIn("8080 — the default port", remaining)
        self.assertNotIn("9090 — a second service", remaining)
        self.assertIn("which host should it bind to?", remaining)
        self.assertIn("your own answer: (type it here)", remaining)

        # The other one is answered with the owner's own words, and only that
        # question receives them.
        session.send("the host my colleague uses")
        typed = session.wait_for(
            lambda shown: "your own answer: the host my colleague uses"
            in self.flat(shown),
            "the words typed for the question were not shown in it",
        )
        self.assertEqual(
            self.decisions(),
            [{"question": "q-waiting", "selected": ["9090"], "text": ""}],
            "typing alone delivered an answer",
        )
        session.send("\r")
        session.wait_for(
            lambda shown: len(self.decisions()) == 2,
            "the typed answer never reached the engine's question record",
        )
        self.assertEqual(
            self.decisions()[1],
            {
                "question": "q-waiting",
                "selected": [],
                "text": "the host my colleague uses",
            },
            "the typed answer was not recorded against the question it was "
            "typed for",
        )
        self.assertIn("which host should it bind to?", self.flat(typed))
        session.wait_for(
            lambda shown: "question from the agent" not in self.flat(shown),
            "an answered question stayed on the screen",
        )
        observed = wait_for_question_states(
            self.question_states,
            ["answered", "answered"],
            "the engine still waited for a question the owner had answered",
        )
        self.assertEqual(
            observed,
            ["answered", "answered"],
            "the engine still waited for a question the owner had answered",
        )

        session.type_line("exit")
        self.assertEqual(session.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(session)

    def test_a_question_that_arrives_while_the_owner_waits_is_drawn_at_once(
        self,
    ) -> None:
        """The engine starts waiting for two decisions while the owner sits still."""
        session = self.start_session(self.other_place)
        session.wait_for(
            lambda shown: "project: none (no project is set)" in self.flat(shown)
            and "release: " in self.flat(shown),
            "the session with no project never settled",
        )
        # The read the session opens with is over: nothing reads the engine
        # behind it, so what follows is drawn by the session's own waiting read.
        time.sleep(0.5)
        self.assertEqual(
            self.starts(), [], "the session sent a request before anything was asked"
        )

        # The agent needs two decisions; the engine keeps them waiting while the
        # owner sends nothing at all.
        self.questions_state.write_text(
            json.dumps(
                [
                    {
                        "project": "acme",
                        "id": "q-port",
                        "question": "which port should it listen on?",
                        "state": "pending",
                        "options": [
                            {
                                "id": "8080",
                                "label": "8080",
                                "description": "the default port",
                            },
                            {
                                "id": "9090",
                                "label": "9090",
                                "description": "a second service",
                            },
                        ],
                    },
                    {
                        "project": "acme",
                        "id": "q-host",
                        "question": "which host should it bind to?",
                        "state": "pending",
                        "options": [
                            {
                                "id": "localhost",
                                "label": "localhost",
                                "description": "this machine only",
                            },
                            {
                                "id": "any",
                                "label": "0.0.0.0",
                                "description": "every interface",
                            },
                        ],
                    },
                ]
            ),
            encoding="utf-8",
        )
        shown = session.wait_for(
            lambda text: all(
                fragment in self.flat(text)
                for fragment in (
                    "question from the agent",
                    "1 of 2 · 1 still waiting",
                    "which port should it listen on?",
                    "8080 — the default port",
                    "9090 — a second service",
                    "which host should it bind to?",
                    "localhost — this machine only",
                    "0.0.0.0 — every interface",
                    "your own answer: (type it here)",
                    "state: waiting for your answer to 2 question(s)",
                )
            ),
            "the question that arrived while the owner waited was never drawn",
        )
        self.assertEqual(
            self.starts(),
            [],
            "the question was only shown after a request of the owner's own",
        )
        self.assertIn("project: none (no project is set)", self.flat(shown))

        # The owner picks the second answer of the first question, and exactly it
        # reaches the question that asked it.
        session.send(DOWN)
        session.send("\r")
        session.wait_for(
            lambda text: len(self.decisions()) == 1 and "answer taken:" in self.flat(text),
            "the picked answer never reached the engine's question record",
        )
        self.assertEqual(
            self.decisions(),
            [{"question": "q-port", "selected": ["9090"], "text": ""}],
            "the picked answer did not reach exactly the question that asked it",
        )

        # The other one is answered with the owner's own words, and only that
        # question receives them.
        session.send("the host my colleague uses")
        session.send("\r")
        session.wait_for(
            lambda text: len(self.decisions()) == 2
            and "question from the agent" not in self.flat(text),
            "the typed answer never reached the engine's question record",
        )
        self.assertEqual(
            self.decisions()[1],
            {
                "question": "q-host",
                "selected": [],
                "text": "the host my colleague uses",
            },
            "the typed answer was not delivered as exactly the owner's words",
        )
        observed = wait_for_question_states(
            self.question_states,
            ["answered", "answered"],
            "the engine still waited for a question the owner had answered",
        )
        self.assertEqual(
            observed,
            ["answered", "answered"],
            "the engine still waited for a question the owner had answered",
        )

        session.type_line("exit")
        self.assertEqual(session.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(session)

    def test_a_question_already_waiting_when_the_session_opens_is_shown(self) -> None:
        """The state read at the session's first moment draws the waiting question."""
        self.questions_state.write_text(
            json.dumps(
                [
                    {
                        "project": "acme",
                        "id": "q-open",
                        "question": "which database should the service use?",
                        "state": "pending",
                        "options": [
                            {
                                "id": "postgres",
                                "label": "Postgres",
                                "description": "the managed instance",
                            },
                            {
                                "id": "sqlite",
                                "label": "SQLite",
                                "description": "one file beside the code",
                            },
                        ],
                    }
                ]
            ),
            encoding="utf-8",
        )
        session = self.start_session(self.other_place)
        shown = session.wait_for(
            lambda text: all(
                fragment in self.flat(text)
                for fragment in (
                    "question from the agent",
                    "which database should the service use?",
                    "Postgres — the managed instance",
                    "SQLite — one file beside the code",
                    "your own answer: (type it here)",
                    "state: waiting for your answer to 1 question(s)",
                )
            ),
            "the question waiting when the session opened was not drawn at rest",
        )
        self.assertEqual(
            self.starts(),
            [],
            "the session sent a request to see the question it already had",
        )
        self.assertEqual(
            self.decisions(), [], "an answer was delivered without the owner giving one"
        )
        self.assertIn("project: none (no project is set)", self.flat(shown))

        # The owner picks the second answer, and exactly it reaches the question.
        session.send(DOWN)
        session.send("\r")
        taken = session.wait_for(
            lambda text: len(self.decisions()) == 1
            and "answer taken:" in self.flat(text),
            "the picked answer never reached the question the engine kept",
        )
        self.assertEqual(
            self.decisions(),
            [{"question": "q-open", "selected": ["sqlite"], "text": ""}],
            "the picked answer did not reach the question that asked it",
        )
        self.assertNotIn("question from the agent", self.flat(taken))

        session.type_line("exit")
        self.assertEqual(session.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(session)

    def test_the_checks_the_engine_keeps_are_marked_together_with_typed_words(
        self,
    ) -> None:
        """A question kept by the engine accepts several marked answers."""
        session = self.start_session(self.workplace)
        session.type_line("leave the checks with the engine")
        session.wait_for(
            lambda shown: all(
                fragment in self.flat(shown)
                for fragment in (
                    "which checks should run?",
                    "several answers allowed",
                    screen.QUESTION_UNCHECKED + "Lint",
                    screen.QUESTION_UNCHECKED + "Unit tests",
                    screen.QUESTION_UNCHECKED + "End-to-end tests",
                    "your own answer: (type it here)",
                )
            ),
            "the multi-answer question the engine keeps was never shown",
        )

        session.send(TAB)
        session.wait_for(
            lambda shown: screen.QUESTION_CHECKED + "Lint" in self.flat(shown),
            "the first entry was not marked",
        )
        session.send(DOWN)
        session.send(TAB)
        session.wait_for(
            lambda shown: screen.QUESTION_CHECKED + "Lint" in self.flat(shown)
            and screen.QUESTION_CHECKED + "Unit tests" in self.flat(shown)
            and screen.QUESTION_UNCHECKED + "End-to-end tests" in self.flat(shown),
            "the entries were not marked together",
        )
        session.send("and the audit too")
        session.wait_for(
            lambda shown: "your own answer: and the audit too" in self.flat(shown),
            "the free-text answer was not offered beside the marked entries",
        )
        self.assertEqual(self.decisions(), [], "typing alone delivered an answer")

        session.send("\r")
        session.wait_for(
            lambda shown: len(self.decisions()) == 1,
            "the marked entries never reached the engine's question record",
        )
        self.assertEqual(
            self.decisions(),
            [
                {
                    "question": "q-waiting-checks",
                    "selected": ["lint", "unit"],
                    "text": "and the audit too",
                }
            ],
            "the delivered answer was not exactly the marked entries and the "
            "typed words",
        )
        observed = wait_for_question_states(
            self.question_states,
            ["answered"],
            "the engine still waited for the question the owner had answered",
        )
        self.assertEqual(
            observed,
            ["answered"],
            "the engine still waited for the question the owner had answered",
        )

        session.type_line("exit")
        self.assertEqual(session.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(session)

    def test_the_project_modes_show_one_projects_messages_or_every_message(
        self,
    ) -> None:
        """No project shows every message, a set project shows only its own."""

        def fresh(name: str) -> dict:
            """A terminal whose conversation is kept apart from the other modes."""
            env = dict(self.terminal_env)
            env["FORGEL_CODE_HOME"] = str(self.base / "observation" / name)
            return env

        # -- no project set: the report the session opens with -------------
        # The daemon's report already holds the work of two projects when the
        # session opens: the state read at the session's first moment shows both
        # of them, and no project is adopted from that report.
        held = self.base / "observation" / "held-projects.json"
        held.write_text(
            json.dumps(
                [
                    {
                        "id": "acme-1",
                        "name": "acme",
                        "tasks": [
                            {
                                "id": "a-1",
                                "state": "pending",
                                "title": "acme entry point",
                            }
                        ],
                    },
                    {
                        "id": "beta-1",
                        "name": "beta",
                        "tasks": [
                            {
                                "id": "b-1",
                                "state": "pending",
                                "title": "beta entry point",
                            }
                        ],
                    },
                ]
            ),
            encoding="utf-8",
        )
        opened_env = fresh("no-project-held")
        opened_env["DELIVERY_PROJECTS"] = str(held)
        plain = self.start_session(self.other_place, opened_env)
        opening = plain.wait_for(
            lambda shown: "project: none (no project is set)" in self.flat(shown)
            and "queued 2, next: a-1 acme entry point" in self.flat(shown)
            and "acme-1" in self.flat(shown)
            and "beta-1" in self.flat(shown),
            "the report the session opened with named no project's work",
        )
        self.assertEqual(
            self.starts(),
            [],
            "the session sent a request to read the report it opened with",
        )
        self.assertIn("project: none (no project is set)", self.flat(opening))
        # The work area shows the daemon's work unfiltered: the queued count
        # covers every project the daemon holds, with no project of its own.
        self.assertIn("queued 2, next: a-1 acme entry point", self.flat(opening))
        self.assertNotIn("project: acme", self.flat(opening))
        plain.type_line("report the news")
        everything = plain.wait_for_text(
            "the acme work moved",
            "the other work moved",
            "a message of no project",
        )
        self.assertIn("project: none (no project is set)", self.flat(everything))
        self.assertIn(
            "queued 2, next: a-1 acme entry point", self.flat(everything)
        )
        self.assertNotIn("project: acme", self.flat(everything))
        # The project the engine is working on is not adopted from its answer.
        self.assertNotIn("engine-work", self.flat(everything))
        plain.type_line("exit")
        self.assertEqual(plain.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(plain)

        # -- no project set: the report a request produces ------------------
        # The daemon takes on the work of two different projects while the
        # session is open; the state the session reads after that request
        # reports both, and no project is adopted from them.
        started_env = fresh("no-project-started")
        started_env["DELIVERY_PROJECTS"] = str(
            self.base / "observation" / "started-projects.json"
        )
        plain = self.start_session(self.other_place, started_env)
        plain.wait_for(
            lambda shown: "project: none (no project is set)" in self.flat(shown)
            and "no task in progress" in self.flat(shown),
            "the session with no project never stated it plainly",
        )
        plain.type_line("start the new work")
        started = plain.wait_for(
            lambda shown: "acme-1" in self.flat(shown) and "beta-1" in self.flat(shown),
            "the daemon's report of two projects' work never appeared",
        )
        self.assertIn("project: none (no project is set)", self.flat(started))
        self.assertIn("queued 2, next: a-1 acme entry point", self.flat(started))
        self.assertNotIn("project: acme", self.flat(started))
        plain.type_line("exit")
        self.assertEqual(plain.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(plain)

        # -- no project set: the report that arrives while the owner waits ---
        # The daemon takes on the work of two different projects while the owner
        # sends nothing at all: the report reaches the screen as it arrives, and
        # neither project becomes the session's own.
        late_env = fresh("no-project-late")
        late_projects = self.base / "observation" / "late-projects.json"
        late_env["DELIVERY_PROJECTS"] = str(late_projects)
        plain = self.start_session(self.other_place, late_env)
        plain.wait_for(
            lambda shown: "project: none (no project is set)" in self.flat(shown)
            and "no task in progress" in self.flat(shown),
            "the session with no project never stated it plainly",
        )
        asked_before = len(self.starts())
        late_projects.write_text(
            json.dumps(
                [
                    {
                        "id": "acme-1",
                        "name": "acme",
                        "tasks": [
                            {
                                "id": "a-1",
                                "state": "pending",
                                "title": "acme entry point",
                            }
                        ],
                    },
                    {
                        "id": "beta-1",
                        "name": "beta",
                        "tasks": [
                            {
                                "id": "b-1",
                                "state": "pending",
                                "title": "beta entry point",
                            }
                        ],
                    },
                ]
            ),
            encoding="utf-8",
        )
        arrived = plain.wait_for(
            lambda shown: "acme-1" in self.flat(shown) and "beta-1" in self.flat(shown),
            "the daemon's report that arrived while the owner waited never appeared",
        )
        self.assertEqual(
            len(self.starts()),
            asked_before,
            "the session sent a request to see the report that arrived by itself",
        )
        self.assertIn("project: none (no project is set)", self.flat(arrived))
        # The work the daemon took on reaches the work area while the owner
        # waits, unfiltered and attributed to no project of its own.
        self.assertIn("queued 2, next: a-1 acme entry point", self.flat(arrived))
        self.assertNotIn("project: acme", self.flat(arrived))
        plain.type_line("exit")
        self.assertEqual(plain.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(plain)

        # -- no project set: one project's work moves -----------------------
        # Both projects' work is on screen; one of them moves on. Its own
        # message changes, while the other project's message and the earlier
        # report stay where they were, so no project's message is dropped and
        # no project becomes the session's own.
        moving = self.base / "observation" / "moving-projects.json"
        moving.write_text(
            json.dumps(
                [
                    {
                        "id": "acme-1",
                        "name": "acme",
                        "tasks": [
                            {
                                "id": "a-1",
                                "state": "pending",
                                "title": "acme entry point",
                            }
                        ],
                    },
                    {
                        "id": "beta-1",
                        "name": "beta",
                        "tasks": [
                            {
                                "id": "b-1",
                                "state": "pending",
                                "title": "beta entry point",
                            }
                        ],
                    },
                ]
            ),
            encoding="utf-8",
        )
        moving_env = fresh("no-project-moving")
        moving_env["DELIVERY_PROJECTS"] = str(moving)
        plain = self.start_session(self.other_place, moving_env)
        plain.wait_for(
            lambda shown: "acme (acme-1): queued 1, next: a-1 acme entry point"
            in self.flat(shown)
            and "beta (beta-1): queued 1, next: b-1 beta entry point"
            in self.flat(shown),
            "the work of both projects never appeared",
        )
        plain.type_line("move one project's work")
        changed = plain.wait_for(
            lambda shown: "acme (acme-1): in progress: a-1 acme entry point"
            in self.flat(shown),
            "the moved work of one project never appeared",
        )
        self.assertIn(
            "beta (beta-1): queued 1, next: b-1 beta entry point",
            self.flat(changed),
        )
        self.assertIn(
            "acme (acme-1): queued 1, next: a-1 acme entry point",
            self.flat(changed),
        )
        self.assertIn("project: none (no project is set)", self.flat(changed))
        section = self.section(changed)
        self.assertTrue(
            any(row == "in progress: a-1 acme entry point" for row in section),
            section,
        )
        self.assertTrue(
            any(row == "queued 1, next: b-1 beta entry point" for row in section),
            section,
        )
        self.assertNotIn("project: acme", self.flat(changed))
        # A change of one project's work arrives with no request of the owner's
        # own: the session reads the report while the owner waits, that project's
        # message changes and the other project's message stays where it was.
        later = json.loads(moving.read_text(encoding="utf-8"))
        later[0]["tasks"] = [
            {"id": "a-2", "state": "running", "title": "acme settings"}
        ]
        moving.write_text(json.dumps(later), encoding="utf-8")
        waited = plain.wait_for(
            lambda shown: "acme (acme-1): in progress: a-2 acme settings"
            in self.flat(shown),
            "the work of one project that moved while the owner waited never appeared",
        )
        self.assertIn(
            "beta (beta-1): queued 1, next: b-1 beta entry point",
            self.flat(waited),
        )
        self.assertIn("project: none (no project is set)", self.flat(waited))
        section = self.section(waited)
        self.assertTrue(
            any(row == "in progress: a-2 acme settings" for row in section),
            section,
        )
        self.assertTrue(
            any(row == "queued 1, next: b-1 beta entry point" for row in section),
            section,
        )
        self.assertNotIn("project: acme", self.flat(waited))
        plain.type_line("exit")
        self.assertEqual(plain.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(plain)

        # -- ordinary text goes to the engine as a model request ------------
        asked = self.start_session(self.workplace, fresh("ordinary-text"))
        asked.type_line("use acme")
        answered = asked.wait_for(
            lambda shown: "Understood." in self.flat(shown),
            "the free-text request was never answered by the engine's model",
        )
        self.assertIn("project: none (no project is set)", self.flat(answered))
        self.assertTrue(
            any(
                record.get("text", "").startswith("use acme")
                for record in self.starts()
            ),
            "the owner's text never reached the engine as a model request",
        )
        asked.type_line("exit")
        self.assertEqual(asked.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(asked)

        # -- a project taken from the startup folder -----------------------
        folder_env = fresh("from-folder")
        folder_env["DELIVERY_FOLDER_PROJECT"] = "acme"
        folder = self.start_session(self.workplace, folder_env)
        opening = folder.stable()
        self.assertIn("project: acme (from the startup folder)", self.flat(opening))
        folder.type_line("report the news")
        folder.wait_for_text("the acme work moved")
        folder.wait_for_text("state: ready for the next message")
        self.assertNotIn(
            "a message of no project",
            folder.raw(),
            "a message of no project appeared while a project was set",
        )
        self.assertNotIn(
            "the other work moved",
            folder.raw(),
            "another project's message appeared while a project was set",
        )
        folder.type_line("exit")
        self.assertEqual(folder.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(folder)


if __name__ == "__main__":
    unittest.main()
