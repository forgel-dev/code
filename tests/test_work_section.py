"""The compact working-state section of the client's screen.

The first screen carries one section of at most two rows: the task in progress,
the last completed task with the number of completed tasks and the next queued
task with the number still queued, of the selected project only — or, with no
project selected, the work the daemon reports for every project it holds,
unfiltered and attributed to no project of the session's own. The whole
completed-task history is no longer printed, and work that moves changes the
section's own rows in place without adding a line or repeating a section that
says what it already says.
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
from tests.fake_daemon import close_session, start_daemon  # noqa: E402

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

CHANGE = "\n".join(
    [
        "diff --git a/src/app.py b/src/app.py",
        "--- a/src/app.py",
        "+++ b/src/app.py",
        "@@ -1,3 +1,3 @@",
        " import os",
        "-print('goodbye')",
        "+print('hello')",
    ]
)

# The stand-in engine reads the state of a project from a file the test changes
# while the session runs. The file maps a project key to the payload the engine
# answers for it; the key ``""`` is the answer when no project is named, and
# ``"*"`` is the answer for every project without an entry of its own.
STUB_ENGINE = textwrap.dedent(
    """\
    import json
    import os
    import sys

    argv = sys.argv[1:]
    log = os.environ.get("SECTION_STUB_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv, ensure_ascii=False) + chr(10))
    command = argv[0] if argv else ""
    if command == "version":
        payload = {"ok": True, "kind": "version", "text": "0.4.0", "version": "0.4.0"}
    elif command == "project-for":
        project = os.environ.get("SECTION_STUB_PROJECT") or ""
        payload = {
            "ok": True,
            "kind": "project_for",
            "text": "folder",
            "folder": argv[1] if len(argv) > 1 else "",
            "project": {"id": project, "name": project} if project else None,
        }
    elif command == "active":
        payload = {"ok": True, "kind": "active", "text": "active", "project": None}
    elif command == "say":
        payload = {"ok": True, "reply": "the agent answered"}
    elif command == "use":
        payload = {"ok": True, "project": argv[1] if len(argv) > 1 else ""}
    else:
        project = ""
        for index, argument in enumerate(argv):
            if argument == "--project" and index + 1 < len(argv):
                project = argv[index + 1]
            elif argument.startswith("--project="):
                project = argument.split("=", 1)[1]
        with open(os.environ["SECTION_STUB_STATE"], encoding="utf-8") as handle:
            state = json.load(handle)
        payload = (
            state.get(project)
            or state.get("*")
            or {"ok": True, "tasks": [], "release": {"version": "0.4.0", "state": "open"}}
        )
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + chr(10))
    sys.stdout.flush()
    """
)

RELEASE = {"version": "0.4.0", "state": "open"}


def state(tasks, release=None):
    return {"ok": True, "tasks": tasks, "release": dict(release or RELEASE)}


def _write_engine(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "section_stub.py"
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
    """A display that keeps the rows it erases from and the rows it writes on."""

    def __init__(self, columns: int = 60, lines: int = 20) -> None:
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

    def __init__(self, columns: int = 60, lines: int = 20) -> None:
        super().__init__()
        self.display = Watched(columns, lines)

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.display.write(text)
        return len(text)

    def text(self) -> str:
        return self.display.text()


def is_section_row(row: str) -> bool:
    """Whether ``row`` is one of the working-state section's own rows."""
    return row.startswith(
        ("in progress: ", "completed ", "queued ", "no task in progress", "no project selected")
    )


