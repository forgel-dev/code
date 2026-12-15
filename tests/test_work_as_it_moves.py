"""The work area follows the active project's work as it moves.

While the engine works a project the working-state section names the task in
progress, the task just completed and the next queued task with the counts of
each, for the project the session is on and for no other. With no project set
the working-state section shows the work the daemon reports for every project it
holds, unfiltered, each project's own work under its own name and attributed to
no project of the session's own. Work that moves while
the owner is at the prompt moves the section in the same rows on the screen: no
line is added, nothing above the section is written again, the screen does not
scroll, and the state of the work stands once, in its own place, instead of
being written again beside itself. A session that ends ends as a normal
completion.
"""

from __future__ import annotations

import codecs
import fcntl
import io
import json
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
)

# The stand-in engine reads the work of the project it is asked about from a
# file the test changes while the session stays open, and keeps every command it
# was given, so the test states exactly which project was read.
STUB_ENGINE = textwrap.dedent(
    """\
    import json
    import os
    import sys
    import time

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
        wanted = ""
        if "--project" in argv:
            wanted = argv[argv.index("--project") + 1]
        work = state().get("work") or {}
        if wanted and wanted in work:
            emit({"ok": True, "tasks": work[wanted]})
        else:
            emit({"ok": True, "tasks": state().get("tasks") or []})
    elif command == "status":
        release = {"version": "0.9.0", "state": "running"}
        stage = state().get("stage")
        if stage:
            release["stage"] = stage
        emit({"ok": True, "release": release})
    elif command == "projects":
        held = state()
        emit({"ok": True, "projects": held.get("projects") or [],
              "text": held.get("projects_text") or ""})
    elif command == "session":
        emit({"ok": True, "project": project or None})
    elif command == "say":
        for step in state().get("say") or []:
            if "sleep" in step:
                time.sleep(float(step["sleep"]))
            elif "text" in step:
                emit({"kind": "text", "text": step["text"], "project": project})
            elif "final" in step:
                emit(dict(step["final"]))
                raise SystemExit(0)
        emit({"ok": True, "reply": "done"})
    else:
        emit({"ok": True})
    """
)

def state(tasks, stage="", projects=None, projects_text=None, work=None, say=None):
    """The state the stand-in engine answers with, exactly as a test states it.

    The daemon's report names the projects of ``projects`` and says what each of
    them is doing in ``projects_text``; the work of a project read on its own
    key is taken from ``work``. A test that states no report keeps the one
    message of a project that belongs to no project of the session's own.
    """
    return {
        "tasks": tasks,
        "stage": stage,
        "projects": list(projects or []),
        "projects_text": (
            "other: in progress: t-9 work of another project"
            if projects_text is None
            else projects_text
        ),
        "work": dict(work or {}),
        "say": list(say or []),
    }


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


def is_section_line(row: str) -> bool:
    """Whether ``row`` belongs to the working-state section."""
    return (
        row.startswith(SECTION_PREFIXES)
        or row.startswith("  ")
        or (
            row.endswith(")")
            and " (" in row
            and not row.startswith(("*", "▸", "•", "…"))
        )
    )


