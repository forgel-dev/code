"""The work area follows the active project's work as it moves.

While the engine works a project the working-state section names the task in
progress, the task just completed and the next queued task with the counts of
each, for the project the session is on and for no other. Work that moves while
the owner is at the prompt moves the section in the same rows on the screen: no
line is added, nothing above the section is written again, the screen does not
scroll, and the state of the work stands once, in its own place, instead of
being written again beside itself. A session that ends ends as a normal
completion.
"""

from __future__ import annotations

import io
import json
import os
import shlex
import stat
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import interactive, markup, screen  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from forgel_code.terminal import Terminal  # noqa: E402
from tests.display import Display  # noqa: E402

PROMPT = "forgel> "

LABELS = {
    "dialog": "dialog",
    "answer": "answer",
    "state": "state",
    "you": "you",
    "interrupted": "(interrupted)",
    "above": "… %d earlier lines",
    "failed": "(the answer failed)",
}

# The rows of the section, whatever it is saying.
SECTION_PREFIXES = (
    "in progress: ",
    "completed ",
    "queued ",
    "no task in progress",
    "no project selected",
)

# The stand-in engine reads the work of the project it is asked about from a
# file the test changes while the session stays open, and keeps every command it
# was given, so the test states exactly which project was read.
STUB_ENGINE = textwrap.dedent(
    """\
    import json
    import os
    import sys

    argv = sys.argv[1:]
    log = os.environ.get("MOVING_STUB_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv, ensure_ascii=False) + chr(10))
    command = argv[0] if argv else ""
    project = os.environ.get("MOVING_STUB_PROJECT") or ""


    def emit(payload):
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + chr(10))
        sys.stdout.flush()


    def state():
        try:
            with open(os.environ["MOVING_STUB_STATE"], encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return {"tasks": [], "stage": ""}


    if command == "version":
        emit({"ok": True, "kind": "version", "text": "0.5.0", "version": "0.5.0"})
    elif command == "project-for":
        emit({"ok": True, "kind": "project_for", "text": "folder",
              "folder": argv[1] if len(argv) > 1 else "",
              "project": {"id": project, "name": project} if project else None})
    elif command == "tasks":
        emit({"ok": True, "tasks": state().get("tasks") or []})
    elif command == "status":
        release = {"version": "0.9.0", "state": "running"}
        stage = state().get("stage")
        if stage:
            release["stage"] = stage
        emit({"ok": True, "release": release})
    elif command == "projects":
        emit({"ok": True, "projects": [],
              "text": "other: in progress: t-9 work of another project"})
    elif command == "session":
        emit({"ok": True, "project": project or None})
    else:
        emit({"ok": True})
    """
)

def state(tasks, stage=""):
    return {"tasks": tasks, "stage": stage}


