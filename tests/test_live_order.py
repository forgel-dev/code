"""Live work activity is shown in the order it actually happened.

While one answer runs, task changes, tool activity and release-stage changes
arrive together: the live work view lists them in occurrence order, the
release-stage change after the entries that preceded it, and every entry that
was already shown keeps its place as later entries arrive. When the work
settles, the resting section may summarise the current state without the
entries that led to it changing order.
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
from tests.fake_daemon import close_session, start_daemon  # noqa: E402

ACTIVITY_MARKER = screen.ACTIVITY_MARKER
ACTION_MARKER = screen.ACTION_MARKER

STUB_ENGINE = textwrap.dedent(
    """\
    import json
    import os
    import sys
    import time

    argv = sys.argv[1:]
    command = argv[0] if argv else ""
    STATE = os.environ["LIVE_ORDER_STATE"]
    PROJECT = os.environ.get("LIVE_ORDER_PROJECT") or ""


    def emit(payload):
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + chr(10))
        sys.stdout.flush()


    def read_state():
        try:
            with open(STATE, encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return {}


    def publish(value):
        temporary = STATE + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(value, handle)
        os.replace(temporary, STATE)


    if command == "version":
        emit({"ok": True, "kind": "version", "text": "0.5.0", "version": "0.5.0"})
    elif command == "project-for":
        emit({"ok": True, "kind": "project_for", "text": "folder",
              "folder": argv[1] if len(argv) > 1 else "",
              "project": {"id": PROJECT, "name": PROJECT} if PROJECT else None})
    elif command == "active":
        emit({"ok": True, "text": "active", "project": None})
    elif command == "projects":
        emit({"ok": True, "kind": "projects", "text": "", "projects": []})
    elif command == "session":
        emit({"ok": True, "kind": "session", "text": "session",
              "session": "local", "project": None, "questions": []})
    elif command == "tasks":
        emit({"ok": True, "tasks": read_state().get("tasks") or []})
    elif command == "status":
        state = read_state()
        release = {"version": "0.10.0", "state": "running"}
        if state.get("stage"):
            release["stage"] = state["stage"]
        emit({"ok": True, "release": release})
    elif command == "say":
        for step in read_state().get("say") or []:
            if "sleep" in step:
                time.sleep(float(step["sleep"]))
            elif "publish" in step:
                publish(step["publish"])
            elif "action" in step:
                emit(dict(step["action"]))
            elif "text" in step:
                emit({"kind": "text", "text": step["text"], "project": PROJECT})
            elif "final" in step:
                emit(dict(step["final"]))
                raise SystemExit(0)
        emit({"ok": True, "reply": "done"})
    else:
        emit({"ok": True})
    """
)


def _write_engine(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "order_stub.py"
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


def wait_for(predicate, timeout: float = 30.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class OrderCase(unittest.TestCase):
    """A terminal session on an active project whose work the test drives."""

    size = (110, 40)
    project = "acme"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.engine_path = _write_engine(self.home / "bin")
        self.state_file = self.home / "state.json"
        self.store = Session(self.home / "session" / "session.json")
        saved = dict(os.environ)
        self.addCleanup(self.restore, saved)
        os.environ.clear()
        self.daemon = start_daemon(self, self.home / "engine-home")
        os.environ.update(
            {
                "NO_COLOR": "1",
                "FORGEL_CODE_HOME": str(self.home / "session"),
                "FORGEL_HOME": str(self.daemon.home),
                "LIVE_ORDER_STATE": str(self.state_file),
                "LIVE_ORDER_PROJECT": self.project or "",
            }
        )
        self.daemon.env = dict(os.environ)
        self.set_state(self.state([], ""))

    def restore(self, saved: dict) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def set_state(self, value) -> None:
        temporary = self.state_file.with_name("state.json.tmp")
        temporary.write_text(json.dumps(value), encoding="utf-8")
        os.replace(temporary, self.state_file)

    def state(self, tasks, stage="", say=None) -> dict:
        return {
            "tasks": list(tasks),
            "stage": stage,
            "say": list(say or []),
        }

    def open(self, tasks, stage="audit") -> None:
        self.set_state(self.state(tasks, stage))
        self.screen = Screen(*self.size)
        self.session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            self.store,
            self.screen,
            self.screen,
            terminal=Terminal(self.screen, self.screen, size=self.size),
            place=str(self.home),
        )
        self.addCleanup(close_session, self.session)
        self.session.resolve_active_project()
        self.session.refresh()
        self.session.paint()

    def rows(self) -> list:
        return [row.rstrip() for row in self.screen.text().split("\n")]

    def shown(self) -> str:
        return self.screen.text()

    def wait_for_row(self, row: str, timeout: float = 30.0) -> None:
        self.assertTrue(
            wait_for(lambda: row in self.shown(), timeout=timeout),
            "the entry never appeared: %s\nThe screen showed:\n%s"
            % (row, self.shown()),
        )

    def finish(self) -> None:
        self.assertTrue(
            self.session.wait_for_idle(40.0),
            "the request never ended:\n%s" % self.shown(),
        )

    @staticmethod
    def row_index(rows: list, fragment: str) -> int:
        for index, row in enumerate(rows):
            if fragment in row:
                return index
        raise AssertionError("no row holds %r:\n%s" % (fragment, "\n".join(rows)))

    def assert_in_order(self, *entries: str) -> None:
        shown = self.shown()
        positions = []
        for entry in entries:
            self.assertIn(entry, shown, shown)
            self.assertEqual(
                shown.count(entry), 1, "the entry was shown more than once: %s" % entry
            )
            positions.append(shown.index(entry))
        self.assertEqual(positions, sorted(positions), shown)


class LiveOrderTest(OrderCase):
    """Task changes, tool activity and stage changes in one answer."""

    def baseline(self):
        return [
            {"id": "t-1", "state": "running", "title": "open the entry point"},
            {"id": "t-2", "state": "ready", "title": "record the decision"},
        ]

    def test_task_change_tool_activity_and_stage_change_keep_their_order(self) -> None:
        task_change = "%s task t-1 open the entry point: running → done" % (
            ACTIVITY_MARKER
        )
        tool_activity = ACTION_MARKER
        stage_change = "%s release stage: finalize" % ACTIVITY_MARKER
        self.open(self.baseline())
        self.set_state(
            self.state(
                self.baseline(),
                "audit",
                say=[
                    {
                        "publish": {
                            "tasks": [
                                {
                                    "id": "t-1",
                                    "state": "done",
                                    "title": "open the entry point",
                                },
                                {
                                    "id": "t-2",
                                    "state": "running",
                                    "title": "record the decision",
                                },
                            ],
                            "stage": "audit",
                        }
                    },
                    {"sleep": 0.9},
                    {
                        "action": {
                            "kind": "action",
                            "id": "call-1",
                            "tool": "read_file",
                            "target": "src/app.py",
                            "state": "started",
                        }
                    },
                    {"sleep": 0.3},
                    {
                        "action": {
                            "kind": "action",
                            "id": "call-1",
                            "tool": "read_file",
                            "target": "src/app.py",
                            "state": "done",
                        }
                    },
                    {"sleep": 0.9},
                    {
                        "publish": {
                            "tasks": [
                                {
                                    "id": "t-1",
                                    "state": "done",
                                    "title": "open the entry point",
                                },
                                {
                                    "id": "t-2",
                                    "state": "done",
                                    "title": "record the decision",
                                },
                            ],
                            "stage": "finalize",
                        }
                    },
                    {"sleep": 0.9},
                    {"text": "The work moves on."},
                    {"final": {"ok": True}},
                ],
            )
        )
        self.session.submit("move the work")
        self.finish()
        self.assert_in_order(task_change, tool_activity, stage_change)
        tool_rows = [
            row for row in self.rows() if row.startswith(ACTION_MARKER)
        ]
        self.assertTrue(
            any("read_file" in row and "src/app.py" in row for row in tool_rows),
            "\n".join(self.rows()),
        )

    def test_a_tool_activity_that_arrives_first_stays_first(self) -> None:
        task_change = "%s task t-1 open the entry point: running → done" % (
            ACTIVITY_MARKER
        )
        stage_change = (
            "%s release stage: finalize · release 0.10.0" % ACTIVITY_MARKER
        )
        self.open(self.baseline())
        self.set_state(
            self.state(
                self.baseline(),
                "audit",
                say=[
                    {
                        "action": {
                            "kind": "action",
                            "id": "call-1",
                            "tool": "read_file",
                            "target": "src/app.py",
                            "state": "started",
                        }
                    },
                    {"sleep": 0.9},
                    {
                        "publish": {
                            "tasks": [
                                {
                                    "id": "t-1",
                                    "state": "done",
                                    "title": "open the entry point",
                                },
                                {
                                    "id": "t-2",
                                    "state": "running",
                                    "title": "record the decision",
                                },
                            ],
                            "stage": "audit",
                        }
                    },
                    {"sleep": 0.9},
                    {
                        "action": {
                            "kind": "action",
                            "id": "call-1",
                            "tool": "read_file",
                            "target": "src/app.py",
                            "state": "done",
                        }
                    },
                    {"sleep": 0.6},
                    {
                        "publish": {
                            "tasks": [
                                {
                                    "id": "t-1",
                                    "state": "done",
                                    "title": "open the entry point",
                                },
                                {
                                    "id": "t-2",
                                    "state": "done",
                                    "title": "record the decision",
                                },
                            ],
                            "stage": "finalize",
                        }
                    },
                    {"sleep": 0.9},
                    {"text": "The work moves on."},
                    {"final": {"ok": True}},
                ],
            )
        )
        self.session.submit("move the work")
        # While the action is still running its entry stands on the screen
        # reading as running; the later entries never wait behind it.
        self.assertTrue(
            wait_for(
                lambda: "read_file src/app.py  running" in self.shown()
                and task_change in self.shown()
            ),
            "the running action or the later entry never appeared:\n%s"
            % self.shown(),
        )
        self.finish()
        shown = self.shown()
        action_rows = [
            row
            for row in self.rows()
            if row.startswith(ACTION_MARKER + " read_file src/app.py")
        ]
        self.assertEqual(len(action_rows), 1, shown)
        self.assertTrue(action_rows[0].endswith("done"), shown)
        # Each entry settled in the order the work reported it: the task change
        # came before the action's outcome, which came before the stage change.
        self.assertIn(task_change, shown)
        self.assertIn(stage_change, shown)
        self.assertLess(shown.index(task_change), shown.index(action_rows[0]))
        self.assertLess(shown.index(action_rows[0]), shown.index(stage_change))

    def test_shown_entries_keep_their_place_as_later_entries_arrive(self) -> None:
        task_change = "%s task t-1 open the entry point: running → done" % (
            ACTIVITY_MARKER
        )
        second_change = "%s task t-2 record the decision: running → done" % (
            ACTIVITY_MARKER
        )
        stage_change = (
            "%s release stage: finalize · release 0.10.0" % ACTIVITY_MARKER
        )
        self.open(self.baseline())
        self.set_state(
            self.state(
                self.baseline(),
                "audit",
                say=[
                    {
                        "publish": {
                            "tasks": [
                                {
                                    "id": "t-1",
                                    "state": "done",
                                    "title": "open the entry point",
                                },
                                {
                                    "id": "t-2",
                                    "state": "running",
                                    "title": "record the decision",
                                },
                            ],
                            "stage": "audit",
                        }
                    },
                    {"sleep": 1.0},
                    {
                        "action": {
                            "kind": "action",
                            "id": "call-1",
                            "tool": "read_file",
                            "target": "src/app.py",
                            "state": "started",
                        }
                    },
                    {"sleep": 0.3},
                    {
                        "action": {
                            "kind": "action",
                            "id": "call-1",
                            "tool": "read_file",
                            "target": "src/app.py",
                            "state": "done",
                        }
                    },
                    {"sleep": 0.9},
                    {
                        "publish": {
                            "tasks": [
                                {
                                    "id": "t-1",
                                    "state": "done",
                                    "title": "open the entry point",
                                },
                                {
                                    "id": "t-2",
                                    "state": "done",
                                    "title": "record the decision",
                                },
                            ],
                            "stage": "finalize",
                        }
                    },
                    {"sleep": 0.9},
                    {"text": "The work moves on."},
                    {"final": {"ok": True}},
                ],
            )
        )
        self.session.submit("move the work")
        self.wait_for_row(task_change)
        rows_before = self.rows()
        place = rows_before.index(task_change)
        # The rows above the shown entry are the earlier journal: they stay as
        # they are while later entries arrive below them.
        prefix = rows_before[: place + 1]
        self.finish()
        rows_after = self.rows()
        self.assertEqual(rows_after[: len(prefix)], prefix)
        after = self.shown()
        # The entry already shown keeps its position: the entries that arrive
        # later come after it, and it is not shown again or moved.
        self.assertEqual(after.count(task_change), 1, after)
        self.assertEqual(rows_after.index(task_change), place)
        action = self.row_index(rows_after, ACTION_MARKER + " read_file")
        later = rows_after.index(second_change)
        stage = rows_after.index(stage_change)
        self.assertLess(place, action, "\n".join(rows_after))
        self.assertLess(action, later, "\n".join(rows_after))
        self.assertLess(later, stage, "\n".join(rows_after))

    def test_the_resting_section_summarises_without_reordering_the_entries(self) -> None:
        task_change = "%s task t-1 open the entry point: running → done" % (
            ACTIVITY_MARKER
        )
        stage_change = "%s release stage: finalize" % ACTIVITY_MARKER
        self.open(self.baseline())
        self.set_state(
            self.state(
                self.baseline(),
                "audit",
                say=[
                    {
                        "publish": {
                            "tasks": [
                                {
                                    "id": "t-1",
                                    "state": "done",
                                    "title": "open the entry point",
                                },
                                {
                                    "id": "t-2",
                                    "state": "running",
                                    "title": "record the decision",
                                },
                            ],
                            "stage": "audit",
                        }
                    },
                    {"sleep": 0.9},
                    {
                        "action": {
                            "kind": "action",
                            "id": "call-1",
                            "tool": "read_file",
                            "target": "src/app.py",
                            "state": "started",
                        }
                    },
                    {
                        "action": {
                            "kind": "action",
                            "id": "call-1",
                            "tool": "read_file",
                            "target": "src/app.py",
                            "state": "done",
                        }
                    },
                    {"sleep": 0.9},
                    {
                        "publish": {
                            "tasks": [
                                {
                                    "id": "t-1",
                                    "state": "done",
                                    "title": "open the entry point",
                                },
                                {
                                    "id": "t-2",
                                    "state": "done",
                                    "title": "record the decision",
                                },
                            ],
                            "stage": "finalize",
                        }
                    },
                    {"sleep": 0.9},
                    {"text": "The work moves on."},
                    {"final": {"ok": True}},
                ],
            )
        )
        self.session.submit("move the work")
        self.finish()
        self.assert_in_order(task_change, ACTION_MARKER, stage_change)
        section = "\n".join(self.session.section)
        self.assertIn("completed 2, last: t-2 record the decision", section)
        self.assertIn("release stage: finalize", section)


class Screen(io.StringIO):
    """Output that is a terminal: what is written is drawn on its display."""

    def __init__(self, columns: int = 110, lines: int = 40) -> None:
        super().__init__()
        self.display = Display(columns, lines)

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.display.write(text)
        return len(text)

    def text(self) -> str:
        return self.display.text()


if __name__ == "__main__":
    unittest.main()