def is_live_row(row: str) -> bool:
    """Whether ``row`` belongs to the live part of the screen.

    The live part is the state of the work, the working-state section and the
    framed input window: the rows the session draws where they stand.
    """
    return (
        row.startswith("── state")
        or is_section_line(row)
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
        # The work area keeps its rows, a part it has nothing to say about
        # leaving its row empty, so a row of it may be blank.
        while index >= 0 and (rows[index] == "" or is_section_line(rows[index])):
            if is_section_line(rows[index]):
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
        """The first and the last row the work area takes, as row numbers.

        The work area keeps its two rows above the input window, so the rows it
        takes are the two that end where the input window begins, whether or
        not the part each row says anything is empty.
        """
        rows = self.screen_rows()
        top = len(rows) - 1
        while top >= 0 and not rows[top].startswith(screen.INPUT_TOP_LEFT):
            top -= 1
        if top < 0:
            return (len(rows), len(rows))
        return (max(0, top - screen.MAX_SECTION_ROWS), top)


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

        # The section keeps its two rows and names the moved work, while the
        # reported status changes join the dialog in the order reported.
        _journal, section, _input = self.layout()
        self.assertLessEqual(len(section), 2, section)
        self.assertEqual(section[0], "in progress: t-2 write the release notes")
        self.assertIn("completed 1, last: t-1 add the login screen", section[1])
        self.assertIn("queued 1, next: t-3 publish the release", section[1])
        shown = self.screen.text()
        transitions = [
            "▸ task t-1 add the login screen: running → done",
            "▸ task t-2 write the release notes: ready → running",
        ]
        positions = [shown.find(line) for line in transitions]
        self.assertTrue(all(position >= 0 for position in positions), shown)
        self.assertEqual(positions, sorted(positions), shown)
        self.assertNotIn("in progress: t-1", shown)
        self.assertNotIn("next: t-2", shown)

    def test_the_movement_writes_the_activity_entries_and_keeps_the_input_window(self) -> None:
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
        before_journal, _before_section, before_input = self.layout()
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
        self.assertTrue(written, "the movement was never drawn")
        after_journal, after_section, after_input = self.layout()
        # The earlier journal stays as it was; the reported changes join it in
        # the order the engine reported them.
        self.assertEqual(after_journal[: len(before_journal)], before_journal)
        added = "\n".join(after_journal[len(before_journal):])
        self.assertIn("▸ task t-1 add the login screen: running → done", added)
        self.assertIn("▸ task t-2 write the release notes: ready → running", added)
        # The work area still says the moved work in its own two rows, and the
        # input window stands whole under it with its text unchanged.
        self.assertEqual(after_input, before_input)
        self.assertLessEqual(len(after_section), 2, after_section)
        self.assertEqual(after_section[0], "in progress: t-2 write the release notes")
        rows = self.screen_rows()
        self.assertEqual(
            sum(1 for row in rows if row.startswith(screen.INPUT_TOP_LEFT)), 1
        )
        self.assertEqual(
            sum(1 for row in rows if row.startswith(screen.INPUT_BOTTOM_LEFT)), 1
        )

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
        _journal, _section, before_input = self.layout()
        start, end = self.section_span()
        self.assertTrue(
            end <= len(before) - 1 and before[end].startswith(screen.INPUT_TOP_LEFT),
            "\n".join(before),
        )
        caret_column = self.screen.display.column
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
        self.assertTrue(written, "the movement was never drawn")
        after = self.screen_rows()
        _journal, after_section, after_input = self.layout()
        self.assertEqual(after_input, before_input)
        self.assertIn(PROMPT + "abc", after_input)
        self.assertEqual(after_section[0], "in progress: t-2 write the release notes")
        # The caret stays where the owner left it inside the message, on the
        # input row the window still draws under the work area.
        self.assertEqual(after[self.screen.display.row], after_input)
        self.assertEqual(self.screen.display.column, caret_column)
        self.assertEqual(
            sum(1 for row in after if row.startswith(screen.INPUT_TOP_LEFT)), 1
        )

    def test_a_part_that_appears_keeps_the_work_area_in_its_place(self) -> None:
        self.open()
        self.set_state(
            state([{"id": "t-1", "state": "running", "title": "add the login screen"}])
        )
        self.wait()
        before = self.screen_rows()
        start, end = self.section_span()
        self.assertTrue(before[start].startswith("in progress: "), before[start])
        # The part with nothing to count leaves its row empty, so the work area
        # already takes its two rows and says nothing it was not given.
        self.assertEqual(before[end - 1], "", before[end - 1])
        self.screen.display.written.clear()
        self.screen.display.erased.clear()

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

        after = self.screen_rows()
        _before_journal, _before_section, before_input = self.layout()
        after_journal, after_section, after_input = self.layout()
        # The counts appeared inside the work area's own two rows directly
        # above the input window, and the reported changes joined the journal
        # above it in order.
        self.assertEqual(len(after_section), 2, after_section)
        self.assertIn("completed 1, last: t-1 add the login screen", after_section[1])
        self.assertIn("queued 1, next: t-3 publish the release", after_section[1])
        self.assertEqual(after_input, before_input)
        shown = "\n".join(after_journal)
        self.assertIn("▸ task t-1 add the login screen: running → done", shown)
        self.assertNotIn("▸ task t-2 write the release notes: running", shown)
        self.assertEqual(
            sum(1 for row in after if row.startswith(screen.INPUT_TOP_LEFT)), 1
        )
        self.assertEqual(
            sum(1 for row in after if row.startswith(screen.INPUT_BOTTOM_LEFT)), 1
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

    def test_the_work_area_of_no_project_shows_the_daemons_work_unfiltered(self) -> None:
        projects = [
            {"id": "acme-1", "name": "acme"},
            {"id": "beta-1", "name": "beta"},
        ]
        self.open(project=None)
        self.set_state(
            state(
                [],
                projects=projects,
                projects_text="",
                work={
                    "acme-1": [
                        {"id": "a-1", "state": "running", "title": "acme's work"},
                        {"id": "a-2", "state": "ready", "title": "acme's next"},
                    ],
                    "beta-1": [
                        {"id": "b-1", "state": "done", "title": "beta's finished"},
                        {"id": "b-2", "state": "ready", "title": "beta's next"},
                    ],
                },
            )
        )
        self.log.unlink()
        self.wait()

        # The folder set no project and none is taken from the engine.
        self.assertIsNone(self.session.project)
        self.assertEqual(self.session.origin, interactive.NONE)
        _journal, section, _input = self.layout()
        # Every project's work reaches the work area, unfiltered, each project's
        # own work under its own name and attributed to no project of the
        # session's own.
        self.assertEqual(
            section,
            [
                "acme (acme-1)",
                "  in progress: a-1 acme's work",
                "  queued 1, next: a-2 acme's next",
                "beta (beta-1)",
                "  completed 1, last: b-1 beta's finished"
                " \u00b7 queued 1, next: b-2 beta's next",
            ],
        )
        self.assertIn("project: none (no project is set)", self.screen.text())
        # The work of every project the daemon reports is read on that
        # project's own key and never attributed to the session.
        for key in ("acme-1", "beta-1"):
            self.assertIn(["tasks", "--project", key, "--json"], self.calls())
        for call in self.calls():
            if call[:1] == ["tasks"] and "--project" in call:
                self.assertIn(
                    call[call.index("--project") + 1], ("acme-1", "beta-1")
                )

        # The daemon's work moves while the owner sends nothing: the work area
        # follows it, unfiltered and attributed to no project.
        self.set_state(
            state(
                [],
                projects=projects,
                projects_text="",
                work={
                    "acme-1": [
                        {"id": "a-1", "state": "done", "title": "acme's work"},
                        {"id": "a-2", "state": "running", "title": "acme's next"},
                    ],
                    "beta-1": [
                        {"id": "b-1", "state": "done", "title": "beta's finished"},
                        {"id": "b-2", "state": "ready", "title": "beta's next"},
                    ],
                },
            )
        )
        self.wait()
        _journal, section, _input = self.layout()
        # Only the moved project's block changes; the other project's block
        # keeps its own work under its own name.
        self.assertEqual(
            section,
            [
                "acme (acme-1)",
                "  in progress: a-2 acme's next",
                "  completed 1, last: a-1 acme's work",
                "beta (beta-1)",
                "  completed 1, last: b-1 beta's finished"
                " \u00b7 queued 1, next: b-2 beta's next",
            ],
        )

        # The daemon's work empties: each project states that no work is in
        # progress under its own name instead of keeping the last task
        # presented as running or showing another project's work.
        self.set_state(state([], projects=projects, projects_text="", work={}))
        self.wait()
        _journal, section, _input = self.layout()
        self.assertEqual(
            section,
            [
                "acme (acme-1)",
                "  no task in progress, nothing completed and nothing queued",
                "beta (beta-1)",
                "  no task in progress, nothing completed and nothing queued",
            ],
        )

    def test_another_projects_movement_leaves_the_work_area_unchanged(self) -> None:
        projects = [
            {"id": "acme-1", "name": "acme"},
            {"id": "beta-1", "name": "beta"},
        ]
        self.open()
        self.assertEqual(self.session.project, "acme")
        self.set_state(
            state(
                [],
                projects=projects,
                projects_text="",
                work={
                    "acme": [
                        {"id": "t-1", "state": "running", "title": "acme's work"},
                        {"id": "t-2", "state": "ready", "title": "acme's next"},
                    ],
                    "beta-1": [
                        {"id": "b-1", "state": "running", "title": "beta's work"},
                    ],
                },
            )
        )
        self.wait()
        _journal, section, _input = self.layout()
        self.assertEqual(section[0], "in progress: t-1 acme's work")
        self.assertIn("queued 1, next: t-2 acme's next", section[1])
        before = list(section)

        # Another project's work moves while this session is on its own
        # project: the work area keeps the set project's entries unchanged.
        self.set_state(
            state(
                [],
                projects=projects,
                projects_text="",
                work={
                    "acme": [
                        {"id": "t-1", "state": "running", "title": "acme's work"},
                        {"id": "t-2", "state": "ready", "title": "acme's next"},
                    ],
                    "beta-1": [
                        {"id": "b-1", "state": "done", "title": "beta's work"},
                        {"id": "b-2", "state": "running", "title": "beta's next"},
                    ],
                },
            )
        )
        self.wait()
        _journal, section, _input = self.layout()
        self.assertEqual(section, before)
        self.assertNotIn("beta's work", "\n".join(section))
        self.assertNotIn("beta's next", "\n".join(section))

    def test_switching_from_no_project_drops_the_daemons_work_area(self) -> None:
        projects = [
            {"id": "acme-1", "name": "acme"},
            {"id": "beta-1", "name": "beta"},
        ]
        self.open(project=None)
        self.set_state(
            state(
                [],
                projects=projects,
                projects_text="",
                work={
                    "acme-1": [
                        {"id": "a-1", "state": "running", "title": "acme's work"}
                    ],
                    "beta-1": [
                        {"id": "b-1", "state": "running", "title": "beta's work"}
                    ],
                },
            )
        )
        self.wait()
        self.assertIn("beta's work", self.screen.text())

        self.set_state(
            state(
                [{"id": "t-1", "state": "running", "title": "acme's task"}]
            )
        )
        self.session.switch_project("acme")
        # The work area of the previous mode is dropped at once instead of
        # showing another project's task while the selected project is read;
        # it keeps its two rows, empty until that project's work is read.
        self.assertEqual(self.session.section, ["", ""])
        self.wait()

        _journal, section, _input = self.layout()
        self.assertEqual(section[0], "in progress: t-1 acme's task")
        self.assertNotIn("beta's work", "\n".join(section))
        self.assertNotIn("acme's work", "\n".join(section))
        self.assertNotIn("beta (beta-1)", "\n".join(section))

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
    """The state of the work is written once for each state it states."""

    def test_the_state_is_not_written_again_beside_itself(self) -> None:
        comp = screen.Composition(dict(LABELS), markup.RAW)
        comp.set_work(["state: ready for the next message"], ["project: one"])
        display = Watched(50, 20)
        painter = screen.ScreenPainter(display.write, 50)
        painter.paint(comp, 50, 20, "", PROMPT, 0)

        comp.set_work(["state: the agent is working"], ["project: one"])
        painter.paint(comp, 50, 20, "", PROMPT, 0)
        # A state the screen already states is not written a second time, so
        # each state stands once in the journal and the area keeps one title.
        painter.paint(comp, 50, 20, "", PROMPT, 0)

        shown = display.text()
        self.assertEqual(shown.count("── state"), 1, shown)
        self.assertEqual(shown.count("state: ready for the next message"), 1, shown)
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

    def test_only_the_state_rows_that_changed_are_written(self) -> None:
        comp = screen.Composition(dict(LABELS), markup.RAW)
        comp.set_work(["state: ready for the next message"], ["project: one"])
        display = Watched(50, 20)
        painter = screen.ScreenPainter(display.write, 50)
        painter.paint(comp, 50, 20, "", PROMPT, 0)

        # The release becomes known while the session is still ready: the
        # project and the state that did not change are not written again.
        comp.set_work(
            ["release: 0.9.0", "state: ready for the next message"],
            ["project: one"],
        )
        painter.paint(comp, 50, 20, "", PROMPT, 0)
        # Then the work starts: only the new state row is written.
        comp.set_work(
            ["release: 0.9.0", "state: the agent is working"],
            ["project: one"],
        )
        painter.paint(comp, 50, 20, "", PROMPT, 0)

        shown = display.text()
        self.assertEqual(shown.count("project: one"), 1, shown)
        self.assertEqual(shown.count("release: 0.9.0"), 1, shown)
        self.assertEqual(shown.count("state: ready for the next message"), 1, shown)
        self.assertEqual(shown.count("state: the agent is working"), 1, shown)
        self.assertEqual(display.history, [], "the state scrolled the screen")

    def test_the_state_keeps_its_own_row_on_a_display_with_little_room(self) -> None:
        # The state is written into the journal above the work area, which takes
        # its two rows; the input window takes the rows its empty text needs.
        # The state keeps its own row, so a read that finds it does not leave it
        # written nowhere.
        comp = screen.Composition(dict(LABELS), markup.RAW)
        comp.set_work(["state: idle"], ["project: one"])
        display = Watched(50, 10)
        painter = screen.ScreenPainter(display.write, 50)

        painter.paint(comp, 50, 10, "", PROMPT, 0)

        shown = display.text()
        self.assertIn("project: one", shown)
        self.assertEqual(shown.count("state: idle"), 1, shown)
        self.assertIn(PROMPT, shown)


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


class RealTerminalCase(unittest.TestCase):
    """The client itself, on a real terminal, as the owner starts it.

    The client is started on a pseudo-terminal: it reads single keys in its own
    raw mode and draws its own screen, so what is exercised is its own terminal
    handling. The stand-in engine answers from a file the test changes while the
    session stays open, so the work a test states is the work the client reads.
    """

    size = (100, 30)
    # The project the folder the client starts in belongs to; ``None`` starts
    # the session where no project is set.
    project: str | None = "acme"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.engine_path = _write_engine(self.home / "bin")
        self.state_file = self.home / "state.json"
        self.log = self.home / "argv.log"
        self.set_state(state([]))
        saved = dict(os.environ)
        self.addCleanup(self.restore, saved)
        os.environ.clear()
        os.environ.update(
            {
                "PATH": saved.get("PATH", "/usr/bin:/bin"),
                "HOME": str(self.home),
                "NO_COLOR": "1",
                "TERM": "xterm-256color",
                "FORGEL_ENGINE": str(self.engine_path),
                "FORGEL_CODE_NO_DAEMON": "1",
                "FORGEL_CODE_HOME": str(self.home / "session"),
                "MOVING_STUB_STATE": str(self.state_file),
                "MOVING_STUB_LOG": str(self.log),
            }
        )
        if self.project:
            os.environ["MOVING_STUB_PROJECT"] = self.project
        rows, columns = self.size[1], self.size[0]
        self.master, self.slave = pty.openpty()
        fcntl.ioctl(
            self.slave,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", rows, columns, 0, 0),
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
        self.addCleanup(self.close)
        self.buffer = ""
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def restore(self, saved: dict) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def set_state(self, value) -> None:
        temporary = self.state_file.with_name("state.json.tmp")
        temporary.write_text(json.dumps(value), encoding="utf-8")
        os.replace(temporary, self.state_file)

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

    def send(self, text: str) -> None:
        os.write(self.master, text.encode("utf-8"))

    def read_for(self, seconds: float) -> str:
        """Take what the client writes for ``seconds``, without waiting for more."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            ready, _writable, _failed = select.select([self.master], [], [], 0.05)
            if not ready:
                continue
            try:
                data = os.read(self.master, 65536)
            except OSError:  # pragma: no cover - the client went away
                break
            if not data:  # pragma: no cover - the client went away
                break
            self.buffer += self.decoder.decode(data)
        return self.buffer

    def read_until(self, predicate, description: str, timeout: float = 30.0) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.read_for(0.1)
            if predicate(self.buffer):
                return self.buffer
            if self.process.poll() is not None:  # pragma: no cover - client died
                break
        raise AssertionError(
            "%s\nThe terminal showed:\n%s" % (description, self.buffer[-2000:])
        )

    def calls(self):
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def last_input_row(self) -> str:
        """The input window's row as the client last wrote it.

        The escapes move the cursor and set the styling; they write no text of
        their own, so what the row says reads as the owner sees it once they are
        taken out.
        """
        plain = re.sub(r"\x1b\[[0-9;?$]*[A-Za-z]", "", self.buffer)
        plain = plain.replace("\r", "\n")
        rows = [row for row in plain.split("\n") if PROMPT in row]
        return rows[-1] if rows else ""


class RealTerminalWorkTest(RealTerminalCase):
    """Ordinary input, an unchanged state and work that moves, on a real terminal.

    Ordinary typed text reaches the engine exactly as typed and leaves the input
    window empty, a state that did not change writes nothing at all, work that
    moves is drawn in the work area's own rows with nothing outside it written,
    and the session ends as a normal completion.
    """

    def test_ordinary_input_unchanged_state_and_moving_work_on_a_real_terminal(
        self,
    ) -> None:
        self.read_until(
            lambda shown: PROMPT in shown
            and "state: ready for the next message" in shown
            and "release: 0.9.0 running" in shown,
            "the session never showed its input line and state",
        )
        # The state is stated once at rest: the project, the release and the
        # session's own state are not repeated while nothing changes.
        self.assertEqual(
            self.buffer.count("state: ready for the next message"), 1, self.buffer
        )
        self.assertEqual(self.buffer.count("project: acme"), 1, self.buffer)

        # Ordinary input with no list open: Enter sends exactly what was typed.
        for character in "a plain message":
            self.send(character)
        self.send("\r")
        self.read_until(
            lambda _shown: any(call[:1] == ["say"] for call in self.calls()),
            "the typed text never reached the engine",
        )
        self.assertEqual(
            [call for call in self.calls() if call[:1] == ["say"]],
            [
                [
                    "say",
                    "--text",
                    "a plain message",
                    "--project",
                    "acme",
                    "--json",
                ]
            ],
        )
        # The input window the message was typed in stands empty again, so the
        # next message is written into a window holding nothing of the last one.
        self.read_for(0.5)
        self.assertNotIn(
            "a plain message",
            self.last_input_row(),
            "the input window kept the sent message",
        )

        # A state that did not change is not written again.
        self.read_for(2.0)
        mark = len(self.buffer)
        self.read_for(3.0)
        self.assertEqual(
            self.buffer[mark:], "", "an unchanged state was printed again"
        )

        # The work moves while the owner sends nothing: both parts take their
        # place in the work area's own rows.
        self.set_state(
            state(
                [
                    {"id": "t-1", "state": "running", "title": "first"},
                    {"id": "t-2", "state": "ready", "title": "second"},
                ]
            )
        )
        self.read_until(
            lambda shown: "in progress: t-1 first" in shown
            and "queued 1, next: t-2 second" in shown,
            "the running work never reached the work area",
        )
        self.read_for(1.5)
        mark = len(self.buffer)
        self.set_state(
            state(
                [
                    {"id": "t-1", "state": "done", "title": "first"},
                    {"id": "t-2", "state": "running", "title": "second"},
                    {"id": "t-3", "state": "ready", "title": "third"},
                ]
            )
        )
        self.read_until(
            lambda shown: shown.rfind("in progress: t-2 second")
            > shown.rfind("in progress: t-1 first"),
            "the work area never followed the work to the next task",
        )
        self.read_for(1.0)
        movement = self.buffer[mark:]
        # The reported status changes appear as activity entries in the dialog
        # in the order they were reported, and the work area follows them.
        for entry in (
            "▸ task t-1 first: running → done",
            "▸ task t-2 second: ready → running",
        ):
            self.assertIn(entry, movement)
        self.assertIn("in progress: t-2 second", movement)
        self.assertIn("completed 1, last: t-1 first", movement)
        self.assertIn("queued 1, next: t-3 third", movement)
        # The state of the work already says what it says: the movement writes
        # neither it nor the project it names again.
        self.assertIn("state: ready for the next message", self.buffer[:mark])
        self.assertNotIn("state: ready for the next message", movement, movement)
        self.assertNotIn("state: the agent is working", movement, movement)
        self.assertNotIn("project: acme", movement, movement)
        # The input window stands whole and empty under the reported activity.
        self.assertIn(PROMPT, self.last_input_row())
        self.assertNotIn("a plain message", self.last_input_row())

        # The session ends as a normal completion, not a terminal failure.
        self.send("\x04")
        self.read_until(
            lambda _shown: self.process.poll() is not None,
            "the session never ended",
        )
        self.assertEqual(self.process.wait(timeout=10), 0)


class RealTerminalInterruptTest(RealTerminalCase):
    """An answer interrupted on the real terminal, and the session after it."""

    def test_an_interrupted_answer_is_reported_and_the_session_stays_open(
        self,
    ) -> None:
        self.read_until(
            lambda shown: PROMPT in shown
            and "state: ready for the next message" in shown,
            "the session never showed its input line",
        )
        self.set_state(
            state(
                [],
                say=[{"text": "the shown part "}, {"sleep": 10.0}],
            )
        )
        self.send("write an answer\r")
        self.read_until(
            lambda shown: "the shown part" in shown
            and "state: the agent is working" in shown,
            "the answer never started streaming",
        )

        self.send("\x03")
        interrupted = self.read_until(
            lambda shown: "(interrupted, the shown part stays)" in shown,
            "the interrupted answer was not reported",
        )
        self.assertIn("the shown part", interrupted)
        # The prompt still takes the next message after the interruption.
        self.set_state(
            state([], say=[{"text": "the next answer"}, {"final": {"ok": True}}])
        )
        self.send("next message\r")
        self.read_until(
            lambda shown: "the next answer" in shown,
            "the session stopped accepting messages after the interrupt",
        )
        self.send("\x04")
        self.read_until(
            lambda _shown: self.process.poll() is not None,
            "the session never ended",
        )
        self.assertEqual(self.process.wait(timeout=10), 0)


class RealTerminalNoProjectTest(RealTerminalCase):
    """A session started where no project is set, on a real terminal.

    Everything the daemon reports is shown, whatever project its work belongs
    to, and no project of the session's own is named or taken from the engine.
    """

    project = None

    def work(self, first, second):
        """The state file: two projects the daemon holds, each with its work."""
        return state(
            [],
            projects=[
                {"id": "acme-1", "name": "acme"},
                {"id": "beta-1", "name": "beta"},
            ],
            projects_text="",
            work={"acme-1": [first], "beta-1": [second]},
        )

    def test_no_project_shows_every_projects_work_unfiltered(self) -> None:
        self.set_state(
            self.work(
                {"id": "a-1", "state": "ready", "title": "acme entry point"},
                {"id": "b-1", "state": "ready", "title": "beta entry point"},
            )
        )
        shown = self.read_until(
            lambda text: "acme (acme-1): queued 1, next: a-1 acme entry point" in text
            and "beta (beta-1): queued 1, next: b-1 beta entry point" in text,
            "the work of the projects the daemon holds was not shown",
        )
        # Both projects' own work is shown, and the session names no project of
        # its own: the engine's current project is neither named nor taken.
        self.assertIn("project: none (no project is set)", shown)
        self.assertIn("queued 1, next: a-1 acme entry point", shown)
        self.assertIn("queued 1, next: b-1 beta entry point", shown)
        self.assertNotIn("queued 2", shown)
        self.assertNotIn("project: acme", shown)
        self.assertNotIn("project: beta", shown)
        # Each project's work is read on that project's own key, never from the
        # engine's current project.
        self.assertIn(["tasks", "--project", "acme-1", "--json"], self.calls())
        self.assertIn(["tasks", "--project", "beta-1", "--json"], self.calls())

        # One project's work moves on while the owner sends nothing: its own
        # message changes and the other project's message stays as it was.
        mark = len(self.buffer)
        self.set_state(
            self.work(
                {"id": "a-2", "state": "running", "title": "acme settings"},
                {"id": "b-1", "state": "ready", "title": "beta entry point"},
            )
        )
        moved = self.read_until(
            lambda text: "acme (acme-1): in progress: a-2 acme settings" in text,
            "the moved work of one project never appeared",
        )
        self.assertIn(
            "beta (beta-1): queued 1, next: b-1 beta entry point", moved
        )
        # The work area shows the moved work under its own project and keeps
        # the other project's own work under its own name.
        self.assertIn("in progress: a-2 acme settings", moved)
        self.assertIn("queued 1, next: b-1 beta entry point", moved)
        self.assertIn("  in progress: a-2 acme settings", moved)
        self.assertNotIn("project: acme", moved)
        self.assertNotIn("project: beta", moved)
        # The moved project's own message is written, and the other project's
        # state is left where it stands instead of being written again.
        movement = self.buffer[mark:]
        self.assertIn("acme (acme-1): in progress: a-2 acme settings", movement)
        self.assertNotIn("beta (beta-1):", movement)

        self.send("\x04")
        self.read_until(
            lambda _shown: self.process.poll() is not None,
            "the session never ended",
        )
        self.assertEqual(self.process.wait(timeout=10), 0)

    def test_a_listing_summary_keeps_both_projects_own_state_current(self) -> None:
        """Each project's own work appears and follows its own changes."""

        listing = (
            "Projects: 2\n"
            "* acme-1  acme\n"
            "    gen 1  task paused\n"
            "  beta-1  beta\n"
            "    gen 1  task paused"
        )
        initial = state(
            [],
            projects=[
                {
                    "id": "acme-1",
                    "name": "acme",
                    "generation": 1,
                    "state": "task paused",
                },
                {
                    "id": "beta-1",
                    "name": "beta",
                    "generation": 1,
                    "state": "task paused",
                },
            ],
            projects_text=listing,
            work={
                "acme-1": [
                    {"id": "a-1", "state": "pending", "title": "acme entry point"}
                ],
                "beta-1": [
                    {"id": "b-1", "state": "pending", "title": "beta entry point"}
                ],
            },
        )
        self.set_state(initial)
        shown = self.read_until(
            lambda text: "acme (acme-1): queued 1, next: a-1 acme entry point" in text
            and "beta (beta-1): queued 1, next: b-1 beta entry point" in text,
            "each project's own work never appeared",
        )
        rows = shown.replace("\r\n", "\n")
        self.assertIn("acme-1  acme\n    gen 1  task paused", rows)
        self.assertIn("beta-1  beta\n    gen 1  task paused", rows)
        self.assertIn("project: none (no project is set)", shown)
        self.assertNotIn("project: acme", shown)
        self.assertNotIn("project: beta", shown)

        # One project's work moves: its own message changes and the other
        # project's message is left where it was.
        mark = len(self.buffer)
        moved = json.loads(json.dumps(initial))
        moved["work"]["acme-1"][0]["state"] = "running"
        self.set_state(moved)
        shown = self.read_until(
            lambda text: "acme (acme-1): in progress: a-1 acme entry point" in text,
            "the moved work of one project never appeared",
        )
        movement = self.buffer[mark:]
        self.assertIn(
            "acme (acme-1): in progress: a-1 acme entry point", movement
        )
        self.assertNotIn("beta (beta-1):", movement)
        self.assertIn(
            "beta (beta-1): queued 1, next: b-1 beta entry point", shown
        )
        self.assertIn("  in progress: a-1 acme entry point", movement)
        self.assertIn(
            "acme (acme-1)\r\n  queued 1, next: a-1 acme entry point",
            self.buffer,
        )
        self.assertIn(
            "beta (beta-1)\r\n  queued 1, next: b-1 beta entry point",
            self.buffer,
        )

        # The other project's work moves as well: its own change appears and
        # neither project's earlier state is dropped.
        mark = len(self.buffer)
        both = json.loads(json.dumps(moved))
        both["work"]["beta-1"][0]["state"] = "running"
        self.set_state(both)
        shown = self.read_until(
            lambda text: "beta (beta-1): in progress: b-1 beta entry point" in text,
            "the other project's moved work never appeared",
        )
        other = self.buffer[mark:]
        self.assertIn(
            "beta (beta-1): in progress: b-1 beta entry point", other
        )
        self.assertNotIn("acme (acme-1):", other)
        self.assertIn(
            "acme (acme-1): in progress: a-1 acme entry point", shown
        )
        self.assertIn("  in progress: b-1 beta entry point", other)
        self.assertIn(
            "acme (acme-1)\r\n  in progress: a-1 acme entry point",
            self.buffer,
        )
        self.assertIn(
            "beta (beta-1)\r\n  in progress: b-1 beta entry point",
            self.buffer,
        )
        self.assertIn("project: none (no project is set)", shown)
        self.assertNotIn("project: acme", shown)

        self.send("\x04")
        self.read_until(
            lambda _shown: self.process.poll() is not None,
            "the session never ended",
        )
        self.assertEqual(self.process.wait(timeout=10), 0)


class RealTerminalNarrowScreenNoProjectTest(RealTerminalCase):
    """No project on an 80-column real terminal, read as the screen the owner sees.

    The unfiltered list of every project and each project's own block must stay
    on the rendered screen at once — on the first screen, after the journal
    grows and after either project's work moves — with each project's own
    state current in the list as the engine words it.
    """

    size = (80, 24)
    project = None

    FIRST = "terminal e2e (terminal-e2e-2d6d2b3d)"
    SECOND = "terminal e2e second (terminal-e2e-second-1)"

    def setUp(self) -> None:
        super().setUp()
        self.display = Display(*self.size)

    def read_for(self, seconds: float) -> str:
        before = len(self.buffer)
        text = super().read_for(seconds)
        fresh = self.buffer[before:]
        if fresh:
            self.display.write(fresh)
        return text

    def visible_rows(self):
        return ["".join(row).rstrip() for row in self.display.rows]

    def blocks(self):
        rows = self.visible_rows()
        found = []
        for label in (self.FIRST, self.SECOND):
            places = [index for index, row in enumerate(rows) if row == label]
            self.assertTrue(
                places,
                "the screen does not name %r:\n%s" % (label, "\n".join(rows)),
            )
            found.append((label, places[-1]))
        found.sort(key=lambda item: item[1])
        blocks = {}
        for position, (label, start) in enumerate(found):
            end = found[position + 1][1] if position + 1 < len(found) else len(rows)
            block = rows[start + 1:end]
            while block and not block[-1].strip():
                block.pop()
            blocks[label] = "".join(block)
        return blocks

    def listing_block(self):
        rows = self.visible_rows()
        self.assertIn(
            "Projects: 2",
            rows,
            "the daemon's unfiltered listing is not on the screen:\n%s"
            % "\n".join(rows),
        )
        start = rows.index("Projects: 2")
        block = []
        for row in rows[start:]:
            if not row.strip() or row.startswith(
                (interactive.LISTING_RULE[0], "┌", "└", "│")
            ):
                break
            block.append(row)
        following = rows[start + len(block)]
        self.assertTrue(
            following.startswith(interactive.LISTING_RULE[0]),
            "the listing is not closed by its rule:\n%s" % "\n".join(rows),
        )
        return block

    def hold_with_listing(self, first_state, second_state, first, second, text=None):
        return state(
            [],
            projects=[
                {
                    "id": "terminal-e2e-2d6d2b3d",
                    "name": "terminal e2e",
                    "state": first_state,
                },
                {
                    "id": "terminal-e2e-second-1",
                    "name": "terminal e2e second",
                    "state": second_state,
                },
            ],
            projects_text=(
                "Projects: 2\n"
                "* terminal-e2e-2d6d2b3d  terminal e2e\n"
                "    gen 1  %s\n"
                "  terminal-e2e-second-1  terminal e2e second\n"
                "    gen 1  %s" % (first_state, second_state)
                if text is None
                else text
            ),
            work={
                "terminal-e2e-2d6d2b3d": first,
                "terminal-e2e-second-1": second,
            },
            say=[{"text": "the journal grew"}, {"final": {"ok": True}}],
        )

    def assert_both_presentations(self, first_state, second_state, first_row, second_row):
        self.assertEqual(
            self.listing_block(),
            [
                "Projects: 2",
                "* terminal-e2e-2d6d2b3d  terminal e2e",
                "    gen 1  %s" % first_state,
                "  terminal-e2e-second-1  terminal e2e second",
                "    gen 1  %s" % second_state,
            ],
        )
        blocks = self.blocks()
        self.assertIn(first_row, blocks[self.FIRST])
        self.assertIn(second_row, blocks[self.SECOND])
        self.assertNotIn(second_row.split(": ")[-1], blocks[self.FIRST])
        self.assertNotIn(first_row.split(": ")[-1], blocks[self.SECOND])

    def test_the_listing_and_both_blocks_stay_readable_at_eighty_columns(self) -> None:
        kite = {"id": "20260101000105_kite-task", "state": "done", "title": "kite"}
        first = [
            {"id": "20260101000101_one-task", "state": "done", "title": "one"},
            kite,
        ]
        plover = {
            "id": "20260101000201_plover-task",
            "state": "running",
            "title": "plover",
        }
        finch = {"id": "20260101000200_finch-task", "state": "done", "title": "finch"}
        second = [plover, finch]
        self.set_state(
            self.hold_with_listing("task paused", "running the audit", first, second)
        )
        self.read_until(
            lambda shown: "task paused" in shown
            and "running the audit" in shown
            and "kite" in shown
            and "plover" in shown,
            "the listing and the work of both projects never reached the screen",
        )
        self.read_for(0.4)
        self.assert_both_presentations(
            "task paused",
            "running the audit",
            "completed 2, last: 20260101000105_kite-task kite",
            "in progress: 20260101000201_plover-task plover",
        )

        # A request grows the journal above the live area: both presentations
        # stay readable on the rendered screen.
        self.send("write it down\r")
        self.read_until(
            lambda shown: "the journal grew" in shown,
            "the journal never grew",
        )
        self.read_for(0.4)
        self.assert_both_presentations(
            "task paused",
            "running the audit",
            "completed 2, last: 20260101000105_kite-task kite",
            "in progress: 20260101000201_plover-task plover",
        )

        # The first project's work moves: its own entry in the list and its own
        # block change while the other project's state and block stay put.
        moved_first = first + [
            {"id": "20260101000106_new-task", "state": "done", "title": "new"}
        ]
        self.set_state(
            self.hold_with_listing(
                "waiting for the review", "running the audit", moved_first, second
            )
        )
        self.read_until(
            lambda shown: "waiting for the review" in shown and "new" in shown,
            "the first project's moved state never appeared",
        )
        self.read_for(0.4)
        self.assert_both_presentations(
            "waiting for the review",
            "running the audit",
            "completed 3, last: 20260101000106_new-task new",
            "in progress: 20260101000201_plover-task plover",
        )

        # The other project's work moves as well: its own entry and block change
        # while the first project's stay where they are.
        heron = {
            "id": "20260101000202_heron-task",
            "state": "running",
            "title": "heron",
        }
        self.set_state(
            self.hold_with_listing(
                "waiting for the review",
                "task paused",
                moved_first,
                [finch, dict(plover, state="done"), heron],
            )
        )
        self.read_until(
            lambda shown: "in progress: 20260101000202_heron-task heron" in shown,
            "the second project's moved work never appeared",
        )
        self.read_for(0.4)
        self.assert_both_presentations(
            "waiting for the review",
            "task paused",
            "completed 3, last: 20260101000106_new-task new",
            "in progress: 20260101000202_heron-task heron",
        )

        # One project's state moves past the listing's text: the list on the
        # rendered screen carries its newest state while the other project's
        # entry stays unchanged, and both project blocks stay readable.
        late = self.hold_with_listing(
            "checking the release",
            "task paused",
            moved_first,
            [finch, dict(plover, state="done"), heron],
            text=(
                "Projects: 2\n"
                "* terminal-e2e-2d6d2b3d  terminal e2e\n"
                "    gen 1  waiting for the review\n"
                "  terminal-e2e-second-1  terminal e2e second\n"
                "    gen 1  task paused"
            ),
        )
        self.set_state(late)
        self.read_until(
            lambda shown: "checking the release" in shown,
            "the newest state of one project never appeared in the list",
        )
        self.read_for(0.4)
        self.assert_both_presentations(
            "checking the release",
            "task paused",
            "completed 3, last: 20260101000106_new-task new",
            "in progress: 20260101000202_heron-task heron",
        )

        self.send("\x04")
        self.read_until(
            lambda _shown: self.process.poll() is not None,
            "the session never ended",
        )
        self.assertEqual(self.process.wait(timeout=10), 0)


class RealTerminalScreenNoProjectTest(RealTerminalCase):
    """No project on a real terminal, read as the screen the owner sees.

    The terminal output is applied to a display of the terminal's own size, so
    the rows checked are the rows the owner sees rather than the stream the
    client wrote. Two projects with long names hold their own work, and the
    visible screen must name both and keep every task line under its own
    project's name as either project's work moves.
    """

    size = (100, 30)
    project = None

    FIRST = "terminal e2e (terminal-e2e-2d6d2b3d)"
    SECOND = "terminal e2e second (terminal-e2e-second-1)"

    def setUp(self) -> None:
        super().setUp()
        self.display = Display(*self.size)

    def read_for(self, seconds: float) -> str:
        before = len(self.buffer)
        text = super().read_for(seconds)
        fresh = self.buffer[before:]
        if fresh:
            self.display.write(fresh)
        return text

    def visible_rows(self):
        return ["".join(row).rstrip() for row in self.display.rows]

    def visible_until(self, predicate, description: str, timeout: float = 30.0):
        """The visible rows once ``predicate`` holds on the rendered screen."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.read_for(0.1)
            rows = self.visible_rows()
            if predicate(rows):
                return rows
        raise AssertionError(
            "%s\nThe screen shows:\n%s"
            % (description, "\n".join(self.visible_rows()))
        )

    def blocks(self):
        """The visible rows of each project's own block in the work area."""
        rows = self.visible_rows()
        labels = (self.FIRST, self.SECOND)
        found = []
        for label in labels:
            places = [index for index, row in enumerate(rows) if row == label]
            self.assertTrue(
                places,
                "the screen does not name %r:\n%s" % (label, "\n".join(rows)),
            )
            found.append((label, places[-1]))
        found.sort(key=lambda item: item[1])
        blocks = {}
        for position, (label, start) in enumerate(found):
            end = found[position + 1][1] if position + 1 < len(found) else len(rows)
            block = rows[start + 1:end]
            while block and not block[-1].strip():
                block.pop()
            blocks[label] = "".join(block)
        return blocks

    def hold(self, first, second):
        return state(
            [],
            projects=[
                {"id": "terminal-e2e-2d6d2b3d", "name": "terminal e2e"},
                {
                    "id": "terminal-e2e-second-1",
                    "name": "terminal e2e second",
                },
            ],
            projects_text="",
            work={
                "terminal-e2e-2d6d2b3d": first,
                "terminal-e2e-second-1": second,
            },
        )

    def test_every_task_line_sits_under_its_own_project_on_the_rendered_screen(
        self,
    ) -> None:
        kite = {"id": "20260101000105_kite-task", "state": "done", "title": "kite"}
        owl = {"id": "20260101000106_owl-task", "state": "ready", "title": "owl"}
        first = [
            {"id": "20260101000101_one-task", "state": "done", "title": "one"},
            {"id": "20260101000102_two-task", "state": "done", "title": "two"},
            {"id": "20260101000103_three-task", "state": "done", "title": "three"},
            kite,
            owl,
        ]
        plover = {
            "id": "20260101000201_plover-task",
            "state": "running",
            "title": "plover",
        }
        finch = {"id": "20260101000200_finch-task", "state": "done", "title": "finch"}
        heron = {"id": "20260101000202_heron-task", "state": "ready", "title": "heron"}
        second = [plover, finch, heron]
        self.set_state(self.hold(first, second))
        self.read_until(
            lambda shown: "kite" in shown
            and "plover" in shown
            and "owl" in shown
            and "heron" in shown,
            "the work of both projects never reached the screen",
        )
        blocks = self.blocks()
        self.assertIn("completed 4, last: 20260101000105_kite-task kite", blocks[self.FIRST])
        self.assertIn("queued 1, next: 20260101000106_owl-task owl", blocks[self.FIRST])
        for name in ("plover", "finch", "heron", "completed 1"):
            self.assertNotIn(name, blocks[self.FIRST])
        self.assertIn("in progress: 20260101000201_plover-task plover", blocks[self.SECOND])
        self.assertIn("completed 1, last: 20260101000200_finch-task finch", blocks[self.SECOND])
        self.assertIn("queued 1, next: 20260101000202_heron-task heron", blocks[self.SECOND])
        for name in ("kite", "owl", "completed 4"):
            self.assertNotIn(name, blocks[self.SECOND])

        # The first project's work moves: its own block changes while the other
        # project's block keeps the work it showed.
        raven = {"id": "20260101000107_raven-task", "state": "ready", "title": "raven"}
        self.set_state(self.hold(first[:-1] + [raven], second))
        self.read_until(
            lambda shown: "raven" in shown,
            "the moved work of the first project never appeared",
        )
        blocks = self.blocks()
        self.assertIn("queued 1, next: 20260101000107_raven-task raven", blocks[self.FIRST])
        self.assertNotIn("plover", blocks[self.FIRST])
        self.assertIn("in progress: 20260101000201_plover-task plover", blocks[self.SECOND])
        self.assertIn("completed 1, last: 20260101000200_finch-task finch", blocks[self.SECOND])
        self.assertIn("queued 1, next: 20260101000202_heron-task heron", blocks[self.SECOND])
        self.assertNotIn("raven", blocks[self.SECOND])

        # The other project's work moves as well: its own block changes while
        # the first project's block stays where it was.
        self.set_state(
            self.hold(
                first[:-1] + [raven],
                [
                    finch,
                    dict(plover, state="done"),
                    dict(heron, state="running"),
                ],
            )
        )
        self.read_until(
            lambda shown: "in progress: 20260101000202_heron-task heron"
            in shown,
            "the moved work of the second project never appeared",
        )
        blocks = self.blocks()
        self.assertIn("queued 1, next: 20260101000107_raven-task raven", blocks[self.FIRST])
        self.assertNotIn("plover", blocks[self.FIRST])
        self.assertNotIn("heron", blocks[self.FIRST])
        self.assertIn("in progress: 20260101000202_heron-task heron", blocks[self.SECOND])
        self.assertIn("completed 2, last: 20260101000201_plover-task plover", blocks[self.SECOND])
        self.assertNotIn("raven", blocks[self.SECOND])

        self.send("\x04")
        self.read_until(
            lambda _shown: self.process.poll() is not None,
            "the session never ended",
        )
        self.assertEqual(self.process.wait(timeout=10), 0)

    def hold_with_listing(self, first_state, second_state, first, second):
        return state(
            [],
            projects=[
                {
                    "id": "terminal-e2e-2d6d2b3d",
                    "name": "terminal e2e",
                    "state": first_state,
                },
                {
                    "id": "terminal-e2e-second-1",
                    "name": "terminal e2e second",
                    "state": second_state,
                },
            ],
            projects_text=(
                "Projects: 2\n"
                "* terminal-e2e-2d6d2b3d  terminal e2e\n"
                "    gen 1  %s\n"
                "  terminal-e2e-second-1  terminal e2e second\n"
                "    gen 1  %s" % (first_state, second_state)
            ),
            work={
                "terminal-e2e-2d6d2b3d": first,
                "terminal-e2e-second-1": second,
            },
            say=[{"text": "the journal grew"}, {"final": {"ok": True}}],
        )

    def listing_rows(self):
        """The rows of the listing block on the screen, or none when absent."""
        rows = self.visible_rows()
        if "Projects: 2" not in rows:
            return []
        start = rows.index("Projects: 2")
        block = []
        for row in rows[start:]:
            if not row.strip() or row.startswith(
                (interactive.LISTING_RULE[0], "┌", "└", "│")
            ):
                break
            block.append(row)
        return block

    def listing_block(self):
        rows = self.visible_rows()
        self.assertIn(
            "Projects: 2",
            rows,
            "the daemon's unfiltered listing is not on the screen:\n%s"
            % "\n".join(rows),
        )
        block = self.listing_rows()
        following = rows[rows.index("Projects: 2") + len(block)]
        self.assertTrue(
            following.startswith(interactive.LISTING_RULE[0]),
            "the listing is not closed by its rule:\n%s" % "\n".join(rows),
        )
        return block

    def test_the_unfiltered_listing_and_both_projects_work_stay_on_screen(
        self,
    ) -> None:
        kite = {"id": "20260101000105_kite-task", "state": "done", "title": "kite"}
        first = [
            {"id": "20260101000101_one-task", "state": "done", "title": "one"},
            kite,
        ]
        plover = {
            "id": "20260101000201_plover-task",
            "state": "running",
            "title": "plover",
        }
        finch = {"id": "20260101000200_finch-task", "state": "done", "title": "finch"}
        second = [plover, finch]
        self.set_state(
            self.hold_with_listing("task paused", "running the audit", first, second)
        )
        self.read_until(
            lambda shown: "task paused" in shown
            and "running the audit" in shown
            and "kite" in shown
            and "plover" in shown,
            "the listing and the work of both projects never reached the screen",
        )
        self.read_for(0.3)
        self.assertEqual(
            self.listing_block(),
            [
                "Projects: 2",
                "* terminal-e2e-2d6d2b3d  terminal e2e",
                "    gen 1  task paused",
                "  terminal-e2e-second-1  terminal e2e second",
                "    gen 1  running the audit",
            ],
        )
        blocks = self.blocks()
        self.assertIn(
            "completed 2, last: 20260101000105_kite-task kite", blocks[self.FIRST]
        )
        self.assertIn(
            "in progress: 20260101000201_plover-task plover", blocks[self.SECOND]
        )

        # A request grows the journal above the work area; the listing and the
        # per-project rows stay readable on the rendered screen.
        self.send("write it down\r")
        self.read_until(
            lambda shown: "the journal grew" in shown,
            "the journal never grew",
        )
        self.read_for(0.4)
        self.assertEqual(
            self.listing_block(),
            [
                "Projects: 2",
                "* terminal-e2e-2d6d2b3d  terminal e2e",
                "    gen 1  task paused",
                "  terminal-e2e-second-1  terminal e2e second",
                "    gen 1  running the audit",
            ],
        )
        blocks = self.blocks()
        self.assertIn(
            "completed 2, last: 20260101000105_kite-task kite", blocks[self.FIRST]
        )
        self.assertIn(
            "in progress: 20260101000201_plover-task plover", blocks[self.SECOND]
        )

        # The first project's work moves: its own listing entry and its own
        # block change while the other project's state and rows stay in place.
        moved = [
            {"id": "20260101000101_one-task", "state": "done", "title": "one"},
            kite,
            {"id": "20260101000106_new-task", "state": "done", "title": "new"},
        ]
        self.set_state(
            self.hold_with_listing(
                "waiting for the review", "running the audit", moved, second
            )
        )
        self.read_until(
            lambda shown: "waiting for the review" in shown and "new" in shown,
            "the first project's moved state never appeared",
        )
        self.read_for(0.4)
        self.assertEqual(
            self.listing_block(),
            [
                "Projects: 2",
                "* terminal-e2e-2d6d2b3d  terminal e2e",
                "    gen 1  waiting for the review",
                "  terminal-e2e-second-1  terminal e2e second",
                "    gen 1  running the audit",
            ],
        )
        blocks = self.blocks()
        self.assertIn(
            "completed 3, last: 20260101000106_new-task new", blocks[self.FIRST]
        )
        self.assertNotIn("plover", blocks[self.FIRST])
        self.assertIn(
            "in progress: 20260101000201_plover-task plover", blocks[self.SECOND]
        )
        self.assertNotIn("new-task", blocks[self.SECOND])

        # The other project's work moves as well: its own listing entry and its
        # own block change while the first project's stay where they are.
        hers = {"id": "20260101000202_heron-task", "state": "running", "title": "heron"}
        self.set_state(
            self.hold_with_listing(
                "waiting for the review",
                "task paused",
                moved,
                [finch, dict(plover, state="done"), hers],
            )
        )
        self.read_until(
            lambda shown: "in progress: 20260101000202_heron-task heron" in shown,
            "the second project's moved work never appeared",
        )
        self.read_for(0.4)
        self.assertEqual(
            self.listing_block(),
            [
                "Projects: 2",
                "* terminal-e2e-2d6d2b3d  terminal e2e",
                "    gen 1  waiting for the review",
                "  terminal-e2e-second-1  terminal e2e second",
                "    gen 1  task paused",
            ],
        )
        blocks = self.blocks()
        self.assertIn(
            "completed 3, last: 20260101000106_new-task new", blocks[self.FIRST]
        )
        self.assertNotIn("heron", blocks[self.FIRST])
        self.assertIn(
            "in progress: 20260101000202_heron-task heron", blocks[self.SECOND]
        )
        self.assertIn(
            "completed 2, last: 20260101000201_plover-task plover",
            blocks[self.SECOND],
        )
        self.assertNotIn("new-task", blocks[self.SECOND])

        self.send("\x04")
        self.read_until(
            lambda _shown: self.process.poll() is not None,
            "the session never ended",
        )
        self.assertEqual(self.process.wait(timeout=10), 0)

    def test_the_listing_stays_visible_after_the_journal_exceeds_the_viewport(
        self,
    ) -> None:
        paused = {
            "id": "20260101000100_paused-task",
            "state": "paused",
            "title": "paused",
        }
        live = {
            "id": "20260101000201_live-task",
            "state": "running",
            "title": "live work",
        }
        finish = {
            "id": "20260101000200_finish-task",
            "state": "done",
            "title": "finish work",
        }
        first = [paused]
        second = [live, finish]

        def held(first_state, second_state, first_tasks, second_tasks, answer):
            value = self.hold_with_listing(
                first_state, second_state, first_tasks, second_tasks
            )
            value["say"] = [{"text": answer}, {"final": {"ok": True}}]
            return value

        self.set_state(
            held("task paused", "working on the release", first, second, "answer 0")
        )
        self.read_until(
            lambda shown: "task paused" in shown
            and "working on the release" in shown,
            "the listing never reached the screen",
        )
        # Accumulate enough journal lines above the work area that the journal
        # outgrows the 30-row viewport many times over.
        for index in range(1, 12):
            self.set_state(
                held(
                    "task paused",
                    "working on the release %d" % index,
                    first,
                    second,
                    "answer %d" % index,
                )
            )
            self.send("write it down %d\r" % index)
            self.read_until(
                lambda shown, text="answer %d" % index: text in shown,
                "the answer %d never reached the screen" % index,
            )
            self.read_for(0.2)
        self.visible_until(
            lambda rows: any("working on the release 11" in row for row in rows)
            and "Projects: 2" in rows,
            "the last state never reached the rendered screen",
        )
        self.assertGreater(
            len([row for row in self.display.history if row.strip()]),
            30,
            "the journal did not outgrow the viewport",
        )
        expected = [
            "Projects: 2",
            "* terminal-e2e-2d6d2b3d  terminal e2e",
            "    gen 1  task paused",
            "  terminal-e2e-second-1  terminal e2e second",
            "    gen 1  working on the release 11",
        ]
        # On the judged screen the listing block, both projects' own rows and
        # the input window all stand visible at the same moment.
        self.assertEqual(self.listing_block(), expected)
        rows = self.visible_rows()
        self.assertIn(self.FIRST, rows)
        self.assertIn(self.SECOND, rows)
        self.assertTrue(
            any(row.startswith("┌") for row in rows),
            "the input window is not on the judged screen:\n%s" % "\n".join(rows),
        )
        blocks = self.blocks()
        self.assertIn(
            "in progress: 20260101000201_live-task live work", blocks[self.SECOND]
        )

        # One project's state moves on from the wording the listing still
        # carries: the entry on the rendered screen states the state the engine
        # holds for it while the other project's entry stays as it was.
        stale = (
            "Projects: 2\n"
            "* terminal-e2e-2d6d2b3d  terminal e2e\n"
            "    gen 1  task paused\n"
            "  terminal-e2e-second-1  terminal e2e second\n"
            "    gen 1  working on the release 11"
        )
        moved = held(
            "waiting for the review",
            "working on the release 11",
            first,
            second,
            "answer 11",
        )
        moved["projects_text"] = stale
        self.set_state(moved)
        expected[2] = "    gen 1  waiting for the review"
        self.visible_until(
            lambda rows: self.listing_rows() == expected
            and self.FIRST in rows
            and self.SECOND in rows
            and any(row.startswith("┌") for row in rows),
            "the moved state never reached the listing on the rendered screen",
        )

        # The other project's work moves as well: its own state shows in the
        # listing and its own block, while the first project's stay in place.
        hers = {
            "id": "20260101000202_heron-task",
            "state": "running",
            "title": "heron",
        }
        both = held(
            "waiting for the review",
            "task paused",
            first,
            [finish, dict(live, state="done"), hers],
            "answer 12",
        )
        both["projects_text"] = (
            "Projects: 2\n"
            "* terminal-e2e-2d6d2b3d  terminal e2e\n"
            "    gen 1  waiting for the review\n"
            "  terminal-e2e-second-1  terminal e2e second\n"
            "    gen 1  working on the release 11"
        )
        self.set_state(both)
        expected[4] = "    gen 1  task paused"
        self.visible_until(
            lambda rows: self.listing_rows() == expected
            and self.FIRST in rows
            and self.SECOND in rows
            and any(row.startswith("┌") for row in rows),
            "the other project's moved work never reached the rendered screen",
        )
        blocks = self.blocks()
        self.assertIn(
            "in progress: 20260101000202_heron-task heron", blocks[self.SECOND]
        )

        self.send("\x04")
        self.read_until(
            lambda _shown: self.process.poll() is not None,
            "the session never ended",
        )
        self.assertEqual(self.process.wait(timeout=10), 0)

    def test_the_daemon_one_line_listing_stays_on_screen_after_a_long_journal(
        self,
    ) -> None:
        """The gate's own situation: a one-line listing, two projects, a long journal."""
        paused = {
            "id": "20260101000100_paused-task",
            "state": "paused",
            "title": "paused work",
        }
        kite = {"id": "20260101000105_kite-task", "state": "done", "title": "kite"}
        first = [paused, kite]
        live = {
            "id": "20260101000201_live-task",
            "state": "running",
            "title": "live work",
        }
        done = {"id": "20260101000200_done-task", "state": "done", "title": "done work"}
        second = [live, done]
        first_key = "terminal-e2e-2d6d2b3d"
        second_key = "terminal-e2e-second-1"

        def held(first_state, second_state, first_tasks, second_tasks, answer, text=None):
            value = state(
                [],
                stage="audit",
                projects=[
                    {
                        "id": first_key,
                        "name": "terminal e2e",
                        "state": first_state,
                    },
                    {
                        "id": second_key,
                        "name": "terminal e2e second",
                        "state": second_state,
                    },
                ],
                projects_text=(
                    "Projects: 2\n"
                    "* %s  terminal e2e  %s\n"
                    "* %s  terminal e2e second  %s"
                    % (first_key, first_state, second_key, second_state)
                    if text is None
                    else text
                ),
                work={first_key: first_tasks, second_key: second_tasks},
                say=[{"text": answer}, {"final": {"ok": True}}],
            )
            return value

        self.set_state(
            held(
                "task paused",
                "working on the release",
                first,
                second,
                "answer 0",
            )
        )
        self.read_until(
            lambda shown: "task paused" in shown
            and "working on the release" in shown,
            "the one-line listing never reached the screen",
        )
        # Accumulate enough journal lines to scroll far past the 30-row viewport.
        for index in range(1, 11):
            self.set_state(
                held(
                    "task paused",
                    "working on the release %d" % index,
                    first,
                    second,
                    "answer %d" % index,
                )
            )
            self.send("write it down %d\r" % index)
            self.read_until(
                lambda shown, text="answer %d" % index: text in shown,
                "the answer %d never reached the screen" % index,
            )
            self.read_for(0.2)
        self.visible_until(
            lambda rows: any("working on the release 10" in row for row in rows)
            and "Projects: 2" in rows,
            "the last state never reached the rendered screen",
        )
        self.assertGreater(
            len([row for row in self.display.history if row.strip()]),
            30,
            "the journal did not outgrow the viewport",
        )
        expected = [
            "Projects: 2",
            "* %s  terminal e2e  task paused" % first_key,
            "* %s  terminal e2e second  working on the release 10" % second_key,
        ]
        # On the judged screen the list block stands whole and contiguous from
        # its header to its closing rule, right above the per-project work
        # rows, with the input window visible at the same time.
        self.assertEqual(self.listing_block(), expected)
        rows = self.visible_rows()
        self.assertTrue(
            rows[rows.index("Projects: 2") + len(expected)].startswith(
                interactive.LISTING_RULE[0]
            ),
            "the listing is not closed by its rule:\n%s" % "\n".join(rows),
        )
        self.assertEqual(rows[rows.index("Projects: 2") + len(expected) + 1], self.FIRST)
        self.assertIn(self.SECOND, rows)
        blocks = self.blocks()
        self.assertIn("completed 1, last: 20260101000105_kite-task kite", blocks[self.FIRST])
        self.assertIn(
            "in progress: 20260101000201_live-task live work", blocks[self.SECOND]
        )
        self.assertIn("release stage: audit", blocks[self.SECOND])
        self.assertTrue(any(row.startswith("┌") for row in rows))
        self.assertTrue(any(row.startswith("└") for row in rows))
        self.assertTrue(any("forgel>" in row for row in rows))

        # The other project's state moves past the stale listing text: its own
        # entry is kept current in place while the first project's entry, the
        # closing rule, both work blocks and the input window stay on screen.
        moved = held(
            "task paused",
            "waiting for the review",
            first,
            second,
            "answer 11",
        )
        moved["projects_text"] = (
            "Projects: 2\n"
            "* %s  terminal e2e  task paused\n"
            "* %s  terminal e2e second  working on the release 10"
            % (first_key, second_key)
        )
        self.set_state(moved)
        expected[2] = "* %s  terminal e2e second  waiting for the review" % second_key
        self.visible_until(
            lambda rows: self.listing_rows() == expected
            and rows[rows.index("Projects: 2") + len(expected)].startswith(
                interactive.LISTING_RULE[0]
            )
            and self.FIRST in rows
            and self.SECOND in rows
            and any(row.startswith("┌") for row in rows),
            "the moved state never reached the persistent listing",
        )

        # The first project's work changes as well: its own entry and block
        # change while the other project's entry and block stay as they are.
        moved_first = first + [
            {"id": "20260101000106_new-task", "state": "done", "title": "new"}
        ]
        both = held(
            "running the audit",
            "waiting for the review",
            moved_first,
            second,
            "answer 12",
            text=(
                "Projects: 2\n"
                "* %s  terminal e2e  task paused\n"
                "* %s  terminal e2e second  waiting for the review"
                % (first_key, second_key)
            ),
        )
        self.set_state(both)
        expected[1] = "* %s  terminal e2e  running the audit" % first_key
        self.visible_until(
            lambda rows: self.listing_rows() == expected
            and rows[rows.index("Projects: 2") + len(expected)].startswith(
                interactive.LISTING_RULE[0]
            )
            and self.FIRST in rows
            and self.SECOND in rows
            and any(row.startswith("┌") for row in rows),
            "the first project's moved state never reached the persistent listing",
        )
        blocks = self.blocks()
        self.assertIn(
            "completed 2, last: 20260101000106_new-task new", blocks[self.FIRST]
        )
        self.assertIn(
            "in progress: 20260101000201_live-task live work", blocks[self.SECOND]
        )

        self.send("\x04")
        self.read_until(
            lambda _shown: self.process.poll() is not None,
            "the session never ended",
        )
        self.assertEqual(self.process.wait(timeout=10), 0)


if __name__ == "__main__":
    unittest.main()
