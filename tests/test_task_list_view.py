"""The task list is a structured colour-coded view with on-demand task detail.

The existing task-list entry point shows the current release's tasks as one
compact row per task with its status wording and, for the active task, a
visible non-colour marker. Selecting a task opens exactly one detail view with
labelled sections for its name, status and requirements document, wrapped to
the window and scrollable; closing returns to the list and opening the list
again never brings the previous detail back. Long lists scroll, and the list
shows only the current release's tasks of the session's project.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import stat
import sys
import tempfile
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
from tests.fake_daemon import start_daemon  # noqa: E402

STUB_ENGINE = textwrap.dedent(
    """\
    import json
    import os
    import sys

    argv = sys.argv[1:]
    command = argv[0] if argv else ""
    log = os.environ.get("TASK_LIST_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv, ensure_ascii=False) + chr(10))

    def emit(payload):
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + chr(10))
        sys.stdout.flush()

    if command == "version":
        emit({"ok": True, "kind": "version", "text": "0.10.0",
              "version": "0.10.0"})
    elif command == "tasks":
        emit(json.loads(os.environ.get("TASK_LIST_TASKS", "{}")))
    elif command == "status":
        emit(json.loads(os.environ.get("TASK_LIST_STATUS", "{}")))
    elif command == "projects":
        emit({"ok": True, "projects": [], "text": ""})
    elif command == "session":
        emit({"ok": True})
    elif command == "project-for":
        emit({"ok": True, "folder": argv[1] if len(argv) > 1 else "",
              "project": None})
    elif command == "use":
        emit({"ok": True, "project": {"id": argv[1], "name": argv[1]}})
    elif command == "say":
        emit({"ok": True, "reply": "done"})
    else:
        emit({"ok": True})
    """
)

OPENS = re.compile(r"\A\x1b\[([0-9;]+)m")
STYLE = re.compile(r"\x1b\[[0-9;]*m")


def wait_for(predicate, timeout: float = 20.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class Screen(io.StringIO):
    """Output that is a terminal: what is written is drawn on its display."""

    def __init__(self, columns: int = 80, lines: int = 24) -> None:
        super().__init__()
        self.display = Display(columns, lines)

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.display.write(text)
        return len(text)

    def text(self) -> str:
        return self.display.text()


def labels() -> dict:
    return interactive._screen_labels("en")


def task(task_id: str, state: str, title: str, **extra) -> dict:
    entry = {"id": task_id, "state": state, "title": title}
    entry.update(extra)
    return entry


class ViewCase(unittest.TestCase):
    """A session on a terminal against the scripted stand-in engine."""

    size = (80, 24)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.engine_path = self._launcher()
        self.log = self.home / "argv.log"
        saved = dict(os.environ)
        self.addCleanup(self._restore, saved)
        os.environ.clear()
        self.daemon = start_daemon(self, self.home / "engine-home")
        os.environ.update(
            {
                "NO_COLOR": "1",
                "FORGEL_HOME": str(self.daemon.home),
                "FORGEL_CODE_HOME": str(self.home / "config"),
                "FORGEL_CODE_NO_DAEMON": "1",
                "FORGEL_ENGINE": str(self.engine_path),
                "TASK_LIST_LOG": str(self.log),
                "TASK_LIST_TASKS": json.dumps({"ok": True, "tasks": []}),
                "TASK_LIST_STATUS": json.dumps(
                    {"ok": True, "release": {"version": "0.10.0", "state": "running"}}
                ),
            }
        )
        self.daemon.env = dict(os.environ)

    def set_payloads(self, tasks: list, status: dict) -> None:
        os.environ["TASK_LIST_TASKS"] = json.dumps({"ok": True, "tasks": tasks})
        os.environ["TASK_LIST_STATUS"] = json.dumps(status)
        self.daemon.env["TASK_LIST_TASKS"] = os.environ["TASK_LIST_TASKS"]
        self.daemon.env["TASK_LIST_STATUS"] = os.environ["TASK_LIST_STATUS"]

    def _restore(self, saved) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def _launcher(self) -> Path:
        script = self.home / "stub_engine.py"
        script.write_text(STUB_ENGINE, encoding="utf-8")
        launcher = self.home / "bin" / "forgel"
        launcher.parent.mkdir(parents=True, exist_ok=True)
        launcher.write_text(
            '#!/bin/sh\nexec %s %s "$@"\n'
            % (shlex.quote(sys.executable), shlex.quote(str(script))),
            encoding="utf-8",
        )
        launcher.chmod(
            launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        )
        return launcher

    def open(self) -> interactive.InteractiveSession:
        self.screen = Screen(*self.size)
        self.session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            Session(self.home / "config" / "session.json"),
            self.screen,
            self.screen,
            terminal=Terminal(self.screen, self.screen, size=self.size),
        )
        self.addCleanup(self.end)
        self.session.paint()
        return self.session

    def end(self) -> None:
        self.session.join_state_reader()
        self.session.end_requests()
        self.session.stopped = True

    def type(self, text: str) -> None:
        for character in text:
            self.session.dispatch(Key("char", character))

    def press(self, name: str) -> None:
        self.session.dispatch(Key(name))

    def open_tasks(self) -> None:
        self.type("/tasks")
        self.press("enter")
        self.assertTrue(
            wait_for(
                lambda: self.session.composition.task_view is not None
                and not self.session.active
                and self.session.worker_thread is None
            ),
            self.drawn(),
        )
        self.wait_idle()

    def wait_idle(self) -> None:
        self.assertTrue(self.session.wait_for_idle(20), self.drawn())

    def drawn(self, height: int = None) -> str:
        height = height if height is not None else self.size[1]
        lines, _cursor = self.session.composition.frame(
            self.size[0],
            height,
            self.session.composer.text(),
            interactive.PROMPT,
            self.session.composer.caret(),
        )
        return "\n".join(lines)

    def task_view_text(self, room: int = 40) -> str:
        return "\n".join(
            self.session.composition.task_view_lines(self.size[0], room)
        )

    def calls(self) -> list:
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]


class StructuredListTest(ViewCase):
    """Work package 1: a compact colour-coded list with an active marker."""

    def test_the_list_shows_compact_entries_without_requirements(self) -> None:
        self.set_payloads(
            [
                task(
                    "t-1",
                    "running",
                    "build the parser",
                    release="0.10.0",
                    requirements="REQUIREMENTS-T-1 " + "detail " * 40,
                ),
                task(
                    "t-2",
                    "done",
                    "write the docs",
                    release="0.10.0",
                    requirements="REQUIREMENTS-T-2",
                ),
                task(
                    "t-3",
                    "ready",
                    "ship the release",
                    release="0.10.0",
                    requirements="REQUIREMENTS-T-3",
                ),
            ],
            {"ok": True, "release": {"version": "0.10.0", "state": "running"}},
        )
        self.open()
        self.open_tasks()
        shown = self.drawn()
        for name in ("t-1", "build the parser", "t-2", "write the docs", "t-3"):
            self.assertIn(name, shown)
        for status in ("running", "done", "ready"):
            self.assertIn(status, shown)
        self.assertNotIn("REQUIREMENTS", shown)
        # One compact entry per task.
        rows = shown.split("\n")
        for task_id in ("t-1", "t-2", "t-3"):
            matching = [row for row in rows if task_id in row]
            self.assertEqual(len(matching), 1, shown)
        active_row = [row for row in rows if "t-1" in row][0]
        self.assertIn(screen.TASK_ACTIVE_MARK, active_row)
        for other in ("t-2", "t-3"):
            row = [row for row in rows if other in row][0]
            self.assertNotIn(screen.TASK_ACTIVE_MARK, row)
        # The real terminal painting draws the same compact list.
        terminal_screen = self.screen.text()
        self.assertIn("build the parser", terminal_screen)
        self.assertNotIn("REQUIREMENTS", terminal_screen)

    def test_status_colours_are_consistent_and_distinct(self) -> None:
        entries = [
            {
                "name": task_id,
                "status": status,
                "state": status,
                "active": active,
                "document": None,
            }
            for task_id, status, active in (
                ("one", "running", True),
                ("two", "done", False),
                ("three", "ready", False),
                ("four", "failed", False),
                ("five", "paused", False),
            )
        ]
        comp = screen.Composition(labels(), markup.COLOUR)
        comp.set_task_view(
            {"mode": "list", "entries": entries, "index": 0, "empty": None}
        )
        first = comp.task_view_lines(80, 20)
        again = comp.task_view_lines(80, 20)
        self.assertEqual(first, again)
        codes = {}
        for row in first:
            plain = STYLE.sub("", row)
            for entry in entries:
                if entry["name"] in plain and entry["status"] in plain:
                    match = OPENS.match(row)
                    self.assertIsNotNone(match, row)
                    codes[entry["status"]] = match.group(1)
        self.assertEqual(set(codes), {"running", "done", "ready", "failed", "paused"})
        self.assertEqual(len(set(codes.values())), len(codes), codes)
        active_rows = [row for row in first if "one" in STYLE.sub("", row)]
        self.assertIn(screen.TASK_ACTIVE_MARK + " active", active_rows[0])

    def test_no_active_marker_appears_when_no_task_is_active(self) -> None:
        comp = screen.Composition(labels(), markup.COLOUR)
        comp.set_task_view(
            {
                "mode": "list",
                "entries": [
                    {
                        "name": "t-1 add a screen",
                        "status": "done",
                        "state": "done",
                        "active": False,
                        "document": None,
                    },
                    {
                        "name": "t-2 write docs",
                        "status": "ready",
                        "state": "ready",
                        "active": False,
                        "document": None,
                    },
                ],
                "index": 0,
                "empty": None,
            }
        )
        rows = comp.task_view_lines(80, 20)
        text = "\n".join(STYLE.sub("", row) for row in rows)
        self.assertNotIn(screen.TASK_ACTIVE_MARK, text)
        self.assertNotIn("active", text)

    def test_a_plain_surface_keeps_statuses_readable_without_colour(self) -> None:
        comp = screen.Composition(labels(), markup.MARKUP)
        comp.set_task_view(
            {
                "mode": "list",
                "entries": [
                    {
                        "name": "t-1 add a screen",
                        "status": "running",
                        "state": "running",
                        "active": True,
                        "document": None,
                    },
                    {
                        "name": "t-2 write docs",
                        "status": "done",
                        "state": "done",
                        "active": False,
                        "document": None,
                    },
                ],
                "index": 0,
                "empty": None,
            }
        )
        rows = comp.task_view_lines(80, 20)
        text = "\n".join(rows)
        self.assertNotIn("\x1b", text)
        self.assertIn("running", text)
        self.assertIn("done", text)
        self.assertIn(screen.TASK_ACTIVE_MARK, text)


class ListNavigationTest(ViewCase):
    """Work package 2: navigating and scrolling a long task list."""

    def test_every_task_is_reached_and_the_list_scrolls_compactly(self) -> None:
        self.size = (80, 12)
        tasks = [
            task(
                "t-%02d" % index,
                "done" if index % 2 else "ready",
                "task number %02d" % index,
                release="0.10.0",
                requirements="DOC-%02d" % index,
            )
            for index in range(1, 31)
        ]
        self.set_payloads(
            tasks,
            {"ok": True, "release": {"version": "0.10.0", "state": "running"}},
        )
        self.open()
        self.open_tasks()
        seen: set = set()
        first_window = self.drawn()
        self.assertNotIn("t-30", first_window)
        for index in range(1, 31):
            if "t-%02d" % index in first_window:
                seen.add(index)
        for _ in range(29):
            self.press("down")
            shown = self.drawn()
            for row in shown.split("\n"):
                for index in range(1, 31):
                    if "t-%02d" % index in row:
                        seen.add(index)
        final = self.drawn()
        self.assertIn("t-30", final)
        self.assertEqual(self.session.composition.task_view["index"], 29)
        for index in range(1, 31):
            self.assertIn(index, seen, "task %d was never reachable" % index)
        # Entries stay compact single rows holding no requirements document.
        for row in final.split("\n"):
            self.assertNotIn("DOC-", row)
        self.assertNotIn("DOC-01", final)

    def test_moving_up_keeps_the_current_entry_visible(self) -> None:
        self.size = (80, 12)
        tasks = [
            task("t-%02d" % index, "ready", "task %02d" % index, release="0.10.0")
            for index in range(1, 21)
        ]
        self.set_payloads(
            tasks,
            {"ok": True, "release": {"version": "0.10.0", "state": "running"}},
        )
        self.open()
        self.open_tasks()
        self.press("end")
        self.assertIn("t-20", self.drawn())
        self.press("up")
        self.assertIn("t-19", self.drawn())
        self.assertNotIn("t-20", self.drawn())


class TaskDetailTest(ViewCase):
    """Work package 3: an on-demand structured detail view."""

    def test_detail_opens_on_selection_and_closes_back_to_the_list(self) -> None:
        self.set_payloads(
            [
                task(
                    "t-1",
                    "running",
                    "build the parser",
                    release="0.10.0",
                    requirements="# Parser plan\n\nParse every record and wrap long lines.",
                ),
                task("t-2", "done", "write the docs", release="0.10.0"),
            ],
            {"ok": True, "release": {"version": "0.10.0", "state": "running"}},
        )
        self.open()
        self.open_tasks()
        list_view = self.drawn()
        self.assertNotIn("Parser plan", list_view)
        self.assertNotIn("requirements", list_view)
        self.assertEqual(self.session.composition.task_view["mode"], "list")

        self.press("enter")
        detail = self.drawn()
        self.assertEqual(self.session.composition.task_view["mode"], "detail")
        self.assertIn("name", detail)
        self.assertIn("status", detail)
        self.assertIn("requirements", detail)
        self.assertIn("t-1 build the parser", detail)
        self.assertIn("running", detail)
        self.assertIn("Parser plan", detail)
        self.assertIn("Parse every record", detail)
        self.assertNotIn("write the docs", detail)

        self.press("escape")
        back = self.drawn()
        self.assertEqual(self.session.composition.task_view["mode"], "list")
        self.assertNotIn("Parser plan", back)
        self.assertIn("t-1", back)
        self.assertIn("t-2", back)

        self.press("escape")
        self.assertIsNone(self.session.composition.task_view)
        self.open_tasks()
        self.assertEqual(self.session.composition.task_view["mode"], "list")
        self.assertNotIn("Parser plan", self.drawn())

    def test_a_document_wraps_to_the_available_width(self) -> None:
        long_line = " ".join("word%02d" % index for index in range(30))
        self.set_payloads(
            [
                task(
                    "t-1",
                    "running",
                    "build the parser",
                    release="0.10.0",
                    requirements="# Plan\n\n" + long_line,
                )
            ],
            {"ok": True, "release": {"version": "0.10.0", "state": "running"}},
        )
        self.open()
        self.open_tasks()
        self.press("enter")
        detail = self.drawn()
        for row in detail.split("\n"):
            self.assertLessEqual(screen.visible_width(row), self.size[0], row)
        self.assertIn("word29", detail)

    def test_a_task_without_a_document_states_it_explicitly(self) -> None:
        self.set_payloads(
            [task("t-1", "done", "write the docs", release="0.10.0")],
            {"ok": True, "release": {"version": "0.10.0", "state": "running"}},
        )
        self.open()
        self.open_tasks()
        self.press("enter")
        self.assertIn("no requirements document is available", self.drawn())

    def test_a_long_document_scrolls_to_its_end(self) -> None:
        self.size = (80, 20)
        document = "\n".join("document line %02d" % index for index in range(1, 61))
        self.set_payloads(
            [
                task(
                    "t-1",
                    "running",
                    "build the parser",
                    release="0.10.0",
                    requirements=document,
                )
            ],
            {"ok": True, "release": {"version": "0.10.0", "state": "running"}},
        )
        self.open()
        self.open_tasks()
        self.press("enter")
        start = self.drawn()
        self.assertIn("document line 01", start)
        self.assertNotIn("document line 60", start)
        for _ in range(80):
            self.press("down")
        end = self.drawn()
        self.assertIn("document line 60", end)
        at_end = self.session.composition.task_view["detail_scroll"]
        self.press("up")
        self.drawn()
        self.assertLess(
            self.session.composition.task_view["detail_scroll"], at_end
        )
        self.press("escape")
        self.assertEqual(self.session.composition.task_view["mode"], "list")
        self.assertNotIn("document line 60", self.drawn())


class ScopeTest(ViewCase):
    """Work package 4: current-release and project scope with empty states."""

    def test_only_the_current_releases_tasks_are_listed(self) -> None:
        self.set_payloads(
            [
                task("old-1", "done", "from the previous release", release="0.9.0"),
                task("now-1", "running", "current work", release="0.10.0"),
                task("now-2", "ready", "next work", release="0.10.0"),
            ],
            {"ok": True, "release": {"version": "0.10.0", "state": "running"}},
        )
        self.open()
        self.open_tasks()
        shown = self.drawn()
        self.assertIn("now-1", shown)
        self.assertIn("now-2", shown)
        self.assertNotIn("old-1", shown)
        self.assertNotIn("previous release", shown)

    def test_a_project_restricts_the_list_and_no_project_does_not(self) -> None:
        tasks = [
            task(
                "a-1",
                "running",
                "acme work",
                release="0.10.0",
                project={"id": "acme", "name": "acme"},
            ),
            task(
                "b-1",
                "ready",
                "beta work",
                release="0.10.0",
                project={"id": "beta", "name": "beta"},
            ),
        ]
        status = {"ok": True, "release": {"version": "0.10.0", "state": "running"}}
        self.set_payloads(tasks, status)
        self.open()
        self.session.project = "acme"
        self.open_tasks()
        shown = self.task_view_text()
        self.assertIn("a-1", shown)
        self.assertNotIn("b-1", shown)
        scoped = [call for call in self.calls() if call[:1] == ["tasks"]]
        self.assertTrue(any("--project" in call and "acme" in call for call in scoped))
        self.press("escape")
        self.session.project = None
        self.log.unlink(missing_ok=True)
        self.open_tasks()
        every = self.task_view_text()
        self.assertIn("a-1", every)
        self.assertIn("b-1", every)
        unscoped = [call for call in self.calls() if call[:1] == ["tasks"]]
        self.assertTrue(unscoped)
        for call in unscoped:
            self.assertNotIn("--project", call)

    def test_no_current_release_shows_an_explicit_empty_state(self) -> None:
        self.set_payloads(
            [task("t-1", "done", "an old task", release="0.9.0")],
            {"ok": True},
        )
        self.open()
        self.open_tasks()
        shown = self.drawn()
        self.assertIn("there is no current release", shown)
        self.assertNotIn("t-1", shown)

    def test_a_current_release_without_tasks_shows_an_explicit_empty_state(self) -> None:
        self.set_payloads(
            [],
            {"ok": True, "release": {"version": "0.10.0", "state": "running"}},
        )
        self.open()
        self.open_tasks()
        shown = self.drawn()
        self.assertIn("no tasks in the current release", shown)

    def test_a_project_with_no_matching_task_is_empty(self) -> None:
        self.set_payloads(
            [
                task(
                    "b-1",
                    "ready",
                    "beta work",
                    release="0.10.0",
                    project={"id": "beta", "name": "beta"},
                )
            ],
            {"ok": True, "release": {"version": "0.10.0", "state": "running"}},
        )
        self.open()
        self.session.project = "acme"
        self.open_tasks()
        shown = self.task_view_text()
        self.assertIn("no tasks in the current release", shown)
        self.assertNotIn("beta work", shown)


if __name__ == "__main__":
    unittest.main()