def _write_engine(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "moving_stub.py"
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


class Watched(Display):
    """A terminal that keeps the rows it erases from and the rows it writes on."""

    def __init__(self, columns: int = 70, lines: int = 24) -> None:
        super().__init__(columns, lines)
        self.erased: list = []
        self.written: list = []

    def _control(self, parameters: str, final: str) -> None:
        if final == "J":
            self.erased.append(self.row)
        super()._control(parameters, final)

    def _put(self, character: str) -> None:
        self.written.append(len(self.history) + self.row)
        super()._put(character)


class Screen(io.StringIO):
    """Output that is a terminal: what is written is drawn on its display."""

    def __init__(self, columns: int = 70, lines: int = 24) -> None:
        super().__init__()
        self.display = Watched(columns, lines)

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.display.write(text)
        return len(text)

    def text(self) -> str:
        return self.display.text()


def is_live_row(row: str) -> bool:
    """Whether ``row`` belongs to the live part of the screen.

    The live part is the state of the work, the working-state section and the
    framed input window: the rows the session draws where they stand.
    """
    return (
        row.startswith("── state")
        or row.startswith(SECTION_PREFIXES)
        or row.startswith(
            (screen.INPUT_TOP_LEFT, screen.INPUT_BOTTOM_LEFT, screen.INPUT_SIDE)
        )
    )


class MovingCase(unittest.TestCase):
    """A terminal session whose work moves while the owner waits."""

    size = (110, 24)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.engine_path = _write_engine(self.home / "bin")
        self.state_file = self.home / "state.json"
        self.log = self.home / "argv.log"
        self.store = Session(self.home / "session" / "session.json")
        saved = dict(os.environ)
        self.addCleanup(self.restore, saved)
        os.environ.clear()
        os.environ.update(
            {
                "NO_COLOR": "1",
                "FORGEL_CODE_HOME": str(self.home / "session"),
                "MOVING_STUB_STATE": str(self.state_file),
                "MOVING_STUB_LOG": str(self.log),
            }
        )
        self.set_state(state([]))

    def restore(self, saved: dict) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def set_state(self, value) -> None:
        temporary = self.state_file.with_name("state.json.tmp")
        temporary.write_text(json.dumps(value), encoding="utf-8")
        os.replace(temporary, self.state_file)

    def open(self, project: str = "acme") -> interactive.InteractiveSession:
        if project is not None:
            os.environ["MOVING_STUB_PROJECT"] = project
        else:
            os.environ.pop("MOVING_STUB_PROJECT", None)
        self.screen = Screen(*self.size)
        self.session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            self.store,
            self.screen,
            self.screen,
            terminal=Terminal(self.screen, self.screen, size=self.size),
            place=str(self.home),
        )
        self.session.resolve_active_project()
        self.session.refresh()
        self.session.paint()
        return self.session

    def wait(self) -> None:
        """One read beside the input, as the session makes while the owner waits."""
        self.session.read_reported_state()
        self.session.paint()

    def calls(self):
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def layout(self):
        """The screen as the rows above the live part, the section and the input."""
        rows = self.screen_rows()
        top = len(rows) - 1
        while top >= 0 and not rows[top].startswith(screen.INPUT_TOP_LEFT):
            top -= 1
        input_row = rows[top + 1] if 0 <= top < len(rows) - 1 else ""
        index = top - 1
        section_rows = []
        while index >= 0 and rows[index].startswith(SECTION_PREFIXES):
            section_rows.insert(0, rows[index])
            index -= 1
        # The state area and its title stand above the section, in the live part.
        while index >= 0 and rows[index].strip() and is_live_row(rows[index]):
            index -= 1
        return rows[: index + 1], section_rows, input_row

    def screen_rows(self) -> list:
        """Every row the terminal shows, the rows that scrolled off first."""
        return [row.rstrip() for row in self.screen.text().split("\n")]

    def section_span(self) -> tuple:
        """The first and the last row the work area takes, as row numbers."""
        rows = self.screen_rows()
        indexes = [
            index for index, row in enumerate(rows)
            if row.startswith(SECTION_PREFIXES)
        ]
        if not indexes:
            return (len(rows), len(rows))
        return (indexes[0], indexes[-1] + 1)


