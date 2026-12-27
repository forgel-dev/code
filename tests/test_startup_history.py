"""The history shown on client startup is bounded and readable.

A session started in a working place with a long prior conversation opens with
the identity, a bounded recent portion of that history, the work state and the
framed input window all on screen. The older entries stay in the terminal's own
scrollback and in the stored history, and neither the stored history nor the
live conversation after startup is shortened.
"""

from __future__ import annotations

import codecs
import fcntl
import io
import os
import pty
import re
import select
import shlex
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import __version__, interactive, screen  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from forgel_code.terminal import Terminal  # noqa: E402
from forgel_code.transcript import Transcript  # noqa: E402
from forgel_code.screen import (  # noqa: E402
    DONE,
    INPUT_BOTTOM_LEFT,
    INPUT_TOP_LEFT,
    REGION_CODES,
    TEXT,
    Block,
    Composition,
    Item,
    ScreenPainter,
)
from tests.display import Display  # noqa: E402
from tests.fake_daemon import start_daemon, startup_handler  # noqa: E402

PROMPT = interactive.PROMPT

# A history of turns that is far longer than any window the tests use.
TURN_COUNT = 40

# The stand-in engine the real terminal test runs against. It answers the
# commands the session asks on startup and streams a multi-line answer to a
# message.
STUB_ENGINE = textwrap.dedent(
    """\
    import json
    import os
    import sys

    argv = sys.argv[1:]
    command = argv[0] if argv else ""

    def emit(payload):
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + chr(10))
        sys.stdout.flush()

    if command == "version":
        emit({"ok": True, "kind": "version", "text": "0.9.0", "version": "0.9.0"})
    elif command == "project-for":
        emit({"ok": True, "kind": "project_for",
              "folder": argv[1] if len(argv) > 1 else "",
              "project": {"id": "acme", "name": "acme"}})
    elif command == "tasks":
        emit({"ok": True, "tasks": []})
    elif command == "status":
        emit({"ok": True, "release": {"version": "0.9.0", "state": "running"}})
    elif command == "projects":
        emit({"ok": True, "projects": [], "text": ""})
    elif command == "session":
        emit({"ok": True, "project": "acme"})
    elif command == "say":
        answer = os.environ.get("STARTUP_STUB_ANSWER") or "the answer arrived"
        for index in range(0, len(answer), 20):
            emit({"kind": "text",
                  "text": answer[index:index + 20],
                  "project": "acme"})
        emit({"ok": True, "reply": "done"})
    else:
        emit({"ok": True})
    """
)


class Screen(io.StringIO):
    """Output that is a terminal: what is written is drawn on its display."""

    def __init__(self, columns: int = 80, lines: int = 24) -> None:
        super().__init__()
        self.display = Display(columns, lines)

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        super().write(text)
        self.display.write(text)
        return len(text)

    def rows(self) -> list:
        return ["".join(row).rstrip() for row in self.display.rows]

    def visible(self) -> str:
        return "\n".join(self.rows())

    def shown(self) -> str:
        return self.display.text()


def turns(count: int = TURN_COUNT) -> list:
    blocks = []
    for index in range(count):
        blocks.append(Block("owner", text="question %02d" % index))
        blocks.append(
            Block(
                "agent",
                items=[Item(TEXT, {"text": "answer %02d" % index})],
                state=DONE,
            )
        )
    return blocks


def history_rows(rows: list) -> list:
    """The rows on screen that carry a conversation entry."""
    return [
        row for row in rows if re.match(r"^(you question \d|answer \d)", row)
    ]


class StartupHistoryCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        saved = dict(os.environ)
        self.addCleanup(self.restore, saved)
        os.environ.clear()
        os.environ.update({"TERM": "xterm-256color", "NO_COLOR": "1"})

    def restore(self, saved: dict) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def seed(self, workspace: Path, count: int = TURN_COUNT) -> Transcript:
        transcript = Transcript(
            self.home / "session" / "conversations", str(workspace)
        )
        transcript.sync(turns(count))
        return transcript

    def open(
        self,
        workspace: Path,
        size: tuple,
        colour: bool = False,
    ) -> tuple:
        if colour:
            os.environ.pop("NO_COLOR", None)
        else:
            os.environ["NO_COLOR"] = "1"
        columns, lines = size
        out = Screen(columns, lines)
        session = interactive.InteractiveSession(
            Engine(str(self.home / "forgel")),
            Session(self.home / "session" / "session.json"),
            out,
            out,
            terminal=Terminal(out, out, size=size),
            place=str(workspace),
        )
        session.engine_version = "0.5.0"
        session.paint()
        return session, out

    def workspace(self, name: str) -> Path:
        path = self.home / name
        path.mkdir(parents=True, exist_ok=True)
        return path


class BoundedStartupTest(StartupHistoryCase):
    def test_the_first_screen_shows_a_bounded_recent_portion(self) -> None:
        workspace = self.workspace("long")
        self.seed(workspace)
        session, out = self.open(workspace, (100, 30))
        visible = out.visible()
        shown = out.shown()
        rows = out.rows()

        for row in interactive.LOGO:
            self.assertIn(row, visible)
        self.assertIn("Forgel Code %s" % __version__, visible)
        self.assertIn("Engine 0.5.0", visible)
        self.assertIn(PROMPT, visible)
        self.assertTrue(any(row.startswith(INPUT_TOP_LEFT) for row in rows))
        self.assertTrue(any(row.startswith(INPUT_BOTTOM_LEFT) for row in rows))
        self.assertIn("state: ready for the next message", visible)
        self.assertIn("project:", visible)

        # The newest part of the conversation is on screen; the oldest part
        # is above the identity in the terminal's own scrollback.
        self.assertIn("question 39", visible)
        self.assertIn("answer 39", visible)
        self.assertNotIn("question 00", visible)
        self.assertNotIn("answer 00", visible)
        self.assertIn("question 00", "\n".join(out.display.history))
        self.assertIn("question 00", shown)
        self.assertLess(len(history_rows(rows)), 30)

    def test_the_amount_shown_does_not_grow_with_the_stored_history(self) -> None:
        short_workspace = self.workspace("short-history")
        self.seed(short_workspace, TURN_COUNT)
        _, short_out = self.open(short_workspace, (80, 24))

        long_workspace = self.workspace("long-history")
        self.seed(long_workspace, TURN_COUNT * 10)
        _, long_out = self.open(long_workspace, (80, 24))

        self.assertEqual(
            len(history_rows(short_out.rows())),
            len(history_rows(long_out.rows())),
        )
        self.assertNotIn("question 00", long_out.visible())
        self.assertIn("question 399", long_out.visible())

    def test_several_window_sizes_keep_the_regions_visible_and_whole(self) -> None:
        workspace = self.workspace("sizes")
        self.seed(workspace, TURN_COUNT * 2)
        for columns, lines in (
            (100, 30),
            (80, 24),
            (60, 18),
            (40, 14),
            (24, 24),
            (80, 16),
        ):
            session, out = self.open(workspace, (columns, lines))
            visible = out.visible()
            rows = out.rows()
            flat = "".join(visible.splitlines())
            with self.subTest(size=(columns, lines)):
                self.assertIn(PROMPT, visible)
                self.assertIn("state: ready for the next message", flat)
                self.assertTrue(
                    any(row.startswith("project:") for row in rows), visible
                )
                tops = [
                    index
                    for index, row in enumerate(rows)
                    if row.startswith(INPUT_TOP_LEFT)
                ]
                bottoms = [
                    index
                    for index, row in enumerate(rows)
                    if row.startswith(INPUT_BOTTOM_LEFT)
                ]
                self.assertEqual(len(tops), 1, visible)
                self.assertEqual(len(bottoms), 1, visible)
                self.assertLess(tops[0], bottoms[0])
                for row in rows:
                    self.assertLessEqual(screen.visible_width(row), columns, row)
                self.assertLess(len(history_rows(rows)), lines)
                # The block under the input window takes two rows of the
                # screen, so a 24-line screen keeps the newest answer alone.
                if lines >= 24:
                    self.assertIn("answer 79", visible)
                if lines >= 26:
                    self.assertIn("question 79", visible)
                self.assertNotIn("question 00", visible)
                self.assertIn("question 00", "\n".join(out.display.history))
                self.assertIn("question 79", out.shown())

    def test_older_history_stays_reachable_and_stored_history_is_unchanged(
        self,
    ) -> None:
        workspace = self.workspace("reachable")
        transcript = self.seed(workspace)
        before = transcript.path.read_bytes()
        session, out = self.open(workspace, (80, 24))

        self.assertEqual(transcript.path.read_bytes(), before)
        self.assertEqual(len(session.composition.blocks), TURN_COUNT * 2)
        scrollback = "\n".join(out.display.history)
        self.assertIn("question 00", scrollback)
        self.assertNotIn("question 39", scrollback)
        shown = out.shown()
        positions = [
            shown.index("question %02d" % index) for index in range(TURN_COUNT)
        ]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(shown.count("question 00"), 1)
        self.assertEqual(shown.count("answer 09"), 1)
        for index in range(TURN_COUNT):
            self.assertIn("question %02d" % index, shown)
            self.assertIn("answer %02d" % index, shown)

    def test_messages_and_work_after_startup_are_shown_in_full(self) -> None:
        workspace = self.workspace("live")
        self.seed(workspace)
        session, out = self.open(workspace, (80, 24))

        live_lines = ["live line %02d" % index for index in range(30)]
        session.composition.add_owner("a new message after startup")
        session.composition.add_answer()
        session.composition.append_text("\n".join(live_lines))
        session.composition.finish(DONE)
        session.composition.add_activity(["status: live work is moving"])
        session.paint()

        shown = out.shown()
        for line in live_lines:
            self.assertIn(line, shown)
        self.assertIn("a new message after startup", shown)
        self.assertIn("status: live work is moving", shown)
        self.assertIn(PROMPT, out.visible())

    def test_the_opening_state_update_keeps_the_identity_on_screen(self) -> None:
        workspace = self.workspace("opening")
        self.seed(workspace)
        session, out = self.open(workspace, (80, 24))

        session.composition.set_work(
            [
                "release: 0.9.0 running",
                "state: ready for the next message",
            ],
            list(session.composition.project_state),
        )
        session.paint()
        visible = out.visible()
        for row in interactive.LOGO:
            self.assertIn(row, visible)
        self.assertIn("Forgel Code %s" % __version__, visible)
        self.assertIn("Engine 0.5.0", visible)
        self.assertIn("release: 0.9.0 running", visible)