class SectionShapeTest(unittest.TestCase):
    """The section of one project, as it is composed from the engine's tasks."""

    def test_a_project_in_flight_names_the_three_entries_with_their_counts(self) -> None:
        rows = interactive.work_section(
            [
                {"id": "t-1", "state": "running", "title": "add a login screen"},
                {"id": "t-2", "state": "done", "title": "write the docs"},
                {"id": "t-3", "state": "done", "title": "ship the docs"},
                {"id": "t-4", "state": "ready", "title": "review the release"},
                {"id": "t-5", "state": "ready", "title": "publish the release"},
            ],
            "en",
        )
        self.assertLessEqual(len(rows), 2, rows)
        self.assertEqual(rows[0], "in progress: t-1 add a login screen")
        self.assertIn("completed 2, last: t-3 ship the docs", rows[1])
        self.assertIn("queued 2, next: t-4 review the release", rows[1])
        self.assertNotIn("t-5", " ".join(rows))
        self.assertNotIn("t-2", " ".join(rows))

    def test_a_long_completed_history_offers_only_its_last_entry(self) -> None:
        history = [
            {"id": "t-%d" % number, "state": "done", "title": "work %d" % number}
            for number in range(1, 61)
        ]
        rows = interactive.work_section(history, "en")
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0], "completed 60, last: t-60 work 60")
        self.assertNotIn("work 59", rows[0])

    def test_an_empty_queue_leaves_out_the_queued_part_and_shows_no_zero(self) -> None:
        rows = interactive.work_section(
            [{"id": "t-1", "state": "done", "title": "the only task"}], "en"
        )
        self.assertEqual(rows, ["completed 1, last: t-1 the only task"])
        self.assertNotIn("queued", rows[0])
        self.assertNotIn("0", rows[0])

    def test_nothing_completed_leaves_out_the_completed_part(self) -> None:
        rows = interactive.work_section(
            [{"id": "t-9", "state": "ready", "title": "next up"}], "en"
        )
        self.assertEqual(rows, ["queued 1, next: t-9 next up"])
        self.assertNotIn("completed", rows[0])
        self.assertNotIn("0", rows[0])

    def test_a_project_with_nothing_to_name_states_that_state(self) -> None:
        rows = interactive.work_section([], "en")
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("no task in progress", rows[0])

    def test_a_task_that_is_neither_working_nor_done_nor_queued_is_not_named(self) -> None:
        rows = interactive.work_section(
            [{"id": "t-1", "state": "failed", "title": "ship it"}], "en"
        )
        self.assertNotIn("ship it", " ".join(rows))
        self.assertIn("no task in progress", rows[0])

    def test_the_section_speaks_the_owners_language(self) -> None:
        entry = [{"id": "t-1", "state": "running", "title": "add a login screen"}]
        self.assertIn("в работе: t-1", interactive.work_section(entry, "ru")[0])
        self.assertIn("en cours : t-1", interactive.work_section(entry, "fr")[0])
        self.assertIn("en curso: t-1", interactive.work_section(entry, "es")[0])

    def test_the_section_never_takes_more_than_two_rows(self) -> None:
        comp = screen.Composition(dict(LABELS))
        comp.set_section(["first row", "second row", "third row"])
        self.assertEqual(comp.section_lines(80), ["first row", "second row"])

    def test_a_line_longer_than_the_display_is_shortened_to_it(self) -> None:
        rows = interactive.work_section(
            [
                {
                    "id": "t-1",
                    "state": "running",
                    "title": "a task name that is far longer than any row can hold",
                },
                {"id": "t-2", "state": "ready", "title": "a next task name that is long too"},
            ],
            "en",
        )
        comp = screen.Composition(dict(LABELS))
        comp.set_section(rows)
        drawn = comp.section_lines(30)
        self.assertLessEqual(len(drawn), 2, drawn)
        for row in drawn:
            self.assertLessEqual(screen.cell_width(row), 30, row)


class SectionCase(unittest.TestCase):
    """A terminal session whose engine state the test changes while it runs."""

    size = (80, 20)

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
        self.daemon = start_daemon(self, self.home / "engine-home")
        os.environ.update(
            {
                "NO_COLOR": "1",
                "FORGEL_HOME": str(self.daemon.home),
                "FORGEL_CODE_HOME": str(self.home / "session"),
                "SECTION_STUB_STATE": str(self.state_file),
                "SECTION_STUB_LOG": str(self.log),
            }
        )
        self.daemon.env = dict(os.environ)
        self.set_state(state([]))

    def restore(self, saved: dict) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def set_state(self, value) -> None:
        if isinstance(value, dict) and ("tasks" in value or "ok" in value):
            # One payload answers for every project the session names.
            value = {"*": value}
        temporary = self.state_file.with_name("state.json.tmp")
        temporary.write_text(json.dumps(value), encoding="utf-8")
        os.replace(temporary, self.state_file)

    def open(
        self, current=None, project: str = "acme", read: bool = True
    ) -> interactive.InteractiveSession:
        """Open a session on the terminal and show the state it reads."""
        if project is not None:
            os.environ["SECTION_STUB_PROJECT"] = project
            self.daemon.env["SECTION_STUB_PROJECT"] = project
        else:
            os.environ.pop("SECTION_STUB_PROJECT", None)
            self.daemon.env.pop("SECTION_STUB_PROJECT", None)
        if current is not None:
            self.set_state(current)
        self.screen = Screen(*self.size)
        self.session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            self.store,
            self.screen,
            self.screen,
            terminal=Terminal(self.screen, self.screen, size=self.size),
        )
        self.addCleanup(close_session, self.session)
        self.session.resolve_active_project()
        if read:
            self.session.refresh()
        self.session.paint()
        return self.session

    def read(self) -> None:
        """Show the state the engine reports now, as a request's end does."""
        self.session.refresh()

    def calls(self):
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def layout(self):
        """The screen as its journal, its section rows and its input row.

        The input window is framed, so its border above stands between the
        section and the row being typed; the row inside the frame is the one
        the owner reads as the input.
        """
        rows = [row.rstrip() for row in self.screen.text().split("\n")]
        top = len(rows) - 1
        while top >= 0 and not rows[top].startswith(screen.INPUT_TOP_LEFT):
            top -= 1
        input_row = rows[top + 1] if 0 <= top < len(rows) - 1 else ""
        index = top - 1
        section_rows = []
        # The work area keeps its two rows, a part it has nothing to say about
        # leaving its row empty, so a row of it may be blank.
        while index >= 0 and (rows[index] == "" or is_section_row(rows[index])):
            if is_section_row(rows[index]):
                section_rows.insert(0, rows[index])
            index -= 1
        return rows[:index + 1], section_rows, input_row