class MovingWorkTest(MovingCase):
    """The section follows the work of the active project while the session is open."""

    def test_the_work_area_names_the_new_running_and_completed_and_next_work(self) -> None:
        self.open()
        self.set_state(
            state(
                [
                    {"id": "t-1", "state": "running", "title": "add the login screen"},
                    {"id": "t-2", "state": "ready", "title": "write the release notes"},
                    {"id": "t-3", "state": "ready", "title": "publish the release"},
                ]
            )
        )
        self.wait()
        _journal, section, _input = self.layout()
        self.assertEqual(section[0], "in progress: t-1 add the login screen")
        self.assertIn("queued 2, next: t-2 write the release notes", section[1])
        rows_before = len(self.screen.text().split("\n"))

        # The task ends and the next one begins while the session stays open.
        self.set_state(
            state(
                [
                    {"id": "t-1", "state": "done", "title": "add the login screen"},
                    {"id": "t-2", "state": "running", "title": "write the release notes"},
                    {"id": "t-3", "state": "ready", "title": "publish the release"},
                ]
            )
        )
        self.wait()

        _journal, section, _input = self.layout()
        self.assertLessEqual(len(section), 2, section)
        self.assertEqual(section[0], "in progress: t-2 write the release notes")
        self.assertIn("completed 1, last: t-1 add the login screen", section[1])
        self.assertIn("queued 1, next: t-3 publish the release", section[1])
        # The same rows say it: the screen takes no new room for the movement.
        self.assertEqual(len(self.screen.text().split("\n")), rows_before)
        shown = self.screen.text()
        self.assertNotIn("in progress: t-1", shown)
        self.assertNotIn("next: t-2", shown)

    def test_the_movement_writes_only_the_rows_of_the_work_area(self) -> None:
        self.open()
        self.set_state(
            state(
                [
                    {"id": "t-1", "state": "running", "title": "add the login screen"},
                    {"id": "t-2", "state": "ready", "title": "write the release notes"},
                ]
            )
        )
        self.wait()
        before = self.screen_rows()
        start, end = self.section_span()
        self.screen.display.erased.clear()
        self.screen.display.written.clear()

        self.set_state(
            state(
                [
                    {"id": "t-1", "state": "done", "title": "add the login screen"},
                    {"id": "t-2", "state": "running", "title": "write the release notes"},
                    {"id": "t-3", "state": "ready", "title": "publish the release"},
                ]
            )
        )
        self.wait()

        written = sorted(set(self.screen.display.written))
        self.assertTrue(written, "the work area was never drawn")
        self.assertTrue(
            all(start <= row < end for row in written),
            "a row outside the work area was written: %r, the work area takes "
            "rows %d..%d of:\n%s"
            % (written, start, end, self.screen.text()),
        )
        # No row outside the work area changed its content, the input window
        # under it included, so a selection made there stays and copies as it
        # was, and no row left the screen.
        after = self.screen_rows()
        self.assertEqual(after[:start], before[:start], "\n".join(after))
        self.assertEqual(after[end:], before[end:], "\n".join(after))
        self.assertEqual(self.screen.display.history, [], "the screen scrolled")

    def test_the_work_area_copies_as_what_stands_there_when_it_is_copied(self) -> None:
        self.open()
        self.set_state(
            state(
                [
                    {"id": "t-1", "state": "running", "title": "add the login screen"},
                    {"id": "t-2", "state": "ready", "title": "write the release notes"},
                ]
            )
        )
        self.wait()
        replaced = list(self.session.section)

        self.set_state(
            state(
                [
                    {"id": "t-1", "state": "done", "title": "add the login screen"},
                    {"id": "t-2", "state": "running", "title": "write the release notes"},
                    {"id": "t-3", "state": "ready", "title": "publish the release"},
                ]
            )
        )
        self.wait()

        _journal, section, _input = self.layout()
        self.assertNotEqual(section, replaced)
        # What the work area shows is what it holds now, not a history of what
        # it showed: its rows read as the work as it stands, once each.
        self.assertEqual(section, list(self.session.section))
        shown = self.screen.text()
        for line in section:
            self.assertEqual(shown.count(line), 1, shown)
        for line in replaced:
            self.assertNotIn(line, shown)

    def test_an_update_leaves_the_rows_of_the_input_window_as_they_are(self) -> None:
        self.open()
        self.set_state(
            state(
                [
                    {"id": "t-1", "state": "running", "title": "add the login screen"},
                    {"id": "t-2", "state": "ready", "title": "write the release notes"},
                ]
            )
        )
        self.wait()
        for character in "abc":
            self.session.dispatch(Key("char", character))
        self.session.dispatch(Key("left"))
        before = self.screen_rows()
        start, end = self.section_span()
        self.assertTrue(
            end <= len(before) - 1 and before[end].startswith(screen.INPUT_TOP_LEFT),
            "\n".join(before),
        )
        caret_before = (self.screen.display.row, self.screen.display.column)
        self.screen.display.written.clear()

        self.set_state(
            state(
                [
                    {"id": "t-1", "state": "done", "title": "add the login screen"},
                    {"id": "t-2", "state": "running", "title": "write the release notes"},
                ]
            )
        )
        self.wait()

        written = sorted(set(self.screen.display.written))
        self.assertTrue(written, "the work area was never drawn")
        self.assertTrue(
            all(start <= row < end for row in written),
            "a row outside the work area was written: %r" % (written,),
        )
        after = self.screen_rows()
        self.assertEqual(after[end:], before[end:], "\n".join(after))
        self.assertIn(PROMPT + "abc", after[end + 1])
        # The caret stays where the owner left it inside the message.
        self.assertEqual(
            (self.screen.display.row, self.screen.display.column), caret_before
        )

    def test_a_read_that_finds_the_same_work_writes_nothing(self) -> None:
        self.open()
        self.set_state(
            state([{"id": "t-1", "state": "running", "title": "add the login screen"}])
        )
        self.wait()
        before = self.screen.getvalue()
        self.screen.display.erased.clear()
        for _ in range(3):
            self.wait()
        self.assertEqual(self.screen.getvalue(), before)
        self.assertEqual(self.screen.display.erased, [])

    def test_the_work_area_of_no_project_names_no_task_and_reads_no_project(self) -> None:
        self.open(project=None)
        self.set_state(
            state([{"id": "t-1", "state": "running", "title": "another project's work"}])
        )
        self.log.unlink()
        self.wait()

        # The folder set no project and none is taken from the engine.
        self.assertIsNone(self.session.project)
        self.assertEqual(self.session.origin, interactive.NONE)
        _journal, section, _input = self.layout()
        self.assertEqual(section, ["no project selected"])
        self.assertNotIn("another project's work", self.screen.text())
        # What the daemon reports is shown unfiltered and taken for no project.
        self.assertIn("work of another project", self.screen.text())
        for call in self.calls():
            self.assertNotIn(
                "tasks",
                call,
                "a session on no project read the work of a project: %r" % (call,),
            )

    def test_only_the_active_projects_work_is_read_and_shown(self) -> None:
        self.open()
        # The session started in a folder the engine attaches to this project.
        self.assertEqual(self.session.project, "acme")
        self.assertEqual(self.session.origin, interactive.FOLDER)
        self.log.unlink()
        self.set_state(
            state([{"id": "t-1", "state": "running", "title": "acme's work"}])
        )
        self.wait()

        self.assertIn(["tasks", "--project", "acme", "--json"], self.calls())
        for call in self.calls():
            if "tasks" in call:
                self.assertEqual(call[:3], ["tasks", "--project", "acme"], call)
        self.assertIn("in progress: t-1 acme's work", self.screen.text())
        self.assertNotIn("work of another project", self.screen.text())

    def test_a_task_the_engine_reports_as_over_leaves_the_running_work(self) -> None:
        self.open()
        self.set_state(
            state([{"id": "t-1", "state": "running", "title": "the only task"}])
        )
        self.wait()
        self.set_state(
            state([{"id": "t-1", "state": "done", "title": "the only task"}])
        )
        self.wait()

        _journal, section, _input = self.layout()
        self.assertEqual(section, ["completed 1, last: t-1 the only task"])

    def test_a_failed_read_leaves_the_work_area_as_it_stands(self) -> None:
        self.open()
        self.set_state(
            state([{"id": "t-1", "state": "running", "title": "add the login screen"}])
        )
        self.wait()
        before = list(self.session.section)

        # The engine cannot answer any more: the work area keeps what it shows
        # instead of emptying itself.
        broken = self.home / "broken"
        broken.mkdir()
        launcher = broken / "forgel"
        launcher.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR)
        self.session.engine = Engine(str(launcher))
        self.wait()

        self.assertEqual(self.session.section, before)