class StartupIdentityTest(StartupHistoryCase):
    def test_long_history_still_shows_the_identity_and_coloured_regions(
        self,
    ) -> None:
        workspace = self.workspace("colour")
        self.seed(workspace)
        session, out = self.open(workspace, (80, 24), colour=True)
        session.section = [
            "in progress: t-1 the work",
            "queued 1, next: t-2 more",
        ]
        session.composition.set_section(session.section)
        session.paint()

        visible_rows = out.rows()
        visible = "\n".join(visible_rows)
        for row in interactive.LOGO:
            self.assertEqual(visible_rows.count(row), 1, visible)
        self.assertIn("Forgel Code %s" % __version__, visible)
        self.assertIn("Engine 0.5.0", visible)
        self.assertIn("in progress: t-1 the work", visible)
        self.assertEqual(
            sum(row.startswith(INPUT_TOP_LEFT) for row in visible_rows), 1
        )
        self.assertEqual(
            sum(row.startswith(INPUT_BOTTOM_LEFT) for row in visible_rows), 1
        )
        raw = out.getvalue()
        for region in ("project", "tasks", "work", "input"):
            code = "\x1b[%sm" % REGION_CODES[region]
            self.assertIn(code, raw, region)

    def test_empty_and_short_history_are_unchanged_by_the_bound(self) -> None:
        empty = self.workspace("empty")
        self.seed(empty, 0)
        session, out = self.open(empty, (80, 24))
        visible = out.visible()
        self.assertEqual(out.rows()[0], interactive.LOGO[0])
        self.assertIn("Forgel Code %s" % __version__, visible)
        self.assertNotIn("earlier lines", out.shown())

        short = self.workspace("short")
        self.seed(short, 2)
        session, out = self.open(short, (80, 26))
        visible = out.visible()
        self.assertEqual(out.rows()[0], interactive.LOGO[0])
        self.assertIn("question 00", visible)
        self.assertIn("answer 01", visible)
        self.assertNotIn("earlier lines", out.shown())

        # The screen is exactly what the painter writes without a bound.
        baseline = Screen(80, 26)
        painter = ScreenPainter(
            baseline.write, identity=session.identity_block(80)
        )
        painter.paint(
            session.composition,
            80,
            26,
            session.composer.text(),
            PROMPT,
            session.composer.caret(),
        )
        self.assertEqual(out.getvalue(), baseline.getvalue())