class OpeningScreenTest(SectionCase):
    """What the first screen carries, and what it no longer carries."""

    def test_the_first_screen_names_the_work_in_two_rows_and_no_history(self) -> None:
        self.open(
            state(
                [
                    {"id": "t-1", "state": "running", "title": "add a login screen"},
                    {"id": "t-2", "state": "done", "title": "write the docs"},
                    {"id": "t-3", "state": "done", "title": "ship the docs"},
                    {"id": "t-4", "state": "ready", "title": "review the release"},
                    {"id": "t-5", "state": "ready", "title": "publish the release"},
                ]
            )
        )
        journal, section, _input = self.layout()
        self.assertLessEqual(len(section), 2, section)
        self.assertEqual(section[0], "in progress: t-1 add a login screen")
        self.assertIn("completed 2, last: t-3 ship the docs", section[1])
        self.assertIn("queued 2, next: t-4 review the release", section[1])
        # The completed-task history is not printed as one continuous list: the
        # earlier finished task appears nowhere, and no task list is shown.
        self.assertNotIn("t-2", "\n".join(journal + section))
        self.assertNotIn("tasks:", "\n".join(journal + section))
        shown = "\n".join(journal + section)
        self.assertEqual(shown.count("t-1"), 1, shown)
        self.assertIn("release: 0.4.0 open", journal)

    def test_a_long_history_takes_the_same_room_as_a_short_one(self) -> None:
        self.open(
            state([{"id": "t-1", "state": "done", "title": "the only task"}])
        )
        short = len(self.screen.text().split("\n"))

        history = [
            {"id": "t-%d" % number, "state": "done", "title": "work %d" % number}
            for number in range(1, 61)
        ]
        self.set_state(state(history))
        self.read()
        rows = self.screen.text().split("\n")
        self.assertEqual(len(rows), short, "\n".join(rows))
        _journal, section, _input = self.layout()
        self.assertEqual(section, ["completed 60, last: t-60 work 60"])
        self.assertNotIn("work 59", "\n".join(rows))

    def test_one_completed_task_and_an_empty_queue_show_no_zero(self) -> None:
        self.open(
            state([{"id": "t-1", "state": "done", "title": "the only task"}])
        )
        _journal, section, _input = self.layout()
        self.assertEqual(section, ["completed 1, last: t-1 the only task"])
        self.assertNotIn("queued", "\n".join(section))
        self.assertNotIn("0", "\n".join(section))

    def test_with_no_project_selected_the_section_shows_the_daemons_work(self) -> None:
        self.set_state(
            {
                "": {
                    "ok": True,
                    "kind": "projects",
                    "text": "",
                    "projects": [{"id": "acme-1", "name": "acme"}],
                },
                "acme-1": state(
                    [
                        {
                            "id": "t-1",
                            "state": "running",
                            "title": "the daemon's task",
                        },
                        {"id": "t-2", "state": "ready", "title": "the next task"},
                    ]
                ),
            }
        )
        self.open(project=None)
        self.assertFalse(self.store.selected())
        _journal, section, _input = self.layout()
        self.assertLessEqual(len(section), 2, section)
        # The work the daemon reports is shown unfiltered, with no project of
        # the session's own named.
        self.assertEqual(section[0], "in progress: t-1 the daemon's task")
        self.assertIn("queued 1, next: t-2 the next task", section[1])
        self.assertNotIn("acme", "\n".join(section))
        self.assertIn("project: none (no project is set)", self.screen.text())

    def test_the_daemon_listing_stays_beside_each_projects_work(self) -> None:
        def snapshot(acme_state, beta_state):
            return {
                "": {
                    "ok": True,
                    "kind": "projects",
                    "text": (
                        "Projects: 2\n"
                        "* acme-1  acme\n"
                        "    gen 1  %s\n"
                        "  beta-1  beta\n"
                        "    gen 1  %s" % (acme_state, beta_state)
                    ),
                    "projects": [
                        {"id": "acme-1", "name": "acme", "state": acme_state},
                        {"id": "beta-1", "name": "beta", "state": beta_state},
                    ],
                },
                "acme-1": state(
                    [{"id": "a-1", "state": "pending", "title": "acme entry point"}]
                ),
                "beta-1": state(
                    [{"id": "b-1", "state": "pending", "title": "beta entry point"}]
                ),
            }

        self.set_state(snapshot("task paused", "running the audit"))
        self.open(project=None)
        # The unfiltered list is a persistent region of the fixed screen of
        # its own, closed by its own rule; the work rows stand beside it under
        # their own project names.
        self.assertEqual(
            self.session.listing_region,
            [
                "Projects: 2",
                "* acme-1  acme",
                "    gen 1  task paused",
                "  beta-1  beta",
                "    gen 1  running the audit",
                interactive.LISTING_RULE,
            ],
        )
        self.assertEqual(
            self.session.section,
            [
                "acme (acme-1)",
                "  queued 1, next: a-1 acme entry point",
                "",
                "beta (beta-1)",
                "  queued 1, next: b-1 beta entry point",
                "",
            ],
        )
        shown = self.screen.text()
        for row in (
            "Projects: 2",
            "* acme-1  acme",
            "    gen 1  task paused",
            "  beta-1  beta",
            "    gen 1  running the audit",
            interactive.LISTING_RULE,
            "acme (acme-1)",
            "beta (beta-1)",
        ):
            self.assertIn(row, shown)

        # One project's work moves: its own entry in the unfiltered listing
        # and its own work block change while the other project's stay as they
        # were.
        moved = snapshot("waiting for the review", "running the audit")
        moved["acme-1"] = state(
            [{"id": "a-1", "state": "running", "title": "acme entry point"}]
        )
        self.set_state(moved)
        self.read()
        self.assertEqual(
            self.session.listing_region,
            [
                "Projects: 2",
                "* acme-1  acme",
                "    gen 1  waiting for the review",
                "  beta-1  beta",
                "    gen 1  running the audit",
                interactive.LISTING_RULE,
            ],
        )
        self.assertEqual(
            self.session.section,
            [
                "acme (acme-1)",
                "  in progress: a-1 acme entry point",
                "",
                "beta (beta-1)",
                "  queued 1, next: b-1 beta entry point",
                "",
            ],
        )

    def test_a_one_line_listing_entry_keeps_its_state_current(self) -> None:
        listed = (
            "Projects: 2\n"
            "* acme-1  acme  task paused\n"
            "* beta-1  beta  task paused"
        )
        updated = interactive.listing_with_current_states(
            listed,
            [
                {"id": "acme-1", "name": "acme", "state": "running the audit"},
                {"id": "beta-1", "name": "beta", "state": "task paused"},
            ],
        )
        self.assertEqual(
            updated.split("\n"),
            [
                "Projects: 2",
                "* acme-1  acme  running the audit",
                "* beta-1  beta  task paused",
            ],
        )

    def test_a_one_line_listing_with_indented_entries_keeps_both_identities(
        self,
    ) -> None:
        listed = (
            "Projects: 2\n"
            "* acme-1  acme  task paused\n"
            "  beta-1  beta  task paused"
        )
        updated = interactive.listing_with_current_states(
            listed,
            [
                {"id": "acme-1", "name": "acme", "state": "running the audit"},
                {"id": "beta-1", "name": "beta", "state": "waiting for the review"},
            ],
        )
        self.assertEqual(
            updated.split("\n"),
            [
                "Projects: 2",
                "* acme-1  acme  running the audit",
                "  beta-1  beta  waiting for the review",
            ],
        )

    def test_work_wording_stays_out_of_the_listing_block(self) -> None:
        listed = (
            "Projects: 2\n"
            "* acme-1  acme  task paused\n"
            "* beta-1  beta  completed 1, last: b-1 beta entry point"
        )
        updated = interactive.listing_with_current_states(
            listed,
            [
                {
                    "id": "acme-1",
                    "name": "acme",
                    "state": "task paused",
                },
                {
                    "id": "beta-1",
                    "name": "beta",
                    "state": (
                        "in progress: b-2 beta work · release stage: audit"
                        " · completed 1, last: b-1 beta entry point"
                    ),
                },
            ],
        )
        self.assertEqual(
            updated.split("\n"),
            [
                "Projects: 2",
                "* acme-1  acme  task paused",
                "* beta-1  beta",
            ],
        )
        for wording in (
            "in progress:",
            "completed ",
            "queued ",
            "release stage:",
            "last:",
            "next:",
        ):
            self.assertNotIn(wording, updated)

    def test_a_listing_built_from_the_projects_it_holds_names_each_one(self) -> None:
        updated = interactive.listing_with_current_states(
            "",
            [
                {"id": "acme-1", "name": "acme", "state": "task paused"},
                {
                    "id": "beta-1",
                    "name": "beta",
                    "state": "in progress: b-1 beta work",
                },
            ],
        )
        self.assertEqual(
            updated.split("\n"),
            [
                "Projects: 2",
                "* acme-1  acme  task paused",
                "* beta-1  beta",
            ],
        )

    def test_a_shorter_state_replaces_the_longer_wording_it_moved_past(self) -> None:
        listed = (
            "Projects: 2\n"
            "* acme-1  acme\n"
            "    gen 1  task paused\n"
            "  beta-1  beta\n"
            "    gen 1  working on the release"
        )
        updated = interactive.listing_with_current_states(
            listed,
            [
                {"id": "acme-1", "name": "acme", "state": "paused"},
                {"id": "beta-1", "name": "beta", "state": "release"},
            ],
        )
        self.assertEqual(
            updated.split("\n"),
            [
                "Projects: 2",
                "* acme-1  acme",
                "    gen 1  paused",
                "  beta-1  beta",
                "    gen 1  release",
            ],
        )

    def test_the_listing_keeps_each_projects_state_current_and_stays(self) -> None:
        def snapshot(acme_state, beta_state, text=None):
            return {
                "": {
                    "ok": True,
                    "kind": "projects",
                    "text": (
                        "Projects: 2\n"
                        "* acme-1  acme\n"
                        "    gen 1  task paused\n"
                        "  beta-1  beta\n"
                        "    gen 1  task paused"
                        if text is None
                        else text
                    ),
                    "projects": [
                        {
                            "id": "acme-1",
                            "name": "acme",
                            "generation": 2,
                            "state": acme_state,
                        },
                        {
                            "id": "beta-1",
                            "name": "beta",
                            "generation": 1,
                            "state": beta_state,
                        },
                    ],
                },
                "acme-1": state(
                    [{"id": "a-1", "state": "pending", "title": "acme entry point"}]
                ),
                "beta-1": state(
                    [{"id": "b-1", "state": "pending", "title": "beta entry point"}]
                ),
            }

        expected = [
            "Projects: 2",
            "* acme-1  acme",
            "    gen 2  running the audit",
            "  beta-1  beta",
            "    gen 1  task paused",
        ]
        self.set_state(snapshot("running the audit", "task paused"))
        self.open(project=None)
        # The listing the daemon wrote carries each project's own state as that
        # project's entry states it, as a persistent region of the fixed screen
        # beside each project's own work block.
        self.assertEqual(self.session.listing_region[:5], expected)
        self.assertEqual(self.session.listing_region[5], interactive.LISTING_RULE)
        self.assertIn("acme (acme-1)", self.session.section)
        self.assertIn("beta (beta-1)", self.session.section)
        shown = self.screen.text()
        for row in expected + ["acme (acme-1)", "beta (beta-1)"]:
            self.assertIn(row, shown)

        # One project's work moves while the listing's text still says the old
        # state: its own entry's state appears in the list and its own block,
        # while the other project's entry and block stay where they were.
        moved = snapshot("waiting for the review", "task paused")
        moved["acme-1"] = state(
            [{"id": "a-1", "state": "running", "title": "acme entry point"}]
        )
        self.set_state(moved)
        self.read()
        self.assertEqual(
            self.session.listing_region[:5],
            [
                "Projects: 2",
                "* acme-1  acme",
                "    gen 2  waiting for the review",
                "  beta-1  beta",
                "    gen 1  task paused",
            ],
        )
        self.assertIn("in progress: a-1 acme entry point", "\n".join(self.session.section))
        self.assertIn("beta (beta-1)", self.session.section)
        shown = self.screen.text()
        for row in (
            "Projects: 2",
            "* acme-1  acme",
            "    gen 2  waiting for the review",
            "  beta-1  beta",
            "    gen 1  task paused",
            "acme (acme-1)",
            "beta (beta-1)",
        ):
            self.assertIn(row, shown)

        # A report that carries no listing takes none of the list away.
        silent = snapshot("waiting for the review", "task paused", text="")
        silent[""] = {"ok": True, "kind": "projects", "text": "", "projects": []}
        self.set_state(silent)
        self.read()
        self.assertEqual(
            self.session.listing_region[:5],
            [
                "Projects: 2",
                "* acme-1  acme",
                "    gen 2  waiting for the review",
                "  beta-1  beta",
                "    gen 1  task paused",
            ],
        )

    def test_only_the_selected_projects_tasks_are_shown(self) -> None:
        self.set_state(
            {
                "acme": state(
                    [
                        {"id": "t-1", "state": "running", "title": "acme's task"},
                        {"id": "t-2", "state": "ready", "title": "acme's next task"},
                    ]
                ),
                "other": state(
                    [
                        {"id": "x-1", "state": "running", "title": "another task"},
                        {"id": "x-2", "state": "done", "title": "another finished task"},
                    ]
                ),
            }
        )
        self.open()
        shown = self.screen.text()
        self.assertIn("in progress: t-1 acme's task", shown)
        self.assertIn("queued 1, next: t-2 acme's next task", shown)
        self.assertNotIn("x-1", shown)
        self.assertNotIn("another finished task", shown)
        self.assertIn(["tasks", "--project", "acme", "--json"], self.calls())

    def test_switching_the_project_shows_the_new_projects_work(self) -> None:
        self.set_state(
            {
                "acme": state(
                    [
                        {"id": "t-1", "state": "running", "title": "acme's task"},
                        {"id": "t-2", "state": "done", "title": "acme's finished task"},
                    ]
                ),
                "other": state(
                    [
                        {"id": "x-1", "state": "running", "title": "other's task"},
                        {"id": "x-2", "state": "done", "title": "other's finished task"},
                        {"id": "x-3", "state": "ready", "title": "other's next task"},
                    ]
                ),
            }
        )
        self.open()
        self.assertIn("in progress: t-1 acme's task", self.screen.text())

        self.session.switch_project("other")
        self.read()

        _journal, section, _input = self.layout()
        self.assertLessEqual(len(section), 2, section)
        self.assertEqual(section[0], "in progress: x-1 other's task")
        self.assertIn("completed 1, last: x-2 other's finished task", section[1])
        self.assertIn("queued 1, next: x-3", section[1])
        shown = self.screen.text()
        self.assertNotIn("t-1", shown)
        self.assertNotIn("acme's finished task", shown)

    def test_a_project_without_a_task_shows_its_own_empty_state(self) -> None:
        self.set_state(
            {
                "acme": state([]),
                "other": state([{"id": "x-1", "state": "running", "title": "a task"}]),
            }
        )
        self.open()
        _journal, section, _input = self.layout()
        self.assertEqual(len(section), 1, section)
        self.assertIn("no task in progress", section[0])
        self.assertNotIn("x-1", self.screen.text())

    def test_the_selected_project_is_shown_before_its_state_arrives(self) -> None:
        self.open(read=False)
        shown = self.screen.text()
        self.assertIn("project: acme", shown)
        self.assertIn("forgel>", shown)

    def test_the_work_area_keeps_two_rows_before_the_state_arrives(self) -> None:
        self.open(read=False)
        rows = [row.rstrip() for row in self.screen.text().split("\n")]
        top = max(
            index
            for index, row in enumerate(rows)
            if row.startswith(screen.INPUT_TOP_LEFT)
        )
        # The work area already takes its two rows, empty while the state it
        # belongs to has not been read.
        self.assertEqual(rows[top - 2:top], ["", ""])

        self.set_state(
            state(
                [
                    {"id": "t-1", "state": "running", "title": "the running work"},
                    {"id": "t-2", "state": "ready", "title": "the next work"},
                ]
            )
        )
        self.read()

        after = [row.rstrip() for row in self.screen.text().split("\n")]
        top_after = max(
            index
            for index, row in enumerate(after)
            if row.startswith(screen.INPUT_TOP_LEFT)
        )
        # Filling the area keeps it in the same two rows right above the input
        # window; the input window itself is not moved or rewritten.
        bottom = next(
            index for index, row in enumerate(rows)
            if row.startswith(screen.INPUT_BOTTOM_LEFT)
        )
        bottom_after = next(
            index for index, row in enumerate(after)
            if row.startswith(screen.INPUT_BOTTOM_LEFT)
        )
        self.assertEqual(
            after[top_after:bottom_after + 1], rows[top:bottom + 1]
        )
        self.assertEqual(
            after[top_after - 2],
            "in progress: t-1 the running work",
        )
        self.assertIn("queued 1, next: t-2 the next work", after[top_after - 1])
        # The block under the window takes the release and the task the state
        # read reported, in the two rows it already held.
        self.assertIn("release: 0.4.0", after[bottom_after + 1])
        self.assertIn("tasks: 0 of 2 finished", after[bottom_after + 1])
        self.assertIn("task: t-1 the running work", after[bottom_after + 2])

    def test_the_first_screen_is_drawn_before_the_engine_is_asked_for_a_daemon(
        self,
    ) -> None:
        os.environ["SECTION_STUB_PROJECT"] = "acme"
        self.daemon.env["SECTION_STUB_PROJECT"] = "acme"
        self.set_state(
            state([{"id": "t-1", "state": "running", "title": "the work"}])
        )
        self.screen = Screen(*self.size)
        session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            self.store,
            self.screen,
            self.screen,
            terminal=Terminal(self.screen, self.screen, size=self.size),
        )
        self.session = session
        seen = {}

        def ensure_daemon():
            seen["screen"] = self.screen.text()

        session.engine.ensure_daemon = ensure_daemon
        session.terminal.eof = True
        self.assertEqual(session.run(), 0)
        # The session's first moment is on screen before the engine is asked
        # anything, so an engine that is slow to answer does not keep the owner
        # from seeing where the work stands and typing.
        first = seen.get("screen")
        self.assertIsNotNone(first, "the session never asked for a daemon")
        self.assertIn("forgel>", first)
        self.assertIn("in progress: t-1 the work", self.screen.text())

    def test_the_section_is_masked_before_it_is_kept(self) -> None:
        self.open(
            state(
                [
                    {
                        "id": "t-1",
                        "state": "running",
                        "title": "use password=hunter2",
                    }
                ]
            )
        )
        self.assertIn("[redacted]", self.screen.text())
        self.assertNotIn("hunter2", self.screen.text())
        self.assertNotIn("hunter2", "\n".join(self.session.section))
        self.assertNotIn("hunter2", self.session.last_state or "")


