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
* a project selected through the session's own interface, resumed inside that
  session: the resume is accepted, everything shown as resumed state is that
  project's, no invalid-request rejection appears anywhere in the session, and
  a resume the engine refuses is stated in plain words while the session stays
  usable and the terminal is given back as it was found.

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
import json
import os
import pty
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

# How long the proof waits for one visible step before it fails.
WAIT = 60.0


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
                "DELIVERY_APPLY_ROOT": str(self.workplace),
            }
        )
        self.terminal_env = env
        self.sessions = []

    def tearDown(self) -> None:
        for session in self.sessions:
            session.close()

    # -- helpers ---------------------------------------------------------

    def start_session(self, place: Path, env=None) -> TerminalSession:
        session = TerminalSession(["forgel-code"], place, env or self.terminal_env)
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

    # -- the proof -------------------------------------------------------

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

        session.send("write it down")
        typed = session.wait_for(
            lambda shown: any(
                line.startswith(screen.INPUT_SIDE + " " + PROMPT + "write it down")
                for line in shown.split("\n")
            ),
            "characters typed during the answer never appeared in the input line",
        )
        self.assertTrue(
            self.open_marker.exists(),
            "typing was only possible after the answer had ended",
        )
        self.assertIn("state: the agent is working", typed)
        session.send("\r")

        # The message submitted during the answer is handled afterwards, in the
        # same session: its request starts only once the first one has ended.
        session.wait_for(
            lambda _shown: len(self.starts()) >= 2,
            "the message submitted during the answer never reached the agent",
        )
        starts, ends = self.starts(), self.ends()
        self.assertEqual(starts[0]["text"], "inspect the entry point")
        self.assertTrue(starts[1]["text"].startswith("write it down"))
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
            "\x1b[32mno project selected",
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
        turns = ("inspect the entry point", "write it down", "change the notes")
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

        again.type_line("keep going")
        again.wait_for_text("Continuing the same conversation after the restart.")
        handed = self.starts()[-1]["text"]
        self.assertTrue(handed.startswith("keep going"))
        self.assertIn("Earlier turns of this conversation, in order:", handed)
        carried_turns = ["you: " + message for message in turns]
        for turn in carried_turns:
            self.assertIn(turn, handed, "the next message did not carry an earlier turn")
        carried = [handed.index(turn) for turn in carried_turns]
        self.assertEqual(carried, sorted(carried), "the earlier turns were carried out of order")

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

        session = self.start_session(self.workplace)
        # The owner selects the project through the session's own interface.
        session.type_line("use acme")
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
        session.type_line("resume")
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
        refusing = dict(self.terminal_env)
        refusing["DELIVERY_REFUSE_RESUME"] = "1"
        refused = self.start_session(self.workplace, refusing)
        refused.type_line("use acme")
        refused.wait_for(
            lambda shown: "acme entry point" in flat(shown),
            "the refusing session never showed the selected project",
        )
        refused.type_line("resume")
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
        refused.type_line("just checking")
        refused.wait_for_text("Understood.")
        refused.type_line("exit")
        self.assertEqual(refused.wait(), 0)
        self.leaves_the_terminal_as_it_found_it(refused)

        # With no project selected, resume behaves as it did before the change.
        plain_env = dict(self.terminal_env)
        plain_env["FORGEL_CODE_HOME"] = str(self.base / "observation" / "plain")
        plain = self.start_session(self.other_place, plain_env)
        plain.type_line("resume")
        plain_stated = plain.wait_for(
            lambda shown: "The work is resumed." in flat(shown),
            "resume in a session with no project selected was not accepted",
        )
        self.assertIn("no project selected", flat(plain_stated))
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


if __name__ == "__main__":
    unittest.main()