class RealTerminalStartupCase(unittest.TestCase):
    """The client itself, on a real terminal, opening a long conversation."""

    columns = 80
    lines = 24

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.workspace = (self.home / "workspace").resolve()
        self.workspace.mkdir()
        self.engine = self.write_engine()
        self.daemon = start_daemon(
            self, self.home / "engine-home", handler=startup_handler
        )
        self.session_home = self.home / "session"
        self.transcript = Transcript(
            self.session_home / "conversations", str(self.workspace)
        )
        self.transcript.sync(turns())
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def write_engine(self) -> Path:
        directory = self.home / "bin"
        directory.mkdir()
        script = directory / "startup_stub.py"
        script.write_text(STUB_ENGINE, encoding="utf-8")
        launcher = directory / "forgel"
        launcher.write_text(
            '#!/bin/sh\nexec %s %s "$@"\n'
            % (shlex.quote(sys.executable), shlex.quote(str(script))),
            encoding="utf-8",
        )
        launcher.chmod(
            launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        )
        return launcher

    def start(self, environment: dict, columns=None, lines=None) -> tuple:
        columns = self.columns if columns is None else columns
        lines = self.lines if lines is None else lines
        master, slave = pty.openpty()
        fcntl.ioctl(
            slave,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", lines, columns, 0, 0),
        )
        process = subprocess.Popen(
            [sys.executable, "-m", "forgel_code"],
            cwd=str(self.workspace),
            env=environment,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
            close_fds=True,
        )

        def close() -> None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:  # pragma: no cover
                    process.kill()
                    process.wait(timeout=5)
            for descriptor in (master, slave):
                try:
                    os.close(descriptor)
                except OSError:  # pragma: no cover
                    pass

        self.addCleanup(close)
        return process, master

    def environment(self, **extra: str) -> dict:
        saved = dict(os.environ)
        env = {
            "PATH": saved.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.home),
            "TERM": "xterm-256color",
            "PYTHONPATH": str(ROOT),
            "FORGEL_ENGINE": str(self.engine),
            "FORGEL_CODE_NO_DAEMON": "1",
            "FORGEL_CODE_HOME": str(self.session_home),
            "FORGEL_HOME": str(self.daemon.home),
        }
        env.update(extra)
        return env

    def pump(self, process, master, display, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            ready, _writable, _failed = select.select([master], [], [], 0.05)
            if not ready:
                continue
            try:
                data = os.read(master, 65536)
            except OSError:  # pragma: no cover - client went away
                break
            if not data:  # pragma: no cover - client went away
                break
            display.write(self.decoder.decode(data))
            deadline = time.monotonic() + seconds

    def read_until(self, process, master, display, test, timeout=30.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.pump(process, master, display, 0.1)
            if test(display.text()):
                return
            if process.poll() is not None:  # pragma: no cover - client died
                break
        raise AssertionError(
            "the session never reached the expected screen:\n%s"
            % display.text()[-2000:]
        )

    def settle(self, process, master, display, seconds=0.4) -> None:
        self.pump(process, master, display, seconds)

    def test_long_history_opens_bounded_on_a_real_terminal(self) -> None:
        before = self.transcript.path.read_bytes()
        answer = "\n".join("live line %02d" % index for index in range(30))
        self.daemon.env["STARTUP_STUB_ANSWER"] = answer
        self.addCleanup(self.daemon.env.pop, "STARTUP_STUB_ANSWER", None)
        process, master = self.start(
            self.environment(STARTUP_STUB_ANSWER=answer)
        )
        display = Display(self.columns, self.lines)
        self.read_until(
            process,
            master,
            display,
            lambda shown: PROMPT in shown
            and "release: 0.9.0 running" in shown
            and "state: ready for the next message" in shown,
        )
        self.settle(process, master, display)
        visible_rows = ["".join(row).rstrip() for row in display.rows]
        visible = "\n".join(visible_rows)
        rows = display.text()

        for row in interactive.LOGO:
            self.assertIn(row, visible)
        self.assertIn("Forgel Code %s" % __version__, visible)
        self.assertIn("Engine 0.9.0", visible)
        self.assertIn(PROMPT, visible)
        self.assertTrue(any(row.startswith(INPUT_TOP_LEFT) for row in visible_rows))
        self.assertTrue(
            any(row.startswith(INPUT_BOTTOM_LEFT) for row in visible_rows)
        )
        self.assertIn("project: acme (from the startup folder)", visible)
        self.assertIn("state: ready for the next message", visible)
        self.assertIn("release: 0.9.0 running", visible)
        self.assertIn("question 39", visible)
        self.assertNotIn("question 00", visible)
        self.assertIn("question 00", "\n".join(display.history))
        self.assertLess(len(history_rows(visible_rows)), self.lines)
        self.assertEqual(self.transcript.path.read_bytes(), before)
        for index in (0, 10, 39):
            self.assertEqual(rows.count("question %02d" % index), 1)

        os.write(master, b"a new message\r")
        self.read_until(
            process,
            master,
            display,
            lambda shown: "live line 29" in shown,
        )
        self.settle(process, master, display)
        shown = display.text()
        for line in answer.split("\n"):
            self.assertIn(line, shown)
            self.assertEqual(shown.count(line), 1)
        self.assertIn("a new message", shown)
        self.assertIn(PROMPT, "\n".join("".join(row) for row in display.rows))

    def test_a_short_narrow_window_keeps_the_regions_on_a_real_terminal(
        self,
    ) -> None:
        process, master = self.start(self.environment(), 40, 14)
        display = Display(40, 14)
        self.read_until(
            process,
            master,
            display,
            lambda shown: PROMPT in shown
            and "release: 0.9.0 running" in shown
            and "state: ready for the next message" in shown,
        )
        self.settle(process, master, display)
        visible_rows = ["".join(row).rstrip() for row in display.rows]
        visible = "\n".join(visible_rows)
        self.assertIn(PROMPT, visible)
        self.assertTrue(any(row.startswith(INPUT_TOP_LEFT) for row in visible_rows))
        self.assertTrue(
            any(row.startswith(INPUT_BOTTOM_LEFT) for row in visible_rows)
        )
        self.assertTrue(any(row.startswith("project:") for row in visible_rows))
        self.assertIn("state: ready for the next message", visible)
        self.assertNotIn("question 00", visible)
        self.assertIn("question 00", "\n".join(display.history))
        self.assertLess(len(history_rows(visible_rows)), 14)
        self.assertIn("question 39", display.text())
        self.assertLessEqual(
            visible_rows.index(
                next(row for row in visible_rows if row.startswith(INPUT_TOP_LEFT))
            ),
            visible_rows.index(
                next(
                    row
                    for row in visible_rows
                    if row.startswith(INPUT_BOTTOM_LEFT)
                )
            ),
        )


if __name__ == "__main__":
    unittest.main()