class MovingWorkTest(SectionCase):
    """The section keeps itself current in place, and says nothing twice."""

    def test_work_that_moves_changes_the_same_rows_in_place(self) -> None:
        self.open(
            state(
                [
                    {"id": "t-1", "state": "running", "title": "add a login screen"},
                    {"id": "t-2", "state": "done", "title": "write the docs"},
                    {"id": "t-3", "state": "ready", "title": "review the release"},
                    {"id": "t-4", "state": "ready", "title": "publish the release"},
                ]
            )
        )
        journal_before, section_before, input_before = self.layout()
        rows_before = len(self.screen.text().split("\n"))
        self.assertEqual(section_before[0], "in progress: t-1 add a login screen")

        self.set_state(
            state(
                [
                    {"id": "t-1", "state": "done", "title": "add a login screen"},
                    {"id": "t-2", "state": "done", "title": "write the docs"},
                    {"id": "t-3", "state": "running", "title": "review the release"},
                    {"id": "t-4", "state": "ready", "title": "publish the release"},
                ]
            )
        )
        self.screen.display.erased.clear()
        self.screen.display.written.clear()
        self.read()

        journal_after, section_after, input_after = self.layout()
        rows_after = self.screen.text().split("\n")
        # The earlier journal stays as it was and the reported status changes
        # join it in the order the engine reported them.
        self.assertEqual(journal_after[: len(journal_before)], journal_before)
        added = "\n".join(journal_after[len(journal_before):])
        self.assertIn("▸ task t-1 add a login screen: running → done", added)
        self.assertIn("▸ task t-3 review the release: ready → running", added)
        self.assertEqual(input_after, input_before)
        self.assertEqual(len(section_after), len(section_before))
        self.assertEqual(
            section_after[0], "in progress: t-3 review the release"
        )
        self.assertIn("completed 2, last: t-2 write the docs", section_after[1])
        self.assertIn("queued 1, next: t-4 publish the release", section_after[1])
        shown = "\n".join(rows_after)
        self.assertNotIn("in progress: t-1", shown)
        self.assertNotIn("next: t-3", shown)
        # The input window still stands whole and unchanged under the work area.
        self.assertEqual(
            sum(1 for row in rows_after if row.startswith(screen.INPUT_TOP_LEFT)), 1
        )

    def test_a_read_that_finds_the_same_work_writes_nothing(self) -> None:
        self.open(
            state(
                [
                    {"id": "t-1", "state": "running", "title": "add a login screen"},
                    {"id": "t-2", "state": "done", "title": "write the docs"},
                ]
            )
        )
        before = self.screen.getvalue()
        self.screen.display.erased.clear()
        for _ in range(3):
            self.read()
            self.session.paint()
        self.assertEqual(self.screen.getvalue(), before)
        self.assertEqual(self.screen.display.erased, [])

    def test_typing_leaves_the_section_and_the_journal_as_they_were(self) -> None:
        self.open(
            state(
                [
                    {"id": "t-1", "state": "running", "title": "add a login screen"},
                    {"id": "t-2", "state": "ready", "title": "write the docs"},
                ]
            )
        )
        journal_before, section_before, _input = self.layout()
        self.screen.display.erased.clear()

        self.session.dispatch(Key("char", "a"))

        self.assertIn("forgel> a", self.screen.text())
        journal_after, section_after, input_after = self.layout()
        self.assertEqual(journal_after, journal_before)
        self.assertEqual(section_after, section_before)
        self.assertTrue(
            input_after.startswith(screen.INPUT_SIDE + " forgel> a"), input_after
        )
        self.assertTrue(
            all(row >= len(journal_before) for row in self.screen.display.erased),
            "a row above the section was rewritten: %r"
            % (self.screen.display.erased,),
        )

    def test_scrolling_and_a_window_that_kept_its_size_write_nothing(self) -> None:
        self.open(
            state(
                [
                    {"id": "t-1", "state": "running", "title": "add a login screen"},
                    {"id": "t-2", "state": "done", "title": "write the docs"},
                ]
            )
        )
        status = interactive._message("state_idle", "en")
        self.assertEqual(self.screen.text().count(status), 1)
        before = self.screen.getvalue()

        for name in ("page-up", "page-down", "dialog-top", "dialog-bottom"):
            self.session.dispatch(Key(name))
        self.session.paint()

        self.assertEqual(self.screen.getvalue(), before)
        self.assertEqual(self.screen.text().count(status), 1)