class StateInPlaceTest(unittest.TestCase):
    """The state of the work stands once and is replaced where it stands."""

    def test_the_state_is_not_written_again_beside_itself(self) -> None:
        comp = screen.Composition(dict(LABELS), markup.RAW)
        comp.set_work(["state: ready for the next message"], ["project: one"])
        display = Watched(50, 20)
        painter = screen.ScreenPainter(display.write, 50)
        painter.paint(comp, 50, 20, "", PROMPT, 0)

        comp.set_work(["state: the agent is working"], ["project: one"])
        painter.paint(comp, 50, 20, "", PROMPT, 0)
        painter.paint(comp, 50, 20, "", PROMPT, 0)

        shown = display.text()
        self.assertEqual(shown.count("── state"), 1, shown)
        self.assertEqual(shown.count("project: one"), 1, shown)
        self.assertEqual(shown.count("state: ready for the next message"), 0, shown)
        self.assertEqual(shown.count("state: the agent is working"), 1, shown)
        self.assertEqual(display.history, [], "the state scrolled the screen")

    def test_a_state_that_says_what_it_says_writes_nothing(self) -> None:
        comp = screen.Composition(dict(LABELS), markup.RAW)
        comp.set_work(["state: ready for the next message"], ["project: one"])
        display = Watched(50, 20)
        painter = screen.ScreenPainter(display.write, 50)
        painter.paint(comp, 50, 20, "", PROMPT, 0)
        before = "".join("".join(row) for row in display.rows)
        display.erased.clear()

        painter.paint(comp, 50, 20, "", PROMPT, 0)

        self.assertEqual(display.erased, [])
        self.assertEqual("".join("".join(row) for row in display.rows), before)


class EndingTest(MovingCase):
    """A session that ends ends as a normal completion."""

    def test_the_session_ends_as_a_normal_completion(self) -> None:
        self.open()
        self.set_state(
            state([{"id": "t-1", "state": "running", "title": "add the login screen"}])
        )
        self.wait()
        self.session.terminal.eof = True

        self.assertEqual(self.session.run(), 0)
        self.assertTrue(self.session.terminal.left, "the terminal was not given back")

    def test_nothing_is_written_after_the_session_ended(self) -> None:
        self.open()
        self.session.terminal.eof = True
        self.assertEqual(self.session.run(), 0)
        before = self.screen.getvalue()

        self.wait()
        self.session.paint()

        self.assertEqual(self.screen.getvalue(), before)


if __name__ == "__main__":
    unittest.main()