class UnfilteredWorkAreaTest(unittest.TestCase):
    """The daemon's list and every project's work share one work area."""

    LIST = [
        "Projects: 2",
        "* acme-1  acme  task paused",
        "* beta-1  beta  working on the release",
        interactive.LISTING_RULE,
    ]

    BLOCKS = [
        "acme (acme-1)",
        "  queued 1, next: a-1 acme entry point",
        "",
        "beta (beta-1)",
        "  in progress: b-1 beta entry point",
        "",
    ]

    def composition(self):
        comp = screen.Composition(dict(LABELS))
        comp.set_section(
            self.LIST + self.BLOCKS,
            limit=None,
            wrap=True,
        )
        return comp

    def frame_rows(self, height: int):
        comp = self.composition()
        lines, _cursor = comp.frame(100, height, "", PROMPT, 0)
        return [row.rstrip() for row in lines]

    def test_the_list_is_drawn_above_the_work_rows_and_the_input_window(self) -> None:
        rows = self.frame_rows(30)
        start = rows.index("Projects: 2")
        self.assertEqual(rows[start:start + 4], self.LIST)
        self.assertEqual(rows[start + 4], "acme (acme-1)")
        self.assertIn("  in progress: b-1 beta entry point", rows)
        self.assertTrue(
            any(row.startswith(screen.INPUT_TOP_LEFT) for row in rows), rows
        )
        bottoms = [
            index
            for index, row in enumerate(rows)
            if row.startswith(screen.INPUT_BOTTOM_LEFT)
            and row.endswith(screen.INPUT_BOTTOM_RIGHT)
        ]
        self.assertEqual(len(bottoms), 1, rows)
        # The block under the input window keeps its two rows below the frame.
        self.assertEqual(len(rows) - bottoms[0] - 1, screen.BLOCK_ROWS, rows)

    def test_the_list_is_closed_by_a_frame_corner(self) -> None:
        self.assertTrue(
            interactive.LISTING_RULE.startswith(screen.INPUT_BOTTOM_LEFT)
        )

    def test_the_list_reads_as_its_own_block_above_the_work_rows(self) -> None:
        display = Display(100, 30)
        painter = screen.ScreenPainter(display.write)
        painter.paint(self.composition(), 100, 30, "", PROMPT, 0)
        rows = ["".join(row).rstrip() for row in display.rows]
        block = []
        borders = (screen.INPUT_TOP_LEFT, screen.INPUT_BOTTOM_LEFT, screen.INPUT_SIDE)
        work = ("in progress:", "completed ", "queued ", "no task in progress")
        for row in rows[rows.index("Projects: 2"):]:
            text = row.strip()
            if not text:
                continue
            if text[0] in borders or text.startswith(work):
                break
            block.append(text)
        self.assertEqual(block, [row.strip() for row in self.LIST[:-1]])

    def test_the_input_window_stays_whole_when_the_display_is_short(self) -> None:
        rows = self.frame_rows(10)
        self.assertTrue(
            any(row.startswith(screen.INPUT_TOP_LEFT) for row in rows), rows
        )
        bottoms = [
            index
            for index, row in enumerate(rows)
            if row.startswith(screen.INPUT_BOTTOM_LEFT)
            and row.endswith(screen.INPUT_BOTTOM_RIGHT)
        ]
        self.assertEqual(len(bottoms), 1, rows)
        self.assertEqual(len(rows) - bottoms[0] - 1, screen.BLOCK_ROWS, rows)
        self.assertIn("forgel>", "\n".join(rows))

    def test_every_project_block_is_rendered_whole_at_gate_size(self) -> None:
        section = self.LIST + [
            "acme (acme-1)",
            "  queued 1, next: a-1 acme entry point",
            "",
            "beta (beta-1)",
            "  in progress: b-1 beta entry point",
            "  release stage: audit",
            "  completed 2, last: b-0 beta done",
            "",
        ]
        comp = screen.Composition(dict(LABELS))
        comp.set_section(section, limit=None, wrap=True)
        display = Display(100, 30)
        painter = screen.ScreenPainter(display.write)
        painter.paint(comp, 100, 30, "", PROMPT, 0)
        rows = ["".join(row).rstrip() for row in display.rows]
        start = rows.index("Projects: 2")
        self.assertEqual(rows[start:start + len(section)], section)
        self.assertTrue(
            any(row.startswith(screen.INPUT_TOP_LEFT) for row in rows),
            "\n".join(rows),
        )
        self.assertTrue(
            any(row.startswith(screen.INPUT_BOTTOM_LEFT) for row in rows),
            "\n".join(rows),
        )

    def test_the_rendered_section_keeps_its_first_rows_when_room_is_tight(
        self,
    ) -> None:
        comp = self.composition()
        display = Display(100, 12)
        painter = screen.ScreenPainter(display.write)
        painter.paint(comp, 100, 12, "", PROMPT, 0)
        rows = ["".join(row).rstrip() for row in display.rows]
        start = rows.index("Projects: 2")
        self.assertEqual(rows[start:start + 4], self.LIST)
        self.assertLess(start, len(rows) - 4)
        self.assertTrue(
            any(row.startswith(screen.INPUT_TOP_LEFT) for row in rows[start + 4:]),
            "\n".join(rows),
        )
        self.assertTrue(
            any(row.startswith(screen.INPUT_BOTTOM_LEFT) for row in rows),
            "\n".join(rows),
        )


class AnswerRenderingTest(unittest.TestCase):
    """Diffs and marked-up answers keep their appearance beside the section."""

    def test_a_diff_and_a_marked_up_answer_are_still_drawn_as_such(self) -> None:
        comp = screen.Composition(dict(LABELS), markup.MARKUP)
        comp.set_section(["in progress: t-1 add a login screen"])
        comp.add_owner("show it")
        comp.add_answer()
        comp.append_text("# Release notes\n\n```diff\n" + CHANGE + "\n```\n")
        comp.finish(screen.DONE)
        display = Display(70, 24)
        painter = screen.ScreenPainter(display.write, 70)
        painter.paint(comp, 70, 24, "", PROMPT, 0)
        shown = display.text()

        self.assertIn(screen.HEADING_MARK + "Release notes", shown)
        self.assertNotIn("# Release notes", shown)
        self.assertNotIn("```", shown)
        rows = shown.split("\n")
        added = [row for row in rows if "print('hello')" in row]
        removed = [row for row in rows if "print('goodbye')" in row]
        self.assertEqual(len(added), 1, shown)
        self.assertEqual(len(removed), 1, shown)
        self.assertIn(screen.DIFF_ADDED, added[0])
        self.assertIn(screen.DIFF_REMOVED, removed[0])
        self.assertEqual(shown.count("in progress: t-1 add a login screen"), 1)
        self.assertTrue(
            any(row.startswith(screen.INPUT_SIDE + " " + PROMPT.strip()) for row in rows),
            shown,
        )

    def test_an_unchanged_section_and_input_are_not_drawn_again(self) -> None:
        comp = screen.Composition(dict(LABELS), markup.MARKUP)
        comp.set_section(["in progress: t-1 add a login screen"])
        display = Display(60, 16)
        written = []

        def write(text: str) -> None:
            written.append(text)
            display.write(text)

        painter = screen.ScreenPainter(write, 60)
        painter.paint(comp, 60, 16, "", PROMPT, 0)
        self.assertIn("in progress: t-1 add a login screen", display.text())
        written.clear()

        painter.paint(comp, 60, 16, "", PROMPT, 0)
        self.assertEqual("".join(written), "", "an unchanged section was drawn again")

        comp.set_section(["in progress: t-2 write the docs"])
        painter.paint(comp, 60, 16, "", PROMPT, 0)
        shown = display.text()
        self.assertIn("in progress: t-2 write the docs", shown)
        self.assertNotIn("in progress: t-1", shown)


if __name__ == "__main__":
    unittest.main()
