"""Concrete work actions, release history and page-sized diffs in the main area.

The live work feed reports each concrete action with its target, role, stage,
state and result; a running action changes in place, progress updates it, a
retry names the action it repeats and a quiet report adds nothing.  The recent
history reported for work already under way is shown in order together with its
current stage, scoped to the session's project.  A code change is drawn as a
diff bounded by one visible page of the main area, marked when shortened, and
the rest is reachable on request without the work being run again.
"""

from __future__ import annotations

import io
import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
import sys  # noqa: E402

sys.path.insert(0, str(ROOT))

from forgel_code import interactive, screen, stream  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from forgel_code.terminal import Terminal  # noqa: E402
from tests.display import Display  # noqa: E402
from tests.fake_daemon import close_session, start_daemon  # noqa: E402


def wait_for(predicate, timeout: float = 15.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def state_handler(state):
    def handler(request) -> bool:
        name = request.name
        params = request.params
        if name == "project-for":
            request.result({"ok": True, "project": state.get("project")})
            return True
        if name == "projects":
            request.result(
                {
                    "ok": True,
                    "projects": state.get("projects") or [],
                    "text": state.get("projects_text") or "",
                }
            )
            return True
        if name == "tasks":
            work = state.get("work") or {}
            key = str(params.get("project") or state.get("project") or "")
            tasks = work.get(key, []) if work else state.get("tasks") or []
            request.result({"ok": True, "tasks": list(tasks)})
            return True
        if name == "status":
            request.result(
                {
                    "ok": True,
                    "release": state.get("release")
                    or {"version": "0.9.0", "state": "running"},
                }
            )
            return True
        if name == "session":
            request.result(
                {
                    "ok": True,
                    "project": state.get("project"),
                    "questions": [],
                }
            )
            return True
        if name == "say":
            for step in list(state.get("say") or []):
                if "sleep" in step:
                    time.sleep(float(step["sleep"]))
                elif "text" in step:
                    request.output(
                        {
                            "kind": "text",
                            "text": step["text"],
                            "project": state.get("project") or "",
                        }
                    )
                elif "action" in step:
                    request.output(dict(step["action"]))
                elif "final" in step:
                    request.result(dict(step["final"]))
                    return True
            request.result({"ok": True, "reply": ""})
            return True
        request.result({"ok": True})
        return True

    return handler


class Screen(io.StringIO):
    """Output that is a terminal: what is written is drawn on its display."""

    def __init__(self, columns: int = 96, lines: int = 34) -> None:
        super().__init__()
        self.display = Display(columns, lines)

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.display.write(text)
        return len(text)

    def text(self) -> str:
        return self.display.text()


class FeedCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.previous = dict(os.environ)
        self.addCleanup(self.restore)

    def restore(self) -> None:
        os.environ.clear()
        os.environ.update(self.previous)

    def start(self, state, project=None, drawn: bool = False, size=(96, 34)):
        self.daemon = start_daemon(
            self, self.home / "engine-home", handler=state_handler(state)
        )
        os.environ.clear()
        os.environ.update(self.previous)
        os.environ.update(
            {
                "NO_COLOR": "1",
                "FORGEL_HOME": str(self.daemon.home),
                "FORGEL_CODE_HOME": str(self.home / "session"),
                "FORGEL_CODE_NO_DAEMON": "1",
            }
        )
        if drawn:
            self.screen = Screen(*size)
            self.out = self.screen
            inp = self.screen
            terminal = Terminal(self.screen, self.screen, size=size)
        else:
            self.out = io.StringIO()
            inp = io.StringIO("")
            terminal = None
        session = interactive.InteractiveSession(
            Engine("forgel"),
            Session(self.home / "session" / "session.json"),
            self.out,
            inp,
            terminal=terminal,
        )
        self.addCleanup(close_session, session)
        if project is not None:
            session.project = project
            session.origin = interactive.SELECTION
        return session

    def dialog(self, session) -> str:
        return "\n".join(session.composition.conversation(160))

    def actions(self, session) -> list:
        """The action entries as whole entries: the row and its attribution."""
        return self.entries(self.dialog(session).splitlines())

    def drawn(self) -> str:
        """What the terminal shows: the journal, the scrollback and the live part."""
        return self.screen.text()

    def drawn_actions(self) -> list:
        """The action entries the terminal actually shows, grouped."""
        rows = [row.rstrip() for row in self.drawn().splitlines()]
        return self.entries(rows)

    def entries(self, lines: list) -> list:
        entries: list = []
        index = 0
        while index < len(lines):
            line = lines[index]
            index += 1
            if not line.startswith(screen.ACTION_MARKER):
                continue
            entry = [line]
            while index < len(lines) and lines[index].startswith("    "):
                entry.append(lines[index])
                index += 1
            entries.append("\n".join(entry))
        return entries

    def drain_until(self, session, predicate, description: str) -> None:
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            session.drain_work_feed()
            if predicate():
                return
            time.sleep(0.02)
        self.fail(
            "%s\nThe dialog said:\n%s" % (description, self.dialog(session))
        )


class ConcreteActionTest(FeedCase):
    def test_a_running_action_updates_in_place_with_progress_and_a_retry(
        self,
    ) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        shared = {
            "project": "acme",
            "release": "0.9.0",
            "task": "t-1",
            "stage": "developer",
            "work": "task",
            "actor": "coder",
            "action": "edit",
            "target": "src/app.py",
        }
        self.daemon.push_event("activity", id="a-1", state="running", **shared)
        self.drain_until(
            session,
            lambda: any("src/app.py" in line for line in self.actions(session)),
            "the running action never appeared",
        )
        running = self.actions(session)
        self.assertEqual(len(running), 1, running)
        for fragment in ("coder", "edit", "src/app.py", "developer", "0.9.0", "t-1", "running"):
            self.assertIn(fragment, running[0])
        # The entry keeps the compact row every action is parsed from: the
        # name right after the bullet, its target, and the state as the final
        # word after two or more spaces.
        match = re.match(
            r"^\s*•\s*(?P<tool>\S+)\s+(?P<target>.*?)\s{2,}"
            r"(?P<state>running|completed|done|failed)\s*$",
            running[0].splitlines()[0],
        )
        self.assertIsNotNone(match, running[0])
        self.assertEqual(match.group("tool"), "edit")
        self.assertEqual(match.group("target"), "src/app.py")
        self.assertEqual(match.group("state"), "running")

        # On-going progress updates the same running entry, never a new one.
        self.daemon.push_event(
            "activity_progress", id="a-1", state="running", elapsed=2.0, **shared
        )
        self.drain_until(
            session,
            lambda: "2.0s" in self.actions(session)[0],
            "the progress never reached the running entry",
        )
        self.assertEqual(len(self.actions(session)), 1)

        # The final report settles the same entry in place.
        self.daemon.push_event("activity", id="a-1", state="completed", **shared)
        self.drain_until(
            session,
            lambda: "done" in self.actions(session)[0]
            and "running" not in self.actions(session)[0],
            "the action never settled",
        )
        settled = self.actions(session)
        self.assertEqual(len(settled), 1, settled)
        self.assertIn("src/app.py", settled[0])

        # A retried action is its own entry naming the action it repeats.
        self.daemon.push_event(
            "activity",
            id="a-2",
            state="running",
            retry_of="a-1",
            **shared,
        )
        self.drain_until(
            session,
            lambda: any("retry of" in line for line in self.actions(session)),
            "the retry never appeared",
        )
        retry = [
            line for line in self.actions(session) if "retry of" in line
        ][0]
        # The retry names the repeated action by the action and target the
        # owner has already seen, never by its identifier.
        for fragment in ("edit src/app.py", "coder", "retry of edit src/app.py"):
            self.assertIn(fragment, retry)
        self.assertNotIn("a-1", retry)
        self.daemon.push_event(
            "activity",
            id="a-2",
            state="failed",
            detail="the file is locked",
            **shared,
        )
        self.drain_until(
            session,
            lambda: "failed" in self.actions(session)[-1]
            and "the file is locked" in self.actions(session)[-1],
            "the failed retry never settled",
        )
        self.assertEqual(len(self.actions(session)), 2)
        failed_entry = self.actions(session)[-1]
        self.assertIn("failed", failed_entry)
        # The entry's own row names the action and its target and ends with the
        # outcome; the failure reason and the reporting stage stand beneath it.
        failed_head = failed_entry.splitlines()[0]
        match = re.match(
            r"^\s*•\s*(?P<tool>\S+)\s+(?P<target>.*?)\s{2,}"
            r"(?P<state>running|completed|done|failed)\s*$",
            failed_head,
        )
        self.assertIsNotNone(match, failed_entry)
        self.assertEqual(match.group("tool"), "edit")
        self.assertEqual(match.group("state"), "failed")
        self.assertIn("src/app.py", match.group("target"))
        self.assertNotIn("the file is locked", failed_head)
        self.assertTrue(failed_head.endswith("failed"))
        beneath = failed_entry.splitlines()[1:]
        self.assertTrue(
            any("the file is locked" in row for row in beneath), failed_entry
        )
        self.assertTrue(
            any("stage developer" in row for row in beneath), failed_entry
        )

    def test_a_retry_whose_finish_repeats_retry_of_settles_once(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(110, 40))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        shared = {
            "project": "acme",
            "release": "0.9.0",
            "task": "t-1",
            "stage": "developer",
            "work": "task",
            "actor": "coder",
            "action": "edit",
            "target": "src/app.py",
        }
        self.daemon.push_event("activity", id="a-1", state="running", **shared)
        self.drain_until(
            session,
            lambda: any(
                "src/app.py" in entry.splitlines()[0]
                and entry.splitlines()[0].endswith("running")
                for entry in self.drawn_actions()
            ),
            "the first action never reached the drawn screen",
        )
        self.daemon.push_event(
            "activity",
            id="a-1",
            state="failed",
            detail="the file is locked",
            **shared,
        )
        self.drain_until(
            session,
            lambda: any(
                "src/app.py" in entry.splitlines()[0]
                and entry.splitlines()[0].endswith("failed")
                for entry in self.drawn_actions()
            ),
            "the first action never failed",
        )
        # The engine reports a retry under its own identifier and keeps the
        # identifier of the action it repeats on every report of that retry.
        self.daemon.push_event(
            "activity", id="a-2", state="running", retry_of="a-1", **shared
        )
        self.drain_until(
            session,
            lambda: any(
                "retry of" in entry for entry in self.drawn_actions()
            ),
            "the retry never reached the drawn screen",
        )
        running = [
            entry
            for entry in self.drawn_actions()
            if "retry of" in entry
        ]
        self.assertEqual(len(running), 1, self.drawn())
        self.assertIn("retry of edit src/app.py", running[0])
        self.assertNotIn("a-1", running[0])
        self.assertTrue(running[0].splitlines()[0].endswith("running"), running[0])
        # The retry's own finish carries retry_of again; it settles the one
        # entry the retry already has instead of opening a second one.
        self.daemon.push_event(
            "activity",
            id="a-2",
            state="completed",
            result="the edit landed",
            retry_of="a-1",
            **shared,
        )
        self.drain_until(
            session,
            lambda: any(
                "retry of" in entry
                and entry.splitlines()[0].endswith("done")
                for entry in self.drawn_actions()
            ),
            "the retry never settled on the drawn screen",
        )
        entries = [
            entry for entry in self.drawn_actions() if "src/app.py" in entry
        ]
        self.assertEqual(len(entries), 2, self.drawn())
        self.assertTrue(entries[0].splitlines()[0].endswith("failed"), entries[0])
        retried = entries[1]
        self.assertTrue(retried.splitlines()[0].endswith("done"), retried)
        self.assertIn("retry of edit src/app.py", retried)
        self.assertIn("the edit landed", retried)
        self.assertNotIn("a-1", retried)
        self.assertNotIn("a-2", retried)
        self.assertNotIn("running", retried)
        self.assertNotIn("not completed", "\n".join(entries))

    def test_quiet_reports_add_nothing_and_project_scope_holds(self) -> None:
        state = {
            "project": "acme",
            "projects": [
                {"id": "acme", "name": "acme"},
                {"id": "beta", "name": "beta"},
            ],
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        before = self.dialog(session)
        self.daemon.push_event("idle", project="acme")
        self.daemon.push_event(
            "activity",
            id="o-1",
            state="completed",
            project="beta",
            actor="coder",
            action="edit",
            target="beta.py",
        )
        for _ in range(20):
            session.drain_work_feed()
            time.sleep(0.02)
        self.assertEqual(self.actions(session), [])
        self.assertEqual(self.dialog(session), before)

    def test_with_no_project_each_action_names_its_project(self) -> None:
        state = {
            "project": None,
            "projects": [
                {"id": "acme", "name": "acme"},
                {"id": "beta", "name": "beta"},
            ],
            "work": {
                "acme": [
                    {"id": "a-1", "state": "running", "title": "acme work"}
                ],
                "beta": [
                    {"id": "b-1", "state": "running", "title": "beta work"}
                ],
            },
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project=None)
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: a-1 acme work" in row for row in session.section),
            "the unfiltered work never arrived",
        )
        self.daemon.push_event(
            "activity",
            id="a-1",
            state="completed",
            project="acme",
            actor="coder",
            action="edit",
            target="acme.py",
        )
        self.daemon.push_event(
            "activity",
            id="b-1",
            state="completed",
            project="beta",
            actor="coder",
            action="edit",
            target="beta.py",
        )
        self.drain_until(
            session,
            lambda: len(self.actions(session)) == 2,
            "both projects' actions never appeared",
        )
        rows = "\n".join(self.actions(session))
        self.assertIn("[acme]", rows)
        self.assertIn("acme.py", rows)
        self.assertIn("[beta]", rows)
        self.assertIn("beta.py", rows)

    def test_release_stage_entries_name_their_project_and_respect_scope(
        self,
    ) -> None:
        state = {
            "project": None,
            "projects": [
                {"id": "acme", "name": "acme"},
                {"id": "beta", "name": "beta"},
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project=None)
        session.apply_feed_snapshot(
            {
                "project": "acme",
                "tasks": [],
                "release": {"version": "0.9.0", "state": "running"},
                "release_stage": "audit",
            }
        )
        session.apply_feed_snapshot(
            {
                "project": "beta",
                "tasks": [],
                "release": {"version": "1.0.0", "state": "running"},
                "release_stage": "planning",
            }
        )
        self.assertTrue(
            session.apply_feed_event(
                {
                    "event": "progress",
                    "project": "beta",
                    "work": "release",
                    "release": "1.0.0",
                    "release_stage": "audit",
                }
            )
        )
        dialog = self.dialog(session)
        self.assertIn("release stage: audit · release 1.0.0", dialog)
        self.assertIn("project beta", dialog)

        # A session on a project shows none of another project's stage entry.
        scoped = self.start(state, project="acme")
        self.assertFalse(
            scoped.apply_feed_event(
                {
                    "event": "progress",
                    "project": "beta",
                    "work": "release",
                    "release": "1.0.0",
                    "release_stage": "audit",
                }
            )
        )
        self.assertNotIn("beta", self.dialog(scoped))


class RepeatedActionTest(FeedCase):
    def test_reports_without_an_id_update_one_entry_without_new_output(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        shared = {
            "project": "acme",
            "actor": "coder",
            "action": "read_file",
            "target": "src/app.py",
        }
        self.daemon.push_event("activity", state="running", **shared)
        self.drain_until(
            session,
            lambda: len(self.actions(session)) == 1,
            "the running action never appeared",
        )
        self.daemon.push_event(
            "activity_progress", state="running", elapsed=2.0, **shared
        )
        self.drain_until(
            session,
            lambda: "2.0s" in self.actions(session)[0],
            "the progress never updated the running entry",
        )
        self.assertEqual(len(self.actions(session)), 1)
        # A repeated report that says what the entry already says adds neither
        # an entry nor output.
        before = self.dialog(session)
        for _ in range(5):
            self.daemon.push_event("activity", state="running", **shared)
            self.daemon.push_event(
                "activity_progress", state="running", elapsed=2.0, **shared
            )
        for _ in range(20):
            session.drain_work_feed()
            time.sleep(0.02)
        self.assertEqual(len(self.actions(session)), 1)
        self.assertEqual(self.dialog(session), before)


class ReleaseRowTest(FeedCase):
    def test_the_release_row_names_the_stage_and_follows_it(self) -> None:
        state = {
            "project": "acme",
            "tasks": [],
            "release": {"version": "0.9.0", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.refresh()
        self.assertIn("release: 0.9.0 audit", session.state_journal)
        session.release_stage = "finalize"
        session.follow_release_row()
        self.assertIn("release: 0.9.0 finalize", session.state_journal)


class ReportedHistoryTest(FeedCase):
    def test_reported_history_is_shown_in_order_without_a_replayed_stage(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "finalize"},
        }
        session = self.start(state, project="acme")
        snapshot = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running"},
            "stage": "running",
            "release_stage": "finalize",
            "history": [
                {
                    "event": "progress",
                    "work": "release",
                    "release": "0.9.0",
                    "stage": "audit",
                    "text": "release stage: audit",
                },
                {
                    "event": "progress",
                    "work": "task",
                    "release": "0.9.0",
                    "task": "t-1",
                    "title": "open the entry point",
                    "stage": "done",
                    "text": "task t-1 open the entry point: running → done",
                },
                {
                    "event": "activity",
                    "id": "h-1",
                    "actor": "coder",
                    "action": "read_file",
                    "target": "src/app.py",
                    "state": "completed",
                    "stage": "developer",
                    "release": "0.9.0",
                    "task": "t-1",
                },
            ],
        }
        self.assertTrue(session.apply_feed_snapshot(snapshot))
        dialog = self.dialog(session)
        ordered = [
            "release stage: audit",
            "task t-1 open the entry point: running → done",
            "read_file src/app.py",
        ]
        positions = [dialog.index(item) for item in ordered]
        self.assertEqual(positions, sorted(positions), dialog)
        self.assertIn("0.9.0", dialog)
        self.assertIn("coder", dialog)
        self.assertIn("stage developer", dialog)
        # The current stage is the starting point of the work already under
        # way: it is stated once, in the working-state section, and never
        # replayed as a transition entry of the history.
        self.assertIn("release stage: finalize", "\n".join(session.section))
        self.assertNotIn(
            "%s release stage: finalize" % screen.ACTIVITY_MARKER, dialog
        )

        # The same snapshot again writes none of it a second time.
        before = self.dialog(session)
        session.apply_feed_snapshot(snapshot)
        self.assertEqual(self.dialog(session), before)

    def test_recent_history_and_current_stage_are_shown_once_in_order(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        snapshot = {
            "project": "acme",
            "tasks": state["tasks"],
            "release": {"version": "0.9.0", "state": "running"},
            "stage": "running",
            "release_stage": "audit",
            "history": [
                {
                    "event": "progress",
                    "work": "release",
                    "release": "0.9.0",
                    "stage": "planning",
                    "text": "release stage: planning",
                },
                {
                    "event": "progress",
                    "work": "task",
                    "release": "0.9.0",
                    "task": "t-1",
                    "title": "open the entry point",
                    "stage": "coding",
                    "text": "task t-1 open the entry point: coding",
                },
            ],
        }
        # Joining work already under way starts from its reported history.
        self.assertTrue(session.apply_feed_snapshot(snapshot))
        dialog = self.dialog(session)
        ordered = [
            "release stage: planning",
            "task t-1 open the entry point: coding",
        ]
        positions = [dialog.index(item) for item in ordered]
        self.assertEqual(positions, sorted(positions), dialog)
        # The current stage is the starting point stated once in the
        # working-state section, never replayed as a history entry.
        self.assertIn("release stage: audit", "\n".join(session.section))
        self.assertNotIn(
            "%s release stage: audit" % screen.ACTIVITY_MARKER, dialog
        )
        # Another project's work stays out of this session's history.
        self.assertFalse(
            session.apply_feed_event(
                {
                    "event": "progress",
                    "project": "other",
                    "work": "release",
                    "release": "1.0.0",
                    "release_stage": "audit",
                    "stage": "audit",
                    "text": "release stage: audit",
                }
            )
        )
        # Every later stage appears after the starting history, as it happens.
        self.assertTrue(
            session.apply_feed_event(
                {
                    "event": "progress",
                    "project": "acme",
                    "work": "release",
                    "release": "0.9.0",
                    "release_stage": "finalize",
                    "stage": "finalize",
                    "text": "release stage: finalize",
                }
            )
        )
        later = self.dialog(session)
        self.assertNotIn("1.0.0", later)
        self.assertGreater(
            later.index("release stage: finalize"),
            later.index("task t-1 open the entry point: coding"),
            later,
        )
        # Delivering the starting snapshot again writes none of it twice.
        before = self.dialog(session)
        session.apply_feed_snapshot(snapshot)
        self.assertEqual(self.dialog(session), before)

    def test_a_long_reported_history_is_bounded_to_one_page(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "finalize"},
        }
        session = self.start(state, project="acme")
        history = ["step %d finished" % index for index in range(200)]
        page = screen.diff_page_rows(session.terminal.size()[1])
        self.assertTrue(
            session.apply_feed_snapshot(
                {
                    "project": "acme",
                    "tasks": state["tasks"],
                    "release": state["release"],
                    "stage": "running",
                    "release_stage": "finalize",
                    "history": history,
                }
            )
        )
        dialog = self.dialog(session)
        shown = [
            line
            for line in dialog.splitlines()
            if line.startswith(screen.ACTIVITY_MARKER)
        ]
        self.assertLessEqual(len(shown), page, dialog)
        self.assertIn("step 199 finished", dialog)
        self.assertNotIn("step 0 finished", dialog)


    def test_reported_history_shows_the_stage_passed_through(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "finalize"},
        }
        session = self.start(state, project="acme")
        snapshot = {
            "project": "acme",
            "tasks": state["tasks"],
            "release": {"version": "0.9.0", "state": "running"},
            "stage": "running",
            "release_stage": "finalize",
            "history": [
                {
                    "event": "progress",
                    "work": "release",
                    "release": "0.9.0",
                    "stage": "running",
                    "release_stage": "planning",
                },
                {
                    "event": "progress",
                    "work": "task",
                    "release": "0.9.0",
                    "task": "t-1",
                    "title": "open the entry point",
                    "stage": "done",
                    "task_stage": "coding",
                },
            ],
        }
        self.assertTrue(session.apply_feed_snapshot(snapshot))
        dialog = self.dialog(session)
        # The concrete stages the work passed through are shown, never the
        # recorded status beside them, and the release is named.
        self.assertIn("release stage: planning · release 0.9.0", dialog)
        self.assertNotIn("release stage: running", dialog)
        self.assertIn("task t-1 open the entry point: coding", dialog)
        self.assertNotIn("task t-1 open the entry point: done", dialog)


class DiffPageTest(unittest.TestCase):
    def composition(self):
        labels = interactive._screen_labels("en")
        comp = screen.Composition(labels)
        comp.set_work(["state: ready"])
        return comp

    def proposal(self, rows):
        return screen.Item(
            screen.PROPOSAL,
            {
                "id": "p-1",
                "files": [{"name": "big.py", "rows": rows}],
            },
        )

    def test_the_page_follows_window_height_and_marks_a_shortened_diff(self) -> None:
        comp = self.composition()
        rows = [["+", "line %d" % index] for index in range(80)]
        short = comp.item_lines(self.proposal(rows), 80, 20)
        tall = comp.item_lines(self.proposal(rows), 80, 44)
        short_lines = [line for line in short if line.startswith("+ line")]
        tall_lines = [line for line in tall if line.startswith("+ line")]
        self.assertGreater(len(tall_lines), len(short_lines))
        self.assertLess(len(tall_lines), len(rows))
        self.assertTrue(any("not shown" in line for line in short))
        self.assertTrue(any("not shown" in line for line in tall))
        self.assertLessEqual(
            len(short_lines) + 2, screen.diff_page_rows(20), short
        )
        self.assertLessEqual(
            len(tall_lines) + 2, screen.diff_page_rows(44), tall
        )
        # At no height does the diff show more than one page of the main area.
        for height in (14, 20, 30, 50):
            drawn = comp.item_lines(self.proposal(rows), 80, height)
            shown = [
                line
                for line in drawn
                if line.startswith(("+ ", "- ")) or "not shown" in line
            ]
            self.assertLessEqual(
                len(shown), screen.diff_page_rows(height) + 1, (height, drawn)
            )

    def test_the_rest_of_a_shortened_change_is_reachable_without_running_work(
        self,
    ) -> None:
        comp = self.composition()
        rows = [["+", "line %d" % index] for index in range(80)]
        comp.add_activity_item(self.proposal(rows))
        compact = "\n".join(comp.conversation(80, 24))
        self.assertIn("not shown", compact)
        self.assertNotIn("line 79", compact)
        details = comp.details_item()
        self.assertIsNotNone(details)
        whole = "\n".join(comp.item_lines(details, 80, 24))
        self.assertIn("line 79", whole)
        # Asking for the same turn again shows nothing twice.
        self.assertIsNone(comp.details_item())

    def test_the_whole_diff_notice_counts_diff_lines_and_promises_nothing_more(
        self,
    ) -> None:
        comp = self.composition()
        rows = [["+", "long line %d " % index + "x" * 200] for index in range(3)]
        entry = {"name": "big.py", "rows": rows}
        whole = comp.proposal_file_lines(entry, 40, whole=True, height=10)
        notice = [line for line in whole if "shown" in line]
        self.assertEqual(len(notice), 1, whole)
        # Three diff lines, however many display rows their wrapping takes.
        self.assertIn("all 3 line(s) shown", notice[0])
        self.assertNotIn("hide", notice[0])

    def test_a_grown_turn_never_shows_the_same_change_twice(self) -> None:
        comp = self.composition()
        rows = [["+", "line %d" % index] for index in range(80)]
        comp.add_answer()
        comp.add(self.proposal(rows))
        details = comp.details_item()
        self.assertIsNotNone(details)
        comp.add(details)
        once = "\n".join(comp.conversation(80, 24))
        self.assertEqual(once.count("line 79"), 1)

        # The same turn keeps growing: answer text and a further action join
        # the block that already showed its whole change.
        comp.append_text("more of the answer")
        comp.report_action(
            {
                "id": "a-2",
                "name": "edit",
                "target": "src/app.py",
                "outcome": screen.ACTION_DONE,
            }
        )
        self.assertIsNone(comp.details_item())
        after = "\n".join(comp.conversation(80, 24))
        self.assertEqual(after.count("line 79"), 1)

        # A further shortened entry of the same turn is offered on its own,
        # without repeating the change shown before it.
        long_target = "src/" + "very/" * 40 + "deep.py"
        comp.report_action(
            {
                "id": "a-3",
                "name": "read_file",
                "target": long_target,
                "outcome": screen.ACTION_DONE,
            }
        )
        again = comp.details_item()
        self.assertIsNotNone(again)
        self.assertEqual(len(again.data["proposals"]), 0)
        self.assertIn("a-3", [action["id"] for action in again.data["actions"]])
        self.assertIsNone(comp.details_item())


class ReportedChangeTest(FeedCase):
    def test_a_reported_code_change_is_shown_as_a_diff_with_the_rest_on_request(
        self,
    ) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        files = [
            {
                "file": "src/big.py",
                "added": ["added %d" % index for index in range(80)],
                "removed": [],
            }
        ]
        self.assertTrue(
            session.apply_feed_event(
                {"event": "diff", "project": "acme", "files": files}
            )
        )
        compact = "\n".join(session.composition.conversation(80, 24))
        self.assertIn("src/big.py", compact)
        self.assertIn("+ added 0", compact)
        self.assertNotIn("+ added 79", compact)
        self.assertIn("not shown", compact)
        session.dispatch(Key("action-details"))
        shown_lines = session.composition.conversation(80, 24)
        shown = "\n".join(shown_lines)
        self.assertIn("+ added 79", shown)
        # The entry states only what the owner can do: the whole diff is shown,
        # counted in diff lines rather than wrapped display rows.
        self.assertIn("all 80 line(s) shown", shown)
        self.assertNotIn("hide", shown)
        self.assertEqual(
            [entry for entry in self.daemon.requests if entry["operation"] == "say"],
            [],
        )
        # Asking again for the same change shows nothing twice.
        session.dispatch(Key("action-details"))
        self.assertEqual(session.composition.conversation(80, 24), shown_lines)


class DrawnScreenTest(FeedCase):
    def test_the_drawn_terminal_shows_the_settled_action_result_and_reason(
        self,
    ) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(96, 34))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        shared = {
            "project": "acme",
            "release": "0.9.0",
            "task": "t-1",
            "stage": "developer",
            "work": "task",
            "actor": "coder",
            "action": "edit",
            "target": "src/app.py",
        }
        self.daemon.push_event("activity", id="a-1", state="running", **shared)
        self.drain_until(
            session,
            lambda: any(
                "src/app.py" in entry
                and entry.splitlines()[0].endswith("running")
                for entry in self.drawn_actions()
            ),
            "the running action never reached the drawn screen",
        )
        running = [
            entry for entry in self.drawn_actions() if "src/app.py" in entry
        ]
        self.assertEqual(len(running), 1, self.drawn())
        self.assertTrue(running[0].splitlines()[0].endswith("running"), running[0])
        for fragment in (
            "coder",
            "edit",
            "src/app.py",
            "stage developer",
            "release 0.9.0",
            "task t-1",
        ):
            self.assertIn(fragment, running[0])

        # The on-going progress changes that same entry in place and adds no
        # other entry for the action.
        self.daemon.push_event(
            "activity_progress", id="a-1", state="running", elapsed=2.0, **shared
        )
        self.drain_until(
            session,
            lambda: "2.0s" in "".join(self.drawn_actions()),
            "the progress never reached the running entry",
        )
        updated = [
            entry for entry in self.drawn_actions() if "src/app.py" in entry
        ]
        self.assertEqual(len(updated), 1, self.drawn())
        self.assertIn("2.0s", updated[0])
        self.assertTrue(updated[0].splitlines()[0].endswith("running"), updated[0])

        # The final report settles the entry the terminal shows, with its
        # result, and leaves no second entry for the same action.
        self.daemon.push_event(
            "activity",
            id="a-1",
            state="completed",
            detail="edited 12 lines",
            **shared,
        )
        self.drain_until(
            session,
            lambda: any(
                "src/app.py" in entry.splitlines()[0]
                and entry.splitlines()[0].endswith("done")
                for entry in self.drawn_actions()
            ),
            "the settled action with its result never reached the drawn screen",
        )
        entries = [
            entry for entry in self.drawn_actions() if "src/app.py" in entry
        ]
        self.assertEqual(len(entries), 1, self.drawn())
        entry = entries[0]
        head = entry.splitlines()[0]
        self.assertTrue(head.endswith("done"), entry)
        self.assertNotIn("running", head)
        for fragment in (
            "coder",
            "edit",
            "src/app.py",
            "stage developer",
            "release 0.9.0",
            "task t-1",
            "edited 12 lines",
        ):
            self.assertIn(fragment, entry)
        self.assertEqual(self.drawn().count("src/app.py"), 1, self.drawn())
        self.assertNotIn("2.0s", self.drawn())

        # A failed action is shown on the drawn screen with its reason.
        failed = dict(shared, target="src/gone.py", action="write_file")
        self.daemon.push_event("activity", id="a-2", state="running", **failed)
        self.drain_until(
            session,
            lambda: any(
                "src/gone.py" in entry
                and entry.splitlines()[0].endswith("running")
                for entry in self.drawn_actions()
            ),
            "the second running action never reached the drawn screen",
        )
        self.daemon.push_event(
            "activity",
            id="a-2",
            state="failed",
            detail="the file is locked",
            **failed,
        )
        self.drain_until(
            session,
            lambda: any(
                "src/gone.py" in entry.splitlines()[0]
                and entry.splitlines()[0].endswith("failed")
                for entry in self.drawn_actions()
            ),
            "the failed action with its reason never reached the drawn screen",
        )
        failed_entry = [
            entry for entry in self.drawn_actions() if "src/gone.py" in entry
        ]
        self.assertEqual(len(failed_entry), 1, self.drawn())
        failed_rows = failed_entry[0].splitlines()
        self.assertNotIn("the file is locked", failed_rows[0])
        self.assertTrue(failed_rows[0].endswith("failed"))
        self.assertTrue(
            any("the file is locked" in row for row in failed_rows[1:]),
            failed_entry[0],
        )
        self.assertTrue(
            any("stage developer" in row for row in failed_rows[1:]),
            failed_entry[0],
        )
        self.assertEqual(self.drawn().count("src/gone.py"), 1, self.drawn())


class FailedActionReasonTest(FeedCase):
    """A settled action carries its reason and reporting stage beneath its row."""

    def shared(self, **extra):
        return dict(
            {
                "project": "acme",
                "release": "0.9.0",
                "task": "t-1",
                "stage": "developer",
                "work": "task",
                "actor": "coder",
                "action": "write_file",
                "target": "src/gone.py",
            },
            **extra,
        )

    def start_feed(self, size=(96, 34)):
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=size)
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        return session

    def settled(self, outcome):
        return any(
            entry.splitlines()[0].startswith("• write_file src/gone.py")
            and entry.splitlines()[0].endswith(outcome)
            for entry in self.drawn_actions()
        )

    def entry_rows(self, outcome):
        entries = [
            entry for entry in self.drawn_actions() if "src/gone.py" in entry
        ]
        self.assertEqual(len(entries), 1, self.drawn())
        rows = entries[0].splitlines()
        self.assertTrue(rows[0].endswith(outcome), rows[0])
        return entries[0], rows

    def test_a_failed_action_carries_its_reason_and_stage_beneath_its_row(self):
        session = self.start_feed()
        shared = self.shared()
        self.daemon.push_event("activity", id="a-1", state="running", **shared)
        self.drain_until(
            session,
            lambda: self.settled("running"),
            "the running action never reached the drawn screen",
        )
        self.daemon.push_event(
            "activity",
            id="a-1",
            state="failed",
            detail="the file is locked",
            **shared,
        )
        self.drain_until(
            session,
            lambda: self.settled("failed"),
            "the failed action never reached the drawn screen:\n%s" % self.drawn(),
        )
        entry, rows = self.entry_rows("failed")
        # The row naming the action and its target ends with the state word and
        # carries neither the reason nor the reporting stage.
        self.assertNotIn("the file is locked", rows[0])
        self.assertNotIn("stage developer", rows[0])
        self.assertTrue(
            any("the file is locked" in row for row in rows[1:]), entry
        )
        self.assertTrue(any("stage developer" in row for row in rows[1:]), entry)

    def test_an_action_without_a_final_state_carries_its_reason_beneath(self):
        session = self.start_feed()
        self.daemon.push_event(
            "activity",
            id="a-2",
            state="cancelled",
            detail="the owner stopped the run",
            **self.shared(),
        )
        self.drain_until(
            session,
            lambda: self.settled("not completed"),
            "the unfinished action never reached the drawn screen:\n%s"
            % self.drawn(),
        )
        entry, rows = self.entry_rows("not completed")
        self.assertNotIn("the owner stopped the run", rows[0])
        self.assertTrue(
            any("the owner stopped the run" in row for row in rows[1:]), entry
        )
        self.assertTrue(any("stage developer" in row for row in rows[1:]), entry)

    def test_a_long_failure_reason_is_marked_shortened_and_whole_on_request(self):
        reason = "the file is locked by another process: " + " ".join(
            "reason%d" % index for index in range(1, 30)
        )
        session = self.start_feed(size=(72, 30))
        shared = self.shared()
        self.daemon.push_event("activity", id="a-3", state="running", **shared)
        self.daemon.push_event(
            "activity", id="a-3", state="failed", detail=reason, **shared
        )
        self.drain_until(
            session,
            lambda: self.settled("failed"),
            "the failed action never reached the drawn screen:\n%s" % self.drawn(),
        )
        entry, rows = self.entry_rows("failed")
        attribution = rows[1]
        self.assertIn("the file is locked", attribution)
        self.assertTrue(attribution.rstrip().endswith("…"), attribution)
        self.assertLessEqual(screen.visible_width(attribution), 72, attribution)
        self.assertNotIn(reason, self.drawn())
        # Asking once shows the whole reason without running the work again.
        session.dispatch(Key("action-details"))
        shown = "".join(self.drawn().split())
        self.assertIn("".join(reason.split()), shown)
        self.assertEqual(
            [entry for entry in self.daemon.requests if entry["operation"] == "say"],
            [],
        )


class DrawnShortDiffTest(FeedCase):
    def test_a_shortened_feed_diff_stays_reachable_after_later_entries(
        self,
    ) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 34))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        files = [
            {
                "file": "src/big.py",
                "added": ["added %d" % index for index in range(80)],
                "removed": [],
            }
        ]
        self.assertTrue(
            session.apply_feed_event(
                {"event": "diff", "project": "acme", "files": files}
            )
        )
        session.paint()
        shown = self.drawn()
        self.assertIn("src/big.py", shown)
        self.assertIn("+ added 0", shown)
        self.assertNotIn("+ added 79", shown)
        self.assertIn("not shown", shown)

        # Later actions and code changes take their own entries after it.
        self.daemon.push_event(
            "activity",
            id="a-9",
            state="completed",
            project="acme",
            actor="coder",
            action="edit",
            target="src/later.py",
        )
        self.drain_until(
            session,
            lambda: "src/later.py" in self.drawn(),
            "the later action never reached the drawn screen",
        )
        self.assertTrue(
            session.apply_feed_event(
                {
                    "event": "diff",
                    "project": "acme",
                    "files": [
                        {
                            "file": "src/small.py",
                            "added": ["one small line"],
                            "removed": [],
                        }
                    ],
                }
            )
        )
        session.paint()
        self.assertIn("src/small.py", self.drawn())
        self.assertNotIn("+ added 79", self.drawn())

        # The owner asks for the rest of the shortened change; the whole diff
        # is written below what was already shown, with nothing run again.
        session.dispatch(Key("action-details"))
        after = self.drawn()
        self.assertIn("+ added 79", after)
        self.assertEqual(
            [entry for entry in self.daemon.requests if entry["operation"] == "say"],
            [],
        )


class DrawnLiveOrderTest(FeedCase):
    def test_a_running_feed_action_never_holds_back_later_entries(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(96, 34))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        # An action reported started that stays running while later work is
        # reported.
        self.daemon.push_event(
            "activity",
            id="a-long",
            state="running",
            project="acme",
            release="0.9.0",
            task="t-1",
            stage="developer",
            work="task",
            actor="coder",
            action="edit",
            target="src/long.py",
        )
        self.drain_until(
            session,
            lambda: any(
                "src/long.py" in entry
                and entry.splitlines()[0].endswith("running")
                for entry in self.drawn_actions()
            ),
            "the running action never reached the drawn screen",
        )
        # A task status change and a release stage transition follow while the
        # action is still running: they reach the drawn screen as soon as they
        # are reported, in order, and the running action stays visible.
        self.daemon.push_event(
            "progress",
            project="acme",
            work="task",
            id="t-1",
            title="open the entry point",
            stage="done",
        )
        self.daemon.push_event(
            "progress",
            project="acme",
            work="release",
            release="0.9.0",
            release_stage="finalization",
        )
        self.drain_until(
            session,
            lambda: "release stage: finalization · release 0.9.0" in self.drawn(),
            "the release stage transition never reached the drawn screen",
        )
        shown = self.drawn()
        self.assertIn("task t-1 open the entry point: running → done", shown)
        self.assertLess(
            shown.index("task t-1 open the entry point: running → done"),
            shown.index("release stage: finalization · release 0.9.0"),
        )
        running = [
            entry for entry in self.drawn_actions() if "src/long.py" in entry
        ]
        self.assertEqual(len(running), 1, shown)
        self.assertTrue(running[0].splitlines()[0].endswith("running"), running[0])
        # Later work keeps appearing behind it, and the running action is still
        # there throughout.
        self.daemon.push_event(
            "activity",
            id="a-later",
            state="completed",
            project="acme",
            actor="coder",
            action="read_file",
            target="src/after.py",
        )
        self.drain_until(
            session,
            lambda: "src/after.py" in self.drawn(),
            "the later action never reached the drawn screen",
        )
        self.assertIn("src/long.py", self.drawn())
        # The work ends without that action reporting a final state: the action
        # settles as not completed and no row keeps reading as running.
        self.daemon.push_event("idle", project="acme")
        self.drain_until(
            session,
            lambda: any(
                "src/long.py" in entry
                and entry.splitlines()[0].endswith("not completed")
                for entry in self.drawn_actions()
            ),
            "the unfinished action never settled as not completed",
        )
        settled = [
            entry for entry in self.drawn_actions() if "src/long.py" in entry
        ]
        self.assertEqual(len(settled), 1, self.drawn())
        head = settled[0].splitlines()[0]
        self.assertTrue(head.endswith("not completed"), settled[0])
        self.assertNotIn("running", head)
        final = self.drawn()
        self.assertEqual(final.count("src/long.py"), 1, final)
        self.assertIn("src/after.py", final)
        self.assertLess(
            final.index("task t-1 open the entry point: running → done"),
            final.index("src/long.py"),
        )

    def test_a_feed_action_that_stays_running_keeps_later_entries_moving(
        self,
    ) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
            "say": [
                {"sleep": 2.0},
                {"text": "the answer"},
                {"final": {"ok": True}},
            ],
        }
        session = self.start(state, project="acme", drawn=True, size=(96, 34))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        session.submit("do the work")
        self.assertTrue(
            wait_for(lambda: session.composition.live() is not None, timeout=5.0),
            "the request never started",
        )
        self.daemon.push_event(
            "activity",
            id="a-live",
            state="running",
            project="acme",
            release="0.9.0",
            task="t-1",
            stage="developer",
            work="task",
            actor="coder",
            action="edit",
            target="src/live.py",
        )
        self.assertTrue(
            wait_for(
                lambda: any(
                    "src/live.py" in entry
                    and entry.splitlines()[0].endswith("running")
                    for entry in self.drawn_actions()
                ),
                timeout=5.0,
            ),
            "the running feed action never reached the drawn screen:\n%s"
            % self.drawn(),
        )
        # The release stage entry reported after the running action reaches the
        # drawn screen at once, while the request is still running and the
        # running action stays visible.
        self.daemon.push_event(
            "progress",
            project="acme",
            work="release",
            release="0.9.0",
            release_stage="finalization",
        )
        stage_entry = (
            screen.ACTIVITY_MARKER
            + " release stage: finalization · release 0.9.0"
        )
        self.assertTrue(
            wait_for(
                lambda: stage_entry in self.drawn(),
                timeout=5.0,
            ),
            "the release stage transition never reached the drawn screen:\n%s"
            % self.drawn(),
        )
        running = [
            entry for entry in self.drawn_actions() if "src/live.py" in entry
        ]
        self.assertEqual(len(running), 1, self.drawn())
        self.assertTrue(running[0].splitlines()[0].endswith("running"), running[0])
        self.assertTrue(
            session.wait_for_idle(20.0),
            "the request never ended:\n%s" % self.drawn(),
        )
        # The work ends without the action reporting a final state: the action
        # settles as not completed and never stays reading as running.
        self.daemon.push_event("idle", project="acme")
        self.drain_until(
            session,
            lambda: any(
                "src/live.py" in entry
                and entry.splitlines()[0].endswith("not completed")
                for entry in self.drawn_actions()
            ),
            "the unfinished action never settled as not completed:\n%s"
            % self.drawn(),
        )
        # The request's end never freezes what the work reports next.
        self.daemon.push_event(
            "activity",
            id="a-next",
            state="completed",
            project="acme",
            actor="coder",
            action="read_file",
            target="src/next.py",
        )
        self.drain_until(
            session,
            lambda: "src/next.py" in self.drawn(),
            "the entry after the request never reached the drawn screen",
        )
        final = self.drawn()
        self.assertEqual(final.count("src/live.py"), 1, final)
        self.assertIn(stage_entry, final)
        self.assertIn("src/next.py", final)

    def test_a_running_action_holds_later_entries_in_order_until_its_block_ends(
        self,
    ) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(96, 34))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        # One request whose answer is still open, with its own action reported
        # started and its outcome not reported yet.
        session.composition.add_answer(screen.LIVE)
        session.on_event(
            stream.Event(
                stream.ACTION,
                {
                    "id": "say.1",
                    "name": "edit",
                    "target": "src/live.py",
                    "outcome": screen.ACTION_STARTED,
                },
            )
        )
        running = [
            entry for entry in self.drawn_actions() if "src/live.py" in entry
        ]
        self.assertEqual(len(running), 1, self.drawn())
        self.assertTrue(running[0].splitlines()[0].endswith("running"), running[0])
        # The release stage entry reported after it appears at once, not held
        # behind the running action, while the running action stays visible.
        self.assertTrue(
            session.apply_feed_event(
                {
                    "event": "progress",
                    "project": "acme",
                    "work": "release",
                    "release": "0.9.0",
                    "release_stage": "finalization",
                }
            )
        )
        session.paint()
        stage_entry = (
            screen.ACTIVITY_MARKER
            + " release stage: finalization · release 0.9.0"
        )
        shown = self.drawn()
        self.assertIn(stage_entry, shown)
        running = [
            entry for entry in self.drawn_actions() if "src/live.py" in entry
        ]
        self.assertEqual(len(running), 1, shown)
        self.assertTrue(running[0].splitlines()[0].endswith("running"), running[0])
        # The request ends without the action reporting a final state: it is
        # shown as not completed and never stays reading as running.
        session.finish_actions()
        session.composition.finish(screen.DONE)
        session.paint()
        settled = [
            entry for entry in self.drawn_actions() if "src/live.py" in entry
        ]
        self.assertEqual(len(settled), 1, self.drawn())
        head = settled[0].splitlines()[0]
        self.assertTrue(head.endswith("not completed"), settled[0])
        self.assertNotIn("running", head)
        final = self.drawn()
        self.assertEqual(final.count("src/live.py"), 1, final)
        self.assertIn(stage_entry, final)

    def test_a_pending_feed_action_is_shown_when_the_request_ends(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
            "say": [
                {"sleep": 1.2},
                {"text": "the answer"},
                {"final": {"ok": True}},
            ],
        }
        session = self.start(state, project="acme", drawn=True, size=(96, 34))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        session.submit("do the work")
        self.assertTrue(
            wait_for(lambda: session.composition.live() is not None, timeout=5.0),
            "the request never started",
        )
        self.daemon.push_event(
            "activity",
            id="a-held",
            state="running",
            project="acme",
            actor="coder",
            action="edit",
            target="src/held.py",
        )
        # The action reported while the request runs is on the screen reading
        # as running.
        self.assertTrue(
            wait_for(
                lambda: any(
                    "src/held.py" in entry
                    and entry.splitlines()[0].endswith("running")
                    for entry in self.drawn_actions()
                ),
                timeout=5.0,
            ),
            "the running feed action never reached the drawn screen:\n%s"
            % self.drawn(),
        )
        self.assertTrue(
            session.wait_for_idle(20.0),
            "the request never ended:\n%s" % self.drawn(),
        )
        # The action is still running after the request ended, and the outcome
        # reported then reaches the drawn screen as one settled entry.
        self.assertIn("src/held.py", self.drawn())
        self.daemon.push_event(
            "activity",
            id="a-held",
            state="completed",
            detail="the file is written",
            project="acme",
        )
        self.drain_until(
            session,
            lambda: any(
                "src/held.py" in entry
                and entry.splitlines()[0].endswith("done")
                for entry in self.drawn_actions()
            ),
            "the outcome reported after the request never reached the screen",
        )
        settled = [
            entry for entry in self.drawn_actions() if "src/held.py" in entry
        ]
        self.assertEqual(len(settled), 1, self.drawn())
        self.assertTrue(settled[0].splitlines()[0].endswith("done"), settled[0])
        self.assertIn("the file is written", settled[0])
        # What the work reports after the request appears behind that entry,
        # and the settled entry stays written once.
        self.daemon.push_event(
            "progress",
            project="acme",
            work="release",
            release="0.9.0",
            release_stage="finalization",
        )
        self.drain_until(
            session,
            lambda: "release stage: finalization · release 0.9.0" in self.drawn(),
            "the release stage transition never reached the drawn screen",
        )
        shown = self.drawn()
        self.assertLess(
            shown.index("src/held.py"),
            shown.index("release stage: finalization · release 0.9.0"),
        )
        self.assertEqual(shown.count("src/held.py"), 1, shown)

    def test_a_started_request_action_is_drawn_once_with_its_outcome_behind_it(
        self,
    ) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(96, 34))
        # One running request, its answer still open.
        session.composition.add_answer(screen.LIVE)
        session.on_event(
            stream.Event(
                stream.ACTION,
                {
                    "id": "say.1",
                    "name": "task_qa",
                    "target": "t-1",
                    "outcome": screen.ACTION_STARTED,
                },
            )
        )
        running = [entry for entry in self.drawn_actions() if "task_qa" in entry]
        self.assertEqual(len(running), 1, self.drawn())
        self.assertTrue(running[0].splitlines()[0].endswith("running"), running[0])
        # While the request's action is still running, the work feed reports
        # the action the same request produced: it appears at once instead of
        # waiting behind the running action, which stays visible.
        session.apply_feed_activity(
            {
                "id": "feed-1",
                "state": "completed",
                "detail": "checks passed",
                "project": "acme",
                "release": "0.9.0",
                "task": "t-1",
                "stage": "qa",
                "work": "task",
                "actor": "qa",
                "action": "run the verification checks",
                "target": "t-1",
            },
            "activity",
            "acme",
            "acme",
        )
        session.paint()
        shown = self.drawn()
        feed_entry = [
            entry
            for entry in self.drawn_actions()
            if "run the verification checks" in entry
        ]
        self.assertEqual(len(feed_entry), 1, shown)
        self.assertIn("checks passed", feed_entry[0])
        running = [entry for entry in self.drawn_actions() if "task_qa" in entry]
        self.assertEqual(len(running), 1, shown)
        self.assertTrue(running[0].splitlines()[0].endswith("running"), running[0])
        # The request action completes with its outcome: one settled entry,
        # reading done, behind the entry reported before it settled.
        session.on_event(
            stream.Event(
                stream.ACTION,
                {
                    "id": "say.1",
                    "name": "task_qa",
                    "target": "t-1",
                    "outcome": screen.ACTION_DONE,
                },
            )
        )
        shown = self.drawn()
        entries = self.drawn_actions()
        self.assertEqual(len(entries), 2, shown)
        rows = [entry for entry in entries if "task_qa" in entry]
        self.assertEqual(len(rows), 1, shown)
        head = rows[0].splitlines()[0]
        self.assertIn("t-1", head)
        self.assertTrue(head.rstrip().endswith("done"), shown)
        self.assertNotIn("running", head)
        self.assertLess(
            shown.index("run the verification checks"), shown.index("task_qa")
        )
        feed_entry = [
            entry for entry in entries if "run the verification checks" in entry
        ]
        self.assertEqual(len(feed_entry), 1, shown)
        self.assertIn("checks passed", feed_entry[0])

    def test_a_proposal_diff_is_drawn_while_a_started_action_waits(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(96, 34))
        # One running request whose answer is still open, with its tool action
        # reported started and its outcome not known yet.
        session.composition.add_answer(screen.LIVE)
        session.on_event(
            stream.Event(
                stream.ACTION,
                {
                    "id": "say.1",
                    "name": "edit_files",
                    "target": "app/greeting.py",
                    "outcome": screen.ACTION_STARTED,
                },
            )
        )
        # A change proposal the owner is asked to decide on arrives while that
        # action still waits for the very decision it carries.
        session.offer_proposal(
            {
                "id": "p-1",
                "files": [
                    {
                        "name": "app/greeting.py",
                        "rows": [
                            ["-", "return 'hello'"],
                            ["+", "return 'hi'"],
                        ],
                    }
                ],
            }
        )
        shown = self.drawn()
        self.assertIn("app/greeting.py", shown)
        self.assertIn("- return 'hello'", shown)
        self.assertIn("+ return 'hi'", shown)
        # The action still running is on the screen reading as running while
        # the owner decides on the diff it carries.
        running = [entry for entry in self.drawn_actions() if "edit_files" in entry]
        self.assertEqual(len(running), 1, shown)
        self.assertTrue(running[0].splitlines()[0].endswith("running"), running[0])
        self.assertIsNotNone(session.pending_proposal())

        # The owner accepts the change the proposal showed.
        answered: list = []

        class Runner:
            finished = False

            def running(self) -> bool:
                return True

            def answer(self, data) -> bool:
                answered.append(data)
                return True

        previous = session.worker
        session.worker = Runner()
        try:
            session.decide(True)
        finally:
            session.worker = previous
        self.assertEqual(answered[0]["decision"], "accept")

        # The action completes with its outcome and result: it is written once,
        # with its final state, behind the proposal it was waiting on.
        session.on_event(
            stream.Event(
                stream.ACTION,
                {
                    "id": "say.1",
                    "name": "edit_files",
                    "target": "app/greeting.py",
                    "outcome": screen.ACTION_DONE,
                    "result": "the change is applied",
                },
            )
        )
        shown = self.drawn()
        rows = [line for line in shown.splitlines() if "edit_files" in line]
        self.assertEqual(len(rows), 1, shown)
        self.assertTrue(rows[0].rstrip().endswith("done"), shown)
        self.assertNotIn("running", rows[0])
        self.assertIn("the change is applied", shown)
        self.assertIn("- return 'hello'", shown)
        self.assertIn("+ return 'hi'", shown)
        self.assertLess(shown.index("app/greeting.py"), shown.index("edit_files"))


class FeedMaskingTest(FeedCase):
    def test_engine_reported_key_material_never_reaches_the_screen(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        self.daemon.push_event(
            "activity",
            id="a-secret",
            state="completed",
            project="acme",
            actor="coder",
            action="read_file",
            target="token: abc123",
            detail="token=def456",
        )
        self.drain_until(
            session,
            lambda: len(self.actions(session)) == 1,
            "the action never appeared",
        )
        dialog = self.dialog(session)
        self.assertNotIn("abc123", dialog)
        self.assertNotIn("def456", dialog)
        self.assertIn("[redacted]", dialog)

        history = [
            "token: ghi789",
            {
                "event": "activity",
                "id": "h-secret",
                "state": "completed",
                "actor": "coder",
                "action": "read_file",
                "target": "file password: hunter2",
            },
        ]
        self.assertTrue(
            session.apply_feed_snapshot(
                {
                    "project": "acme",
                    "tasks": state["tasks"],
                    "release": state["release"],
                    "stage": "running",
                    "release_stage": "audit",
                    "history": history,
                }
            )
        )
        dialog = self.dialog(session)
        self.assertNotIn("ghi789", dialog)
        self.assertNotIn("hunter2", dialog)


class FeedDetailTest(unittest.TestCase):
    def test_the_reported_detail_is_the_result_or_the_failure_cause(self) -> None:
        shared = {
            "id": "a-1",
            "actor": "coder",
            "action": "edit",
            "target": "src/app.py",
            "stage": "developer",
        }
        done = interactive.feed_activity_action(
            dict(shared, state="completed", detail="edited 12 lines"), "activity"
        )
        self.assertEqual(done.get("result"), "edited 12 lines")
        self.assertNotIn("reason", done)

        failed = interactive.feed_activity_action(
            dict(shared, state="failed", detail="the file is locked"), "activity"
        )
        self.assertEqual(failed.get("reason"), "the file is locked")
        self.assertNotIn("result", failed)

        progress = interactive.feed_activity_action(
            dict(shared, state="running", detail="reading the next chunk"),
            "activity_progress",
        )
        self.assertEqual(progress.get("progress"), "reading the next chunk")
        self.assertNotIn("result", progress)
        self.assertNotIn("reason", progress)


class EntryWrapTest(unittest.TestCase):
    def test_a_long_work_entry_breaks_between_words_not_inside_a_word(
        self,
    ) -> None:
        text = (
            "task 20260101000104_tern-task · retry of answer the owner "
            "terminal e2e · handle the owner message for the owner"
        )
        rows = screen.entry_lines(text, 40)
        self.assertGreater(len(rows), 1)
        for row in rows:
            self.assertLessEqual(screen.cell_width(row), 40, row)
        # Every word the entry carries stays whole on one row.
        for word in text.split():
            self.assertTrue(any(word in row for row in rows), word)
        # A word longer than a whole row is still cut to the row's width.
        long_word = "x" * 90
        rows = screen.entry_lines(long_word, 40)
        self.assertEqual(rows, ["x" * 40, "x" * 40, "x" * 10])


class DecisionWaitTest(FeedCase):
    def test_a_decision_that_waits_writes_nothing_while_work_reports(
        self,
    ) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(96, 34))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        session.offer_proposal(
            {
                "id": "p-1",
                "files": [
                    {
                        "name": "app/greeting.py",
                        "rows": [["+", "return 'hello there'"], ["-", "return 'hello'"]],
                    }
                ],
            }
        )
        settled = self.drawn()
        self.assertIn("app/greeting.py", settled)
        # Work keeps reporting while the owner decides: a new progress report
        # and a running action reach the model but write nothing on the screen.
        self.daemon.push_event(
            "progress",
            project="acme",
            work="task",
            id="t-1",
            title="open the entry point",
            stage="done",
        )
        self.daemon.push_event(
            "activity",
            id="a-1",
            project="acme",
            state="running",
            actor="coder",
            action="edit",
            target="src/app.py",
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            session.drain_work_feed()
            if "src/app.py" in self.dialog(session):
                break
            time.sleep(0.02)
        self.assertIn("src/app.py", self.dialog(session))
        self.assertEqual(self.drawn(), settled)

        # The decision ends the wait: the screen follows the work again.
        session.decide(True)
        session.paint()
        self.assertNotEqual(self.drawn(), settled)


class EngineStepReportTest(unittest.TestCase):
    def test_a_step_event_carrying_its_own_ok_flag_is_still_an_action(self) -> None:
        started = stream.classify(
            {
                "kind": "step",
                "event": "step",
                "request": "r-1",
                "step": "r-1.1",
                "actor": "project agent",
                "stage": "intake and control",
                "action": "read_file",
                "target": "app/x.py",
                "state": "running",
            }
        )
        self.assertIsNotNone(started)
        self.assertEqual(started.kind, stream.ACTION)
        self.assertEqual(started.data["outcome"], screen.ACTION_STARTED)
        self.assertEqual(started.data["id"], "r-1.1")
        self.assertEqual(started.data["actor"], "project agent")
        self.assertEqual(started.data["stage"], "intake and control")

        completed = stream.classify(
            {
                "kind": "step",
                "event": "step",
                "request": "r-1",
                "step": "r-1.1",
                "actor": "project agent",
                "stage": "intake and control",
                "action": "read_file",
                "target": "app/x.py",
                "state": "completed",
                "ok": True,
                "detail": "read 3 lines",
            }
        )
        self.assertIsNotNone(completed)
        self.assertEqual(completed.kind, stream.ACTION)
        self.assertEqual(completed.data["outcome"], screen.ACTION_DONE)
        self.assertEqual(completed.data["id"], "r-1.1")
        self.assertEqual(completed.data["actor"], "project agent")
        self.assertEqual(completed.data["stage"], "intake and control")
        self.assertEqual(completed.data["result"], "read 3 lines")
        self.assertNotIn("reason", completed.data)

        failed = stream.classify(
            {
                "kind": "step",
                "event": "step",
                "request": "r-1",
                "step": "r-1.2",
                "actor": "project agent",
                "stage": "intake and control",
                "action": "edit",
                "target": "app/x.py",
                "state": "failed",
                "ok": False,
                "detail": "the file is locked",
            }
        )
        self.assertIsNotNone(failed)
        self.assertEqual(failed.data["outcome"], screen.ACTION_FAILED)
        self.assertEqual(failed.data["reason"], "the file is locked")
        self.assertIsNone(stream.classify({"ok": True, "reply": "the answer"}))


class RunningAreaTest(unittest.TestCase):
    def test_the_running_area_keeps_its_height_while_actions_change(self) -> None:
        comp = screen.Composition(interactive._screen_labels("en"))
        comp.running_pin = True
        comp.add_answer()
        comp.report_action(
            {
                "id": "r-1.1",
                "name": "read_file",
                "target": "app/x.py",
                "outcome": screen.ACTION_STARTED,
            }
        )
        first = comp.running_action_lines(100, 20)
        self.assertEqual(len(first), screen.RUNNING_AREA_ROWS)
        self.assertIn("read_file", "\n".join(first))
        comp.report_action(
            {
                "id": "r-1.1",
                "name": "read_file",
                "target": "app/x.py",
                "outcome": screen.ACTION_STARTED,
                "progress": "3.1s",
            }
        )
        with_progress = comp.running_action_lines(100, 20)
        self.assertEqual(len(with_progress), screen.RUNNING_AREA_ROWS)
        self.assertIn("3.1s", "\n".join(with_progress))
        comp.report_action(
            {
                "id": "r-1.2",
                "name": "search_files",
                "target": "app",
                "outcome": screen.ACTION_STARTED,
            }
        )
        two = comp.running_action_lines(100, 20)
        self.assertEqual(len(two), screen.RUNNING_AREA_ROWS)
        self.assertIn("read_file", "\n".join(two))
        self.assertIn("search_files", "\n".join(two))
        # At the tiniest window every running action still keeps its own row.
        tiny = comp.running_action_lines(100, 2)
        self.assertEqual(len(tiny), 2)
        self.assertIn("read_file", tiny[0])
        self.assertIn("search_files", tiny[1])
        comp.report_action({"id": "r-1.1", "outcome": screen.ACTION_DONE})
        comp.report_action({"id": "r-1.2", "outcome": screen.ACTION_DONE})
        settled = comp.running_action_lines(100, 20)
        self.assertEqual(len(settled), screen.RUNNING_AREA_ROWS)
        self.assertTrue(all(row == "" for row in settled))


class EngineStepActivityTest(FeedCase):
    def test_engine_step_actions_show_while_running_and_settle_once(self) -> None:
        def step(target, action, state, detail="", ok=None):
            event = {
                "kind": "step",
                "event": "step",
                "request": "r-1",
                "step": "r-1.%s" % action,
                "actor": "project agent",
                "stage": "intake and control",
                "action": action,
                "target": target,
                "state": state,
            }
            if ok is not None:
                event["ok"] = ok
            if detail:
                event["detail"] = detail
            return {"action": event}

        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running"},
            "say": [
                step("app/x.py", "read_file", "running"),
                {"sleep": 0.4},
                step(
                    "app/x.py",
                    "read_file",
                    "completed",
                    "read 3 lines",
                    ok=True,
                ),
                step("app/locked.py", "edit", "running"),
                {"sleep": 0.1},
                step(
                    "app/locked.py",
                    "edit",
                    "failed",
                    "the file is locked",
                    ok=False,
                ),
                {"text": "all done"},
                {"final": {"ok": True}},
            ],
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 34))
        session.submit("do the work")
        self.assertTrue(
            wait_for(
                lambda: any(
                    "app/x.py" in entry
                    and entry.splitlines()[0].endswith("running")
                    for entry in self.drawn_actions()
                ),
                timeout=5.0,
            ),
            self.drawn(),
        )
        self.assertTrue(session.wait_for_idle(15.0), self.drawn())
        time.sleep(0.1)
        done = [
            entry for entry in self.drawn_actions() if "app/x.py" in entry
        ]
        self.assertEqual(len(done), 1, self.drawn())
        self.assertTrue(done[0].splitlines()[0].endswith("done"), done[0])
        for fragment in (
            "read_file",
            "project agent",
            "stage intake and control",
            "read 3 lines",
        ):
            self.assertIn(fragment, done[0])
        self.assertIn("all done", self.drawn())
        self.assertNotIn("not completed", self.drawn())
        failed = [
            entry
            for entry in self.drawn_actions()
            if "app/locked.py" in entry
        ]
        self.assertEqual(len(failed), 1, self.drawn())
        self.assertTrue(failed[0].splitlines()[0].endswith("failed"), failed[0])
        self.assertIn("the file is locked", failed[0])

    def test_a_task_status_letter_names_the_task_and_both_states(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        # The engine reports the task's new status in its own status field.
        self.daemon.push_event(
            "progress",
            project="acme",
            work="task",
            id="t-1",
            work_id="t-1",
            title="open the entry point",
            status="done",
            task_stage="done",
            final=True,
        )
        self.drain_until(
            session,
            lambda: "task t-1 open the entry point: running → done"
            in self.dialog(session),
            "the task status change never appeared",
        )
        self.daemon.push_event(
            "progress",
            project="acme",
            work="release",
            release="0.9.0",
            release_stage="finalization",
        )
        self.drain_until(
            session,
            lambda: "release stage: finalization · release 0.9.0"
            in self.dialog(session),
            "the release stage change never named its release",
        )

    def test_typing_keeps_its_row_while_live_actions_arrive(self) -> None:
        def step(index, state, detail="", ok=None):
            event = {
                "kind": "step",
                "event": "step",
                "request": "r-1",
                "step": "r-1.%d" % index,
                "actor": "project agent",
                "stage": "intake and control",
                "action": "read_file",
                "target": "app/x.py",
                "state": state,
            }
            if ok is not None:
                event["ok"] = ok
            if detail:
                event["detail"] = detail
            return {"action": event}

        steps = []
        for index in range(1, 5):
            steps.append(step(index, "running"))
            steps.append({"sleep": 0.3})
            steps.append(step(index, "completed", "read", ok=True))
        steps.extend([{"sleep": 2.0}, {"text": "done"}, {"final": {"ok": True}}])
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running"},
            "say": steps,
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 30))
        session.submit("do the work")
        self.assertTrue(
            wait_for(lambda: "read_file" in self.drawn(), timeout=5.0),
            self.drawn(),
        )
        rows = [row.rstrip() for row in self.drawn().splitlines()]
        prompt = max(
            index for index, row in enumerate(rows) if "forgel>" in row
        )
        typed = "TypingWhileWorkRuns"
        for index, character in enumerate(typed, 1):
            session.dispatch(Key("char", character))
            row = "".join(self.screen.display.rows[prompt]).rstrip()
            self.assertIn(typed[:index], row)
            time.sleep(0.005)
        self.assertTrue(session.wait_for_idle(15.0), self.drawn())


class FeedEventShapeTest(FeedCase):
    def test_a_task_progress_report_names_the_task_in_the_frames_task_field(self):
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        # The frame carries another identifier beside the task it moves: the
        # task named in its own field is the one the owner already saw.
        self.daemon.push_event(
            "progress",
            project="acme",
            work="task",
            id="release-9",
            task="t-1",
            title="open the entry point",
            stage="done",
            task_stage="review",
            final=True,
        )
        self.drain_until(
            session,
            lambda: "task t-1 open the entry point: running → done"
            in self.dialog(session),
            "the task change never named the task the owner saw",
        )
        self.assertNotIn("release-9", self.dialog(session))

    def test_a_task_report_naming_only_its_title_moves_the_task_already_shown(self):
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        self.daemon.push_event(
            "progress",
            project="acme",
            work="task",
            title="open the entry point",
            status="done",
        )
        self.drain_until(
            session,
            lambda: "task t-1 open the entry point: running → done"
            in self.dialog(session),
            "the task reported by its title never moved the task already shown",
        )

    def test_a_step_report_on_the_feed_is_shown_as_an_action(self):
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(96, 34))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        self.daemon.push_event(
            "step",
            project="acme",
            actor="project agent",
            action="read_file",
            target="src/app.py",
            state="running",
        )
        self.drain_until(
            session,
            lambda: any(
                "src/app.py" in entry
                and entry.splitlines()[0].endswith("running")
                for entry in self.drawn_actions()
            ),
            "the step report never reached the drawn screen:\n%s" % self.drawn(),
        )
        self.daemon.push_event(
            "step",
            project="acme",
            actor="project agent",
            action="read_file",
            target="src/app.py",
            state="completed",
            detail="read 4 lines",
        )
        self.drain_until(
            session,
            lambda: any(
                "src/app.py" in entry.splitlines()[0]
                and entry.splitlines()[0].endswith("done")
                for entry in self.drawn_actions()
            ),
            "the finished step never settled:\n%s" % self.drawn(),
        )
        settled = [
            entry for entry in self.drawn_actions() if "src/app.py" in entry
        ]
        self.assertEqual(len(settled), 1, self.drawn())
        self.assertIn("read 4 lines", settled[0])

    def test_a_release_stage_on_another_event_names_its_release(self):
        state = {
            "project": "acme",
            "tasks": [],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: session.feed_projects.get("acme") is not None,
            "the opening snapshot never arrived",
        )
        self.daemon.push_event(
            "release",
            project="acme",
            work="release",
            release="0.9.0",
            release_stage="finalization",
        )
        self.drain_until(
            session,
            lambda: "release stage: finalization · release 0.9.0"
            in self.dialog(session),
            "the release stage change never named its release",
        )

    def test_a_quiet_report_settles_the_projects_action_whatever_its_label(self):
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        # The action's report names the work it belongs to beside the project.
        self.daemon.push_event(
            "activity",
            id="a-quiet",
            state="running",
            project="acme",
            title="the checks task",
            actor="coder",
            action="edit",
            target="src/quiet.py",
        )
        self.drain_until(
            session,
            lambda: any(
                "src/quiet.py" in entry
                and entry.splitlines()[0].endswith("running")
                for entry in self.actions(session)
            ),
            "the running action never appeared",
        )
        self.daemon.push_event("idle", project="acme")
        self.drain_until(
            session,
            lambda: any(
                "src/quiet.py" in entry
                and entry.splitlines()[0].endswith("not completed")
                for entry in self.actions(session)
            ),
            "the quiet report never settled the project's action",
        )


class ProjectNameScopeTest(FeedCase):
    def test_a_report_naming_the_project_by_its_readable_name_belongs_to_it(self):
        state = {
            "project": "acme",
            "projects": [{"id": "acme", "name": "acme work"}],
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        # The work reports an action naming the project by the readable name
        # the snapshot gave it: it belongs to the project this session is on.
        self.daemon.push_event(
            "activity",
            id="a-named",
            state="running",
            project="acme work",
            actor="coder",
            action="edit",
            target="src/named.py",
        )
        self.drain_until(
            session,
            lambda: any(
                "src/named.py" in entry
                and entry.splitlines()[0].endswith("running")
                for entry in self.actions(session)
            ),
            "the report naming the project by its readable name never appeared",
        )
        self.assertTrue(
            session.message_shown(
                stream.Event(stream.TEXT, {"text": "x"}, projects=("acme work",))
            )
        )
        self.assertFalse(
            session.message_shown(
                stream.Event(stream.TEXT, {"text": "x"}, projects=("other",))
            )
        )


class DeferredActionTest(FeedCase):
    def test_a_settled_action_stays_visible_while_the_answer_text_grows(self):
        def step(action, state, detail="", ok=None):
            event = {
                "kind": "step",
                "event": "step",
                "request": "r-1",
                "step": "r-1.1",
                "actor": "project agent",
                "stage": "intake and control",
                "action": action,
                "target": "src/deferred.py",
                "state": state,
            }
            if ok is not None:
                event["ok"] = ok
            if detail:
                event["detail"] = detail
            return {"action": event}

        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
            "say": [
                step("edit", "running"),
                {"text": "part one of the answer"},
                {"sleep": 0.2},
                step("edit", "completed", "edited 2 lines", ok=True),
                {"sleep": 0.5},
                {"text": " and part two"},
                {"sleep": 0.2},
                {"final": {"ok": True}},
            ],
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 32))
        session.submit("do the work")
        self.assertTrue(
            wait_for(
                lambda: any(
                    "src/deferred.py" in entry
                    and entry.splitlines()[0].endswith("done")
                    and "edited 2 lines" in entry
                    for entry in self.drawn_actions()
                ),
                timeout=5.0,
            ),
            "the settled action never showed while the answer was still growing:\n%s"
            % self.drawn(),
        )
        self.assertIn("part one of the answer", self.drawn())
        self.assertTrue(session.wait_for_idle(15.0), self.drawn())
        time.sleep(0.2)
        session.paint()
        final = self.drawn()
        self.assertIn("part one of the answer", final)
        self.assertIn("part two", final)
        self.assertEqual(final.count("src/deferred.py"), 1, final)
        settled = [
            entry for entry in self.drawn_actions() if "src/deferred.py" in entry
        ]
        self.assertEqual(len(settled), 1, final)
        self.assertTrue(settled[0].splitlines()[0].endswith("done"), settled[0])


ACTION_ENTRY_ROW = re.compile(
    r"^\s*•\s*(?P<tool>\S+)\s+(?P<target>.*?)\s{2,}"
    r"(?P<state>running|completed|done|failed)\s*$"
)


class TerminalActionShapeTest(FeedCase):
    def test_request_step_rows_read_as_the_terminal_parses_them(self):
        def step(target, action, state, detail="", ok=None, ident="r-1.1"):
            event = {
                "kind": "step",
                "event": "step",
                "step": ident,
                "actor": "project agent",
                "stage": "intake and control",
                "action": action,
                "target": target,
                "state": state,
            }
            if ok is not None:
                event["ok"] = ok
            if detail:
                event["detail"] = detail
            return {"action": event}

        state = {
            "project": "acme",
            "tasks": [],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
            "say": [
                step("app/notes/a.txt", "read_file", "running", "opening a.txt"),
                {"sleep": 0.4},
                step(
                    "app/notes/a.txt",
                    "read_file",
                    "completed",
                    "read 12 bytes",
                    ok=True,
                ),
                {"sleep": 0.2},
                {"final": {"ok": True}},
            ],
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 30))
        session.submit("look at the notes")
        self.assertTrue(
            wait_for(
                lambda: any(
                    match
                    and match.group("tool") == "read_file"
                    and match.group("target").startswith("app/notes/")
                    and match.group("state") == "running"
                    for match in (
                        ACTION_ENTRY_ROW.match(row)
                        for row in self.drawn().splitlines()
                    )
                ),
                timeout=5.0,
            ),
            "no running action entry row reached the screen:\n%s" % self.drawn(),
        )
        self.assertIn("opening a.txt", self.drawn())
        self.assertTrue(session.wait_for_idle(15.0), self.drawn())
        time.sleep(0.1)
        rows = self.drawn().splitlines()
        settled = [
            match
            for match in (ACTION_ENTRY_ROW.match(row) for row in rows)
            if match and match.group("tool") == "read_file"
        ]
        self.assertEqual(len(settled), 1, self.drawn())
        self.assertEqual(settled[0].group("state"), "done", self.drawn())
        self.assertIn("read 12 bytes", self.drawn())

    def test_real_tool_records_show_running_and_settle_distinct_actions(self):
        def record(kind, ident, tool, state, target, **extra):
            payload = {
                "kind": kind,
                "id": ident,
                "tool": tool,
                "state": state,
                "target": target,
            }
            payload.update(extra)
            return {"action": payload}

        first = "app/fixture_notes/for_the_owner/written_for_the_activity_view.txt"
        state = {
            "project": "acme",
            "tasks": [],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
            "say": [
                record("tool", "say.1", "read_file", "started", first),
                {"sleep": 0.4},
                record("tool_result", "say.1", "read_file", "completed", first),
                {"sleep": 0.1},
                record("tool", "say.2", "write_file", "started", "app/locked.txt"),
                record(
                    "tool_result",
                    "say.2",
                    "write_file",
                    "completed",
                    "app/locked.txt",
                    error={"code": "locked", "message": "the file is locked"},
                ),
                {"sleep": 0.1},
                record("tool", "say.3", "read_file", "started", "app/same.txt"),
                record(
                    "tool_result", "say.3", "read_file", "completed", "app/same.txt"
                ),
                record("tool", "say.4", "read_file", "started", "app/same.txt"),
                record(
                    "tool_result", "say.4", "read_file", "completed", "app/same.txt"
                ),
                {"sleep": 0.1},
                {"final": {"ok": True}},
            ],
        }
        session = self.start(state, project="acme", drawn=True, size=(110, 30))
        session.submit("look at the notes")

        def running_row() -> bool:
            return any(
                match
                and match.group("tool") == "read_file"
                and match.group("target").startswith("app/fixture_notes/")
                and match.group("state") == "running"
                for match in (
                    ACTION_ENTRY_ROW.match(row.rstrip())
                    for row in self.drawn().splitlines()
                )
            )

        self.assertTrue(
            wait_for(running_row, timeout=5.0),
            "no running action row reached the screen:\n%s" % self.drawn(),
        )
        self.assertTrue(session.wait_for_idle(15.0), self.drawn())
        time.sleep(0.1)
        session.paint()
        rows = [
            match
            for match in (
                ACTION_ENTRY_ROW.match(row.rstrip())
                for row in self.drawn().splitlines()
            )
            if match
        ]
        settled_read = [
            match
            for match in rows
            if match.group("tool") == "read_file"
            and match.group("target").startswith("app/fixture_notes/")
        ]
        self.assertEqual(len(settled_read), 1, self.drawn())
        self.assertEqual(settled_read[0].group("state"), "done")
        failed_write = [
            match for match in rows if match.group("tool") == "write_file"
        ]
        self.assertEqual(len(failed_write), 1, self.drawn())
        self.assertEqual(failed_write[0].group("state"), "failed")
        self.assertIn("the file is locked", self.drawn())
        # Two distinct actions on the same target settle as their own entries.
        same = [
            match
            for match in rows
            if match.group("tool") == "read_file"
            and match.group("target") == "app/same.txt"
        ]
        self.assertEqual(len(same), 2, self.drawn())
        self.assertEqual([match.group("state") for match in same], ["done", "done"])
        self.assertNotIn("running", "\n".join(
            match.group(0) for match in rows
        ))

    def test_a_stream_retry_names_the_action_it_repeats_by_action_and_target(self):
        def record(kind, ident, state, **extra):
            payload = {
                "kind": kind,
                "id": ident,
                "tool": "read_file",
                "state": state,
                "target": "app/retry.py",
            }
            payload.update(extra)
            return {"action": payload}

        state = {
            "project": "acme",
            "tasks": [],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
            "say": [
                record("tool", "say.1", "started"),
                record("tool_result", "say.1", "completed"),
                record("tool", "say.2", "started", retry_of="say.1"),
                record("tool_result", "say.2", "completed", retry_of="say.1"),
                {"final": {"ok": True}},
            ],
        }
        session = self.start(state, project="acme", drawn=True, size=(110, 30))
        session.submit("read it")
        self.assertTrue(session.wait_for_idle(15.0), self.drawn())
        time.sleep(0.1)
        session.paint()
        shown = self.drawn()
        self.assertIn("retry of read_file app/retry.py", shown)
        self.assertNotIn("retry of say.1", shown)
        entries = self.drawn_actions()
        retried = [entry for entry in entries if "app/retry.py" in entry]
        self.assertEqual(len(retried), 2, shown)

    def test_a_reused_identifier_names_the_second_action_on_its_own_entry(self):
        state = {
            "project": "acme",
            "tasks": [],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
            "say": [
                {
                    "action": {
                        "kind": "step",
                        "event": "step",
                        "step": "r-1.1",
                        "action": "read_file",
                        "target": "app/one.txt",
                        "state": "running",
                    }
                },
                {
                    "action": {
                        "kind": "step",
                        "event": "step",
                        "step": "r-1.1",
                        "action": "search_files",
                        "target": "app/two",
                        "state": "running",
                    }
                },
                {"sleep": 0.2},
                {"final": {"ok": True}},
            ],
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 30))
        session.submit("look around")
        self.assertTrue(
            wait_for(
                lambda: "app/one.txt" in self.drawn()
                and "app/two" in self.drawn(),
                timeout=5.0,
            ),
            "two different actions sharing one identifier collapsed:\n%s"
            % self.drawn(),
        )
        self.assertTrue(session.wait_for_idle(15.0), self.drawn())
        time.sleep(0.1)
        self.assertIn("app/one.txt", self.drawn())
        self.assertIn("app/two", self.drawn())

    def test_a_step_report_without_a_kind_field_is_still_an_action(self):
        started = stream.classify(
            {
                "event": "step",
                "action": "read_file",
                "target": "app/x.py",
                "state": "running",
                "ok": True,
                "detail": "opening x.py",
                "actor": "project agent",
            }
        )
        self.assertIsNotNone(started)
        self.assertEqual(started.kind, stream.ACTION)
        self.assertEqual(started.data["outcome"], screen.ACTION_STARTED)
        self.assertEqual(started.data["name"], "read_file")
        self.assertEqual(started.data["target"], "app/x.py")
        self.assertEqual(started.data["progress"], "opening x.py")
        done = stream.classify(
            {
                "event": "step",
                "action": "read_file",
                "target": "app/x.py",
                "state": "completed",
                "ok": True,
                "detail": "read 3 lines",
                "actor": "project agent",
            }
        )
        self.assertIsNotNone(done)
        self.assertEqual(done.data["outcome"], screen.ACTION_DONE)
        self.assertEqual(done.data["result"], "read 3 lines")

    def test_a_task_status_change_carried_as_a_task_object_shows_the_arrow_row(self):
        state = {
            "project": "acme",
            "tasks": [
                {
                    "id": "20260102000004_checks-task",
                    "state": "running",
                    "title": "the checks task",
                }
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: 20260102000004" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        session.apply_feed_event(
            {
                "event": "progress",
                "project": "acme",
                "work": "task",
                "task": {
                    "id": "20260102000004_checks-task",
                    "title": "the checks task",
                    "state": "done",
                },
            }
        )
        self.drain_until(
            session,
            lambda: "20260102000004_checks-task the checks task: running → done"
            in self.dialog(session),
            "the task change carried as a task object never appeared",
        )
        row = next(
            line
            for line in session.composition.conversation(160)
            if "20260102000004_checks-task" in line
        )
        self.assertRegex(row, r"^\s*▸\s*task\b.*→")
        self.assertIn("20260102000004_checks-task", row)
        self.assertIn("done", row)

    def test_a_task_report_naming_the_task_by_its_title_in_the_task_field_moves_it(self):
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        self.daemon.push_event(
            "progress",
            project="acme",
            work="task",
            task="open the entry point",
            id="another-identifier",
            status="done",
            title="open the entry point",
        )
        self.drain_until(
            session,
            lambda: "t-1 open the entry point: running → done" in self.dialog(session),
            "the task named by its title in the task field never moved",
        )

    def test_the_real_task_progress_report_shows_the_arrow_row_in_the_main_area(self):
        task_id = "20260102000004_checks-task"
        state = {
            "project": "acme",
            "tasks": [
                {
                    "id": task_id,
                    "state": "running",
                    "title": "the checks task",
                    "stage": "implementing the change",
                }
            ],
            "release": {
                "version": "the live activity release",
                "state": "running",
                "stage": "finalizing",
            },
        }
        session = self.start(state, project="acme", drawn=True, size=(110, 40))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: %s" % task_id in row for row in session.section),
            "the opening snapshot never arrived",
        )
        # A later snapshot without tasks leaves the transition comparison
        # anchored on the task state the session already saw.
        session.apply_feed_snapshot(
            {
                "project": "acme",
                "tasks": [],
                "release": {"version": "the live activity release", "state": "running"},
            }
        )
        self.daemon.push_event(
            "progress",
            work="task",
            project="acme",
            release="the live activity release",
            task=task_id,
            id=task_id,
            title="the checks task",
            stage="done",
            task_stage="running the quality checks",
            final=True,
        )
        self.drain_until(
            session,
            lambda: any(
                re.match(r"^\s*▸\s*task\b", row)
                and "→" in row
                and task_id in row
                and "done" in row
                for row in self.drawn().splitlines()
            ),
            "the real task progress report never reached the main area:\n%s"
            % self.drawn(),
        )
        row = next(
            line
            for line in self.drawn().splitlines()
            if "→" in line and task_id in line
        )
        self.assertIn("running → done", row)
        self.assertIn("the checks task", row)


class OpeningScreenTopTest(unittest.TestCase):
    def test_the_identity_stands_at_the_top_and_the_state_lands_below_it(self):
        import tests.test_startup_history as startup

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        os.environ.clear()
        os.environ.update({"TERM": "xterm-256color"})
        state = {
            "project": {"id": "acme", "name": "acme"},
            "tasks": [
                {"id": "t-1", "state": "done", "title": "first"},
                {"id": "t-2", "state": "done", "title": "second"},
                {"id": "t-3", "state": "done", "title": "third"},
                {"id": "t-4", "state": "queued", "title": "fourth"},
            ],
            "release": None,
        }
        daemon = start_daemon(self, home / "engine-home", handler=state_handler(state))
        os.environ["FORGEL_HOME"] = str(daemon.home)
        workspace = home / "ws"
        workspace.mkdir()
        transcript = startup.Transcript(
            home / "session" / "conversations", str(workspace)
        )
        transcript.sync(startup.turns(16))
        out = startup.Screen(100, 50)
        session = interactive.InteractiveSession(
            Engine(str(home / "forgel")),
            Session(home / "session" / "session.json"),
            out,
            out,
            terminal=Terminal(out, out, size=(100, 50)),
            place=str(workspace),
        )
        self.addCleanup(close_session, session)
        session.engine_version = "0.9.0"
        session.resolve_active_project()
        session.paint()
        rows = out.rows()
        self.assertEqual(rows[0], interactive.LOGO[0])
        session.refresh(quiet=True)
        session.paint()
        rows = out.rows()
        visible = "\n".join(rows)
        self.assertEqual(rows[0], interactive.LOGO[0], visible)
        for line in interactive.LOGO:
            self.assertIn(line, visible)
        self.assertIn("Forgel Code %s" % interactive.__version__, visible)
        self.assertIn("Engine 0.9.0", visible)
        self.assertIn(interactive.PROMPT, visible)
        self.assertEqual(sum(row.startswith(screen.INPUT_TOP_LEFT) for row in rows), 1)
        self.assertEqual(
            sum(row.startswith(screen.INPUT_BOTTOM_LEFT) for row in rows), 1
        )
        raw = out.getvalue()
        for region in ("project", "tasks", "work", "input"):
            code = "\x1b[%sm" % screen.REGION_CODES[region]
            self.assertIn(code, raw, region)
        self.assertNotIn("question 00", visible)
        self.assertGreater(len(startup.history_rows(rows)), 0)

    def test_the_long_opening_history_stands_below_the_identity_on_50_rows(self):
        import tests.test_startup_history as startup

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        os.environ.clear()
        os.environ.update({"TERM": "xterm-256color"})
        state = {
            "project": {"id": "acme", "name": "acme"},
            "tasks": [
                {"id": "t-1", "state": "done", "title": "first"},
                {"id": "t-2", "state": "queued", "title": "second"},
            ],
            "release": None,
        }
        daemon = start_daemon(self, home / "engine-home", handler=state_handler(state))
        os.environ["FORGEL_HOME"] = str(daemon.home)
        workspace = home / "ws"
        workspace.mkdir()
        transcript = startup.Transcript(
            home / "session" / "conversations", str(workspace)
        )
        transcript.sync(startup.turns(16))
        out = startup.Screen(100, 50)
        session = interactive.InteractiveSession(
            Engine(str(home / "forgel")),
            Session(home / "session" / "session.json"),
            out,
            out,
            terminal=Terminal(out, out, size=(100, 50)),
            place=str(workspace),
        )
        self.addCleanup(close_session, session)
        session.engine_version = "0.9.0"
        session.resolve_active_project()
        session.paint()
        session.refresh(quiet=True)
        session.paint()
        rows = out.rows()
        visible = "\n".join(rows)
        self.assertEqual(rows[0], interactive.LOGO[0], visible)
        logo_rows = list(interactive.LOGO)
        self.assertEqual(rows[: len(logo_rows)], logo_rows, visible)
        self.assertEqual(rows[len(logo_rows)], "Forgel Code %s" % interactive.__version__)
        self.assertEqual(rows[len(logo_rows) + 1], "Engine 0.9.0")
        history = startup.history_rows(rows)
        self.assertGreater(len(history), 0, visible)
        answers = [row for row in history if row.startswith("answer ")]
        self.assertGreater(len(answers), 0, visible)
        self.assertLess(len(answers), 16, visible)
        self.assertTrue(any(row.startswith("you question") for row in history))
        self.assertIn("question 00", "\n".join(out.display.history))
        self.assertIn(interactive.PROMPT, visible)
        self.assertEqual(sum(row.startswith(screen.INPUT_TOP_LEFT) for row in rows), 1)
        self.assertEqual(sum(row.startswith(screen.INPUT_BOTTOM_LEFT) for row in rows), 1)
        raw = out.getvalue()
        for region in ("project", "tasks", "work", "input"):
            self.assertIn("\x1b[%sm" % screen.REGION_CODES[region], raw, region)


class TaskProgressShapeTest(FeedCase):
    def test_task_progress_counts_and_stage_show_the_task_transition(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "the checks task"},
                {"id": "t-2", "state": "queued", "title": "tern"},
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        self.daemon.push_event(
            "progress",
            project="acme",
            work="task",
            id="t-2",
            task="t-2",
            title="tern",
            stage="done",
            task_stage="implementing the change",
            tasks={"finished": 1, "total": 4},
        )
        self.drain_until(
            session,
            lambda: "task t-2 tern: queued → done" in self.dialog(session),
            "the task status change never appeared with the new status in stage",
        )
        # The count object under ``tasks`` never replaced the project's task
        # list, so the two-line section keeps naming its work.
        keys = [interactive.task_key(entry) for entry in session.work_entries]
        self.assertIn("t-1", keys)
        self.assertIn("t-2", keys)

    def test_task_progress_with_old_status_and_new_stage_reads_stage(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "the checks task"},
                {"id": "t-2", "state": "running", "title": "tern"},
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        self.daemon.push_event(
            "progress",
            project="acme",
            work="task",
            id="t-2",
            task="t-2",
            title="tern",
            status="running",
            stage="done",
            task_stage="implementing the change",
        )
        self.drain_until(
            session,
            lambda: "task t-2 tern: running → done" in self.dialog(session),
            "the new status in stage never reached the task transition",
        )


class PairedActionTest(FeedCase):
    @staticmethod
    def feed(ident, action, state, detail="", target="app/notes.txt"):
        return {
            "id": ident,
            "state": state,
            "project": "acme",
            "actor": "project agent",
            "stage": "intake and control",
            "action": action,
            "target": target,
            "detail": detail,
            "work": "task",
            "work_id": "t-1",
        }

    def test_request_start_and_feed_completion_settle_one_entry(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "the checks task"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 34))
        session.composition.add_answer(screen.LIVE)
        session.on_event(
            stream.Event(
                stream.ACTION,
                {
                    "id": "say.1",
                    "name": "read_file",
                    "target": "app/notes.txt",
                    "outcome": screen.ACTION_STARTED,
                },
            )
        )
        session.paint()
        session.apply_feed_activity(
            self.feed("a-1", "read_file", "running", "opening"),
            "activity",
            "acme",
            "acme",
        )
        session.paint()
        entries = [
            entry
            for entry in self.drawn_actions()
            if "app/notes.txt" in entry
        ]
        self.assertEqual(len(entries), 1, self.drawn())
        self.assertTrue(entries[0].splitlines()[0].endswith("running"))
        # The completion arrives only on the live feed, under its own id.
        session.apply_feed_activity(
            self.feed("a-1", "read_file", "completed", "read 4 lines"),
            "activity",
            "acme",
            "acme",
        )
        session.composition.finish(screen.DONE)
        session.paint()
        entries = [
            entry
            for entry in self.drawn_actions()
            if "app/notes.txt" in entry
        ]
        self.assertEqual(len(entries), 1, self.drawn())
        head = entries[0].splitlines()[0]
        self.assertTrue(head.endswith("done"), head)
        self.assertIn("read 4 lines", entries[0])
        self.assertNotIn("not completed", self.drawn())

    def test_feed_start_and_request_completion_settle_one_entry(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "the checks task"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 34))
        session.composition.add_answer(screen.LIVE)
        session.apply_feed_activity(
            self.feed("a-2", "search_files", "running", "searching"),
            "activity",
            "acme",
            "acme",
        )
        session.on_event(
            stream.Event(
                stream.ACTION,
                {
                    "id": "say.2",
                    "name": "search_files",
                    "target": "app/notes.txt",
                    "outcome": screen.ACTION_STARTED,
                },
            )
        )
        # A progress record naming only the action's identifier settles it.
        event = stream.classify(
            {
                "kind": "progress",
                "step": "say.2",
                "state": "completed",
                "detail": "found 2 files",
            }
        )
        self.assertIsNotNone(event)
        session.on_event(event)
        session.composition.finish(screen.DONE)
        session.paint()
        entries = [
            entry
            for entry in self.drawn_actions()
            if "app/notes.txt" in entry
        ]
        self.assertEqual(len(entries), 1, self.drawn())
        head = entries[0].splitlines()[0]
        self.assertTrue(head.endswith("done"), head)
        self.assertIn("found 2 files", entries[0])


class SettledDuringTextTest(FeedCase):
    def test_a_settling_action_enters_the_journal_at_once_while_text_grows(
        self,
    ) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "the checks task"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 34))
        session.composition.add_answer(screen.LIVE)
        session.composition.append_text("the answer starts here ")
        session.on_event(
            stream.Event(
                stream.ACTION,
                {
                    "id": "say.5",
                    "name": "edit",
                    "target": "src/live.py",
                    "outcome": screen.ACTION_STARTED,
                },
            )
        )
        session.composition.append_text("and keeps growing")
        session.paint()
        session.on_event(
            stream.Event(
                stream.ACTION,
                {
                    "id": "say.5",
                    "outcome": screen.ACTION_DONE,
                    "result": "edited 3 lines",
                },
            )
        )
        session.paint()
        shown = self.drawn()
        entries = [
            entry for entry in self.drawn_actions() if "src/live.py" in entry
        ]
        self.assertEqual(len(entries), 1, shown)
        self.assertTrue(entries[0].splitlines()[0].endswith("done"), shown)
        self.assertIn("edited 3 lines", entries[0])
        self.assertIn("the answer starts here", shown)
        self.assertIn("and keeps growing", shown)
        self.assertLess(
            shown.index("and keeps growing"),
            shown.index("src/live.py"),
        )
        self.assertEqual(session.composition.running_actions(), [], shown)
        session.composition.append_text(" and then ends")
        session.composition.finish(screen.DONE)
        session.paint()
        final = self.drawn()
        self.assertEqual(final.count("src/live.py"), 1, final)
        self.assertLess(
            final.index("and keeps growing"),
            final.index("src/live.py"),
        )
        self.assertLess(
            final.index("src/live.py"),
            final.index("and then ends"),
        )

    def test_a_stale_running_repeat_of_a_settled_action_adds_nothing(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "the checks task"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 34))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        shared = {
            "project": "acme",
            "actor": "project agent",
            "stage": "intake and control",
            "action": "read_file",
            "target": "app/notes.txt",
            "work": "task",
            "work_id": "t-1",
        }
        self.daemon.push_event("activity", id="a-1", state="running", **shared)
        self.daemon.push_event(
            "activity", id="a-1", state="completed", detail="read 2 lines", **shared
        )
        self.drain_until(
            session,
            lambda: any(
                "app/notes.txt" in entry
                and entry.splitlines()[0].endswith("done")
                for entry in self.drawn_actions()
            ),
            "the action never settled",
        )
        before = self.drawn()
        # A stale running report of the same settled action changes nothing and
        # opens no further entry.
        self.daemon.push_event(
            "activity", id="a-1", state="running", **shared
        )
        for _ in range(20):
            session.drain_work_feed()
            time.sleep(0.02)
        self.assertEqual(self.drawn(), before)
        self.assertEqual(len(self.drawn_actions()), 1, self.drawn())
        self.assertNotIn("retry of", self.drawn())

    def test_a_further_action_with_a_new_identifier_opens_its_own_entry(self):
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "the checks task"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 34))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        shared = {
            "project": "acme",
            "actor": "project agent",
            "stage": "intake and control",
            "action": "answer the owner",
            "target": "terminal e2e",
            "work": "task",
            "work_id": "t-1",
        }
        self.daemon.push_event("activity", id="a-1", state="running", **shared)
        self.daemon.push_event("activity", id="a-1", state="completed", **shared)
        self.drain_until(
            session,
            lambda: len(self.drawn_actions()) == 1,
            "the first action never reached the drawn screen",
        )
        self.daemon.push_event("activity", id="a-2", state="running", **shared)
        self.drain_until(
            session,
            lambda: any(
                entry.splitlines()[0].endswith("running")
                for entry in self.drawn_actions()
            ),
            "the further action never appeared as running",
        )
        self.daemon.push_event("activity", id="a-2", state="completed", **shared)
        self.drain_until(
            session,
            lambda: len(self.drawn_actions()) == 2
            and all(
                entry.splitlines()[0].endswith("done")
                for entry in self.drawn_actions()
            ),
            "the further action never settled as its own entry",
        )
        self.assertEqual(len(self.drawn_actions()), 2, self.drawn())


class LateFeedCompletionTest(FeedCase):
    def test_a_feed_completion_after_the_result_settles_its_action_once(self):
        holder: dict = {}

        def handler(request):
            name = request.name
            if name == "project-for":
                request.result(
                    {"ok": True, "project": {"id": "acme", "name": "acme"}}
                )
            elif name == "tasks":
                request.result(
                    {
                        "ok": True,
                        "tasks": [
                            {
                                "id": "t-1",
                                "status": "running",
                                "title": "the checks task",
                                "stage": "coding",
                            }
                        ],
                    }
                )
            elif name == "status":
                request.result(
                    {
                        "ok": True,
                        "release": {
                            "version": "0.9.0",
                            "title": "the release",
                            "status": "running",
                            "stage": "execution",
                        },
                    }
                )
            elif name == "projects":
                request.result({"ok": True, "projects": [], "text": ""})
            elif name == "session":
                request.result({"ok": True, "project": "acme", "questions": []})
            elif name == "say":
                request.output(
                    {
                        "kind": "step",
                        "event": "step",
                        "step": "say.1",
                        "actor": "project agent",
                        "stage": "intake and control",
                        "action": "read_file",
                        "target": "app/notes.txt",
                        "state": "started",
                    }
                )

                def report_outcome() -> None:
                    time.sleep(0.2)
                    shared = {
                        "id": "a-1",
                        "project": "acme",
                        "actor": "project agent",
                        "stage": "intake and control",
                        "action": "read_file",
                        "target": "app/notes.txt",
                        "work": "task",
                        "work_id": "t-1",
                    }
                    holder["daemon"].push_event(
                        "activity", state="running", detail="opening", **shared
                    )
                    holder["daemon"].push_event(
                        "activity",
                        state="completed",
                        detail="read 5 lines",
                        **shared,
                    )

                threading.Thread(target=report_outcome, daemon=True).start()
                request.output(
                    {"kind": "text", "text": "the answer", "project": "acme"}
                )
                request.result({"ok": True})
            else:
                request.result({"ok": True})
            return True

        self.daemon = start_daemon(
            self, self.home / "engine-home", handler=handler
        )
        holder["daemon"] = self.daemon
        os.environ.clear()
        os.environ.update(self.previous)
        os.environ.update(
            {
                "NO_COLOR": "1",
                "FORGEL_HOME": str(self.daemon.home),
                "FORGEL_CODE_HOME": str(self.home / "session"),
                "FORGEL_CODE_NO_DAEMON": "1",
            }
        )
        self.screen = Screen(100, 40)
        session = interactive.InteractiveSession(
            Engine("forgel"),
            Session(self.home / "session" / "session.json"),
            self.screen,
            self.screen,
            terminal=Terminal(self.screen, self.screen, size=(100, 40)),
        )
        self.addCleanup(close_session, session)
        session.project = "acme"
        session.origin = interactive.SELECTION
        session.engine_version = "0.24.0"
        session.submit("read the notes")
        self.assertTrue(session.wait_for_idle(15.0), self.drawn())
        time.sleep(0.15)
        session.paint()
        shown = self.drawn()
        entries = [
            entry for entry in self.drawn_actions() if "app/notes.txt" in entry
        ]
        self.assertEqual(len(entries), 1, shown)
        self.assertTrue(entries[0].splitlines()[0].endswith("done"), shown)
        self.assertIn("read 5 lines", entries[0])
        self.assertNotIn("not completed", shown)


class VisibleActionRowTest(FeedCase):
    def test_a_long_target_keeps_one_row_and_the_state_word_last(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "the checks task"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 40))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        target = "app/fixture_notes/for_the_owner/" + "deeply_nested/" * 8 + "note.txt"
        shared = {
            "project": "acme",
            "actor": "project agent",
            "stage": "coding",
            "action": "read_file",
            "target": target,
            "work": "task",
            "work_id": "t-1",
        }
        self.daemon.push_event("activity", id="a-1", state="running", **shared)
        self.daemon.push_event(
            "activity", id="a-1", state="completed", detail="read 4 lines", **shared
        )
        self.drain_until(
            session,
            lambda: any(
                "read_file" in row and row.rstrip().endswith("done")
                for row in self.visible()
            ),
            "the settled action row never reached the visible screen:\n%s"
            % "\n".join(self.visible()),
        )
        rows = self.visible()
        matched = [
            (index, ACTION_ENTRY_ROW.match(row))
            for index, row in enumerate(rows)
            if ACTION_ENTRY_ROW.match(row)
        ]
        self.assertEqual(len(matched), 1, "\n".join(rows))
        index, match = matched[0]
        self.assertEqual(match.group("tool"), "read_file")
        self.assertEqual(match.group("state"), "done")
        self.assertTrue(match.group("target"))
        row = rows[index]
        # The row never fills the display, so no terminal lays it out again as
        # a wrapped row, and the state word stays its last token.
        self.assertLess(screen.visible_width(row), 100, row)
        self.assertTrue(row.rstrip().endswith("done"), row)
        attribution = rows[index + 1]
        self.assertIn("read 4 lines", attribution)
        self.assertLess(screen.visible_width(attribution), 100, attribution)

    def visible(self) -> list:
        return ["".join(row).rstrip() for row in self.screen.display.rows]


class OutcomePairingTest(FeedCase):
    def test_an_outcome_with_another_identifier_settles_the_running_action(self):
        state = {
            "project": "acme",
            "tasks": [],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 32))
        session.composition.add_answer(screen.LIVE)
        session.on_event(
            stream.Event(
                stream.ACTION,
                {
                    "id": "say.1",
                    "name": "read_file",
                    "target": "app/notes.txt",
                    "outcome": screen.ACTION_STARTED,
                },
            )
        )
        session.paint()
        self.assertIn("running", self.drawn())
        session.on_event(
            stream.Event(
                stream.ACTION,
                {
                    "id": "call-9",
                    "name": "read_file",
                    "target": "app/notes.txt",
                    "outcome": screen.ACTION_DONE,
                    "result": "read 3 lines",
                },
            )
        )
        session.composition.finish(screen.DONE)
        session.paint()
        entries = [
            entry for entry in self.drawn_actions() if "app/notes.txt" in entry
        ]
        self.assertEqual(len(entries), 1, self.drawn())
        self.assertTrue(entries[0].splitlines()[0].endswith("done"), self.drawn())
        self.assertIn("read 3 lines", entries[0])
        self.assertNotIn("not completed", self.drawn())
        self.assertNotIn("running", self.drawn())


class IndicatorLiveWorkTest(FeedCase):
    def test_the_indicator_names_the_live_work_action_while_a_request_runs(self):
        state = {
            "project": "acme",
            "tasks": [],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
            "say": [{"sleep": 1.2}, {"text": "the answer"}, {"final": {"ok": True}}],
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 40))
        session.start_work_feed()
        time.sleep(0.2)
        session.drain_work_feed()
        session.submit("look at the notes")
        started = time.monotonic()
        shown = ""
        while time.monotonic() - started < 0.8:
            self.daemon.push_event(
                "activity",
                project="acme",
                id="a-1",
                state="running",
                actor="project agent",
                stage="coding",
                action="read_file",
                target="app/notes/a.txt",
                work="task",
            )
            session.drain_work_feed()
            session.paint()
            shown = "\n".join(self.visible())
            if "read_file app/notes/a.txt" in shown:
                break
            time.sleep(0.05)
        self.assertIn("read_file app/notes/a.txt", shown)
        self.assertNotIn("working on the request", shown)
        session.wait_for_idle(10.0)

    def visible(self) -> list:
        return ["".join(row).rstrip() for row in self.screen.display.rows]


class RequestStreamWorkProgressTest(FeedCase):
    def test_a_task_progress_on_the_request_stream_shows_the_arrow_once(self):
        state = {
            "project": "acme",
            "tasks": [
                {
                    "id": "t-1",
                    "state": "running",
                    "title": "the checks task",
                    "stage": "implementing the change",
                }
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 34))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        event = stream.classify(
            {
                "kind": "progress",
                "event": "progress",
                "project": "acme",
                "work": "task",
                "id": "t-1",
                "task": "t-1",
                "title": "the checks task",
                "stage": "done",
                "task_stage": "running the quality checks",
                "tasks": {"finished": 1, "total": 1},
            }
        )
        self.assertIsNotNone(event)
        self.assertEqual(event.kind, stream.WORK)
        session.apply_work_report(event.data)
        # The same report arriving again on the work feed adds nothing.
        session.apply_work_report(event.data)
        session.paint()
        rows = [row for row in self.drawn().splitlines() if row.startswith("▸")]
        transitions = [row for row in rows if "running → done" in row]
        self.assertEqual(len(transitions), 1, self.drawn())
        self.assertIn("t-1", transitions[0])
        self.assertIn("done", transitions[0])


class OpeningStateAfterFirstPaintTest(unittest.TestCase):
    def test_the_logo_stays_the_first_visible_row_when_the_state_lands(self):
        import tests.test_startup_history as startup

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        os.environ.clear()
        os.environ.update({"TERM": "xterm-256color"})
        state = {
            "project": {"id": "acme", "name": "acme"},
            "tasks": [
                {"id": "t-1", "state": "done", "title": "first"},
                {"id": "t-2", "state": "done", "title": "second"},
                {"id": "t-3", "state": "done", "title": "third"},
                {"id": "t-4", "state": "queued", "title": "fourth"},
            ],
            # A release that finished carries its last stage; it is not under
            # way, so no stage of it is reported when the session opens.
            "release": {
                "version": "0.9.0",
                "state": "published",
                "stage": "finalizing and publishing the release",
            },
        }
        daemon = start_daemon(self, home / "engine-home", handler=state_handler(state))
        os.environ["FORGEL_HOME"] = str(daemon.home)
        workspace = home / "ws"
        workspace.mkdir()
        transcript = startup.Transcript(
            home / "session" / "conversations", str(workspace)
        )
        transcript.sync(startup.turns(16))
        out = startup.Screen(100, 50)
        session = interactive.InteractiveSession(
            Engine(str(home / "forgel")),
            Session(home / "session" / "session.json"),
            out,
            out,
            terminal=Terminal(out, out, size=(100, 50)),
            place=str(workspace),
        )
        self.addCleanup(close_session, session)
        session.engine_version = "0.24.0"
        session.resolve_active_project()
        session.paint()
        self.assertEqual(out.rows()[0], interactive.LOGO[0])
        session.refresh(quiet=True)
        session.paint()
        rows = out.rows()
        visible = "\n".join(rows)
        self.assertEqual(rows[0], interactive.LOGO[0], visible)
        self.assertIn("Forgel Code %s" % interactive.__version__, visible)
        self.assertIn("Engine 0.24.0", visible)
        self.assertIn(interactive.PROMPT, visible)
        self.assertGreater(len(startup.history_rows(rows)), 0, visible)
        self.assertLess(len(startup.history_rows(rows)), 32, visible)
        self.assertNotIn("release stage:", visible)


class RequestStreamWorkProgressRegressionTest(FeedCase):
    """The request's own stream moves the work without stalling the request."""

    def test_a_task_progress_on_the_request_stream_does_not_stall_the_request(
        self,
    ) -> None:
        task_id = "20260101000104_tern-task"
        state = {
            "project": "acme",
            "tasks": [
                {
                    "id": task_id,
                    "state": "running",
                    "title": "tern",
                    "stage": "implementing the change",
                }
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
            "say": [
                {"sleep": 0.1},
                {
                    "action": {
                        "kind": "progress",
                        "event": "progress",
                        "project": "acme",
                        "release": "0.9.0",
                        "task": task_id,
                        "id": task_id,
                        "title": "tern",
                        "stage": "done",
                        "task_stage": "running the quality checks",
                        "work": "task",
                        "final": True,
                    }
                },
                {"sleep": 0.1},
                {"text": "the answer"},
                {"final": {"ok": True}},
            ],
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 40))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: %s" % task_id in row for row in session.section),
            "the opening snapshot never arrived",
        )
        session.submit("look at the work")
        self.assertTrue(
            session.wait_for_idle(10.0),
            "the request stalled behind the work it reported:\n%s" % self.drawn(),
        )
        self.assertIn("the answer", self.drawn())
        # The task listing still reports the state the task left: the change
        # the work reported stands and adds no reverse entry.
        session.refresh(quiet=True)
        session.paint()
        rows = [row.rstrip() for row in self.drawn().splitlines()]
        task_rows = [row for row in rows if row.lstrip().startswith("▸ task")]
        self.assertEqual(len(task_rows), 1, self.drawn())
        self.assertIn(task_id, task_rows[0])
        self.assertIn("tern", task_rows[0])
        self.assertIn("running → done", task_rows[0])
        self.assertEqual(session.composition.running_actions(), [], self.drawn())


class LiveTextRowOrderTest(FeedCase):
    """A settled action never jumps ahead of the answer row already written."""

    def test_a_styled_answer_ending_its_line_is_written_before_its_action(
        self,
    ) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "the checks task"}
            ],
            "release": {"version": "0.9.0", "state": "running"},
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 34))
        session.composition.style = screen.markup.COLOUR
        session.composition.add_answer(screen.LIVE)
        session.on_event(
            stream.Event(
                stream.ACTION,
                {
                    "id": "say.1",
                    "name": "answer the owner",
                    "target": "the owner terminal",
                    "outcome": screen.ACTION_STARTED,
                },
            )
        )
        session.composition.append_text("first line\nlast line\n")
        session.paint()
        session.on_event(
            stream.Event(
                stream.ACTION,
                {
                    "id": "say.1",
                    "outcome": screen.ACTION_DONE,
                },
            )
        )
        shown = self.drawn()
        self.assertEqual(shown.count("answer the owner"), 1, shown)
        self.assertLess(
            shown.index("last line"), shown.index("answer the owner"), shown
        )
        session.composition.finish(screen.DONE)
        session.paint()
        self.assertEqual(self.drawn(), shown)


class VisibleWorkScreenTest(FeedCase):
    """The final visible screen carries the actions and the task change."""

    def test_the_final_40_row_screen_shows_the_actions_and_the_task_change(
        self,
    ) -> None:
        task_id = "20260102000004_checks-task"
        target = (
            "app/fixture_notes/for_the_owner/written_for_the_activity_view/"
            "and_kept_for_reading.txt"
        )

        def record(kind, ident, tool, state, detail=""):
            payload = {
                "kind": kind,
                "id": ident,
                "tool": tool,
                "state": state,
                "target": target,
            }
            if detail:
                payload["detail"] = detail
            return {"action": payload}

        say = []
        for index, name in enumerate(("read_file", "search_files", "list_files"), 1):
            say.append(record("tool_call", "say.%d" % index, name, "started"))
            say.append({"sleep": 0.05})
            say.append(
                record(
                    "tool_result",
                    "say.%d" % index,
                    name,
                    "completed",
                    "did " + name,
                )
            )
            say.append({"sleep": 0.05})
        say.extend([{"text": "I read the notes."}, {"final": {"ok": True}}])
        state = {
            "project": "acme",
            "tasks": [
                {
                    "id": task_id,
                    "state": "running",
                    "title": "the checks task",
                    "stage": "implementing the change",
                }
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
            "say": say,
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 40))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: %s" % task_id in row for row in session.section),
            "the opening snapshot never arrived",
        )
        session.submit("look at the notes")
        self.assertTrue(session.wait_for_idle(10.0), self.drawn())
        # The work reports the task's status change while the request runs;
        # the listing the session already read still names the state it left.
        session.apply_feed_event(
            {
                "event": "progress",
                "project": "acme",
                "release": "0.9.0",
                "task": task_id,
                "id": task_id,
                "title": "the checks task",
                "stage": "done",
                "task_stage": "running the quality checks",
                "work": "task",
                "final": True,
            }
        )
        session.paint()
        rows = ["".join(row).rstrip() for row in self.screen.display.rows]
        entries = [
            match.groupdict()
            for match in (ACTION_ENTRY_ROW.match(row) for row in rows)
            if match
        ]
        self.assertEqual(
            [entry["tool"] for entry in entries],
            ["read_file", "search_files", "list_files"],
            "\n".join(rows),
        )
        for entry in entries:
            self.assertTrue(entry["target"], "\n".join(rows))
            self.assertEqual(entry["state"], "done")
        task_rows = [row for row in rows if row.lstrip().startswith("▸ task")]
        self.assertEqual(len(task_rows), 1, "\n".join(rows))
        self.assertIn(task_id, task_rows[0])
        self.assertIn("the checks task", task_rows[0])
        self.assertIn("running → done", task_rows[0])


class MultiLineActionRowTest(FeedCase):
    """An action whose work reports a multi-line target stays one clean row."""

    def test_a_multiline_target_stays_one_row_through_progress_and_settling(
        self,
    ) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "the checks task"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 40))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        shared = {
            "project": "acme",
            "actor": "runtime",
            "stage": "intake and control",
            "action": "handle the owner message",
            "target": (
                "Read the fixture notes and search the greeting module.\n\n"
                "Earlier turns of this conversation, in order:\n"
                "agent: action: serve the client operation use [done]"
            ),
            "work": "task",
            "work_id": "t-1",
        }
        self.daemon.push_event("activity", id="a-1", state="running", **shared)
        for elapsed in (1.1, 2.2, 3.3):
            self.daemon.push_event(
                "activity_progress",
                id="a-1",
                state="running",
                elapsed=elapsed,
                text="runtime: handle the owner message — still in progress",
                **shared,
            )
        self.drain_until(
            session,
            lambda: any(
                ACTION_ENTRY_ROW.match(row)
                and ACTION_ENTRY_ROW.match(row).group("state") == "running"
                for row in self.drawn().splitlines()
            ),
            "the running action never reached the drawn screen:\n%s" % self.drawn(),
        )
        rows = [row.rstrip() for row in self.drawn().splitlines()]
        running = [
            row
            for row in rows
            if row.lstrip().startswith("• ") and "handle the owner message" in row
        ]
        self.assertEqual(len(running), 1, "\n".join(rows))
        match = ACTION_ENTRY_ROW.match(running[0])
        self.assertIsNotNone(match, "\n".join(rows))
        self.assertEqual(match.group("state"), "running")
        self.assertTrue(match.group("target"))
        self.assertNotIn("Earlier turns", "\n".join(rows))
        self.daemon.push_event("activity", id="a-1", state="completed", **shared)
        self.drain_until(
            session,
            lambda: any(
                ACTION_ENTRY_ROW.match(row)
                and ACTION_ENTRY_ROW.match(row).group("state") == "done"
                and "handle the owner message" in row
                for row in self.drawn().splitlines()
            ),
            "the settled action never reached the drawn screen:\n%s" % self.drawn(),
        )
        rows = [row.rstrip() for row in self.drawn().splitlines()]
        self.assertEqual(
            len([row for row in rows if "handle the owner message" in row]),
            1,
            "\n".join(rows),
        )
        self.assertFalse(
            any(
                ACTION_ENTRY_ROW.match(row)
                and ACTION_ENTRY_ROW.match(row).group("state") == "running"
                for row in rows
            ),
            "\n".join(rows),
        )


class RestoredActionStateTest(FeedCase):
    """A kept action that never reported its outcome is shown as not completed."""

    def test_a_restored_started_action_reads_not_completed_and_never_running(
        self,
    ) -> None:
        from forgel_code.transcript import Transcript

        directory = self.home / "restored" / "conversations"
        transcript = Transcript(directory, str(self.home))
        transcript.sync(
            [
                screen.Block("owner", text="read the notes"),
                screen.Block(
                    "agent",
                    state=screen.DONE,
                    items=[
                        screen.Item(
                            screen.ACTION,
                            {
                                "id": "a-1",
                                "name": "answer the owner",
                                "target": "the project",
                                "actor": "project agent",
                                "outcome": screen.ACTION_STARTED,
                            },
                        ),
                        screen.Item(screen.TEXT, {"text": "the answer"}),
                    ],
                ),
            ]
        )
        restored = transcript.load()
        self.assertEqual(len(restored), 2)
        action = restored[1].items[0]
        self.assertEqual(action.data.get("outcome"), screen.ACTION_NOT_COMPLETED)
        state = {
            "project": "acme",
            "tasks": [],
            "release": {"version": "0.9.0", "state": "running"},
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 30))
        session.composition.blocks.extend(restored)
        session.restored_count = len(restored)
        session.composition.journal_touch()
        session.paint()
        shown = self.drawn()
        self.assertIn("answer the owner", shown)
        self.assertIn("not completed", shown)
        self.assertEqual(session.composition.running_actions(), [], shown)
        for row in shown.splitlines():
            if "answer the owner" in row:
                self.assertFalse(row.rstrip().endswith("running"), shown)


class ReportedActionHistoryTest(FeedCase):
    """The actions reported when joining work are bounded, ordered and shown once."""

    def test_reported_recent_actions_are_bounded_to_one_page_and_repeat_adds_nothing(
        self,
    ) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "the checks task"}
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme", drawn=True, size=(100, 24))
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1" in row for row in session.section),
            "the opening snapshot never arrived",
        )
        events = []
        for index in range(1, 21):
            events.append(
                {
                    "id": "hist-%d" % index,
                    "actor": "project agent",
                    "stage": "intake and control",
                    "action": "step %02d" % index,
                    "target": "the project",
                    "state": "completed",
                    "history": True,
                }
            )
        for event in events:
            self.daemon.push_event("activity", project="acme", **event)
        time.sleep(0.3)
        session.drain_work_feed()
        session.paint()
        shown = self.drawn()
        self.assertIn("step 20", shown)
        lines = [
            row
            for row in shown.splitlines()
            if ACTION_ENTRY_ROW.match(row) and "step " in row
        ]
        page = screen.diff_page_rows(24)
        self.assertGreater(len(lines), 0, shown)
        self.assertLessEqual(len(lines), page, shown)
        self.assertNotIn("step 01", shown)
        before = shown
        for event in events:
            self.daemon.push_event("activity", project="acme", **event)
        time.sleep(0.3)
        session.drain_work_feed()
        session.paint()
        self.assertEqual(self.drawn(), before)


class FullScreenAnchorTest(unittest.TestCase):
    """Once the content fills the window the live part stays at its bottom."""

    def test_the_live_part_stays_at_the_bottom_when_it_gets_shorter(self) -> None:
        labels = interactive._screen_labels("en")
        comp = screen.Composition(labels)
        comp.set_work(["state: ready for the next message"], ["project: acme"])
        comp.set_section(["in progress: t-1 the work", "completed 1, last: t-0"])
        comp.set_block(["project: acme · no release under way", "no task under way"])
        comp.add_owner("write the long report")
        comp.add_answer(screen.LIVE)
        comp.append_text(
            "\n\n".join(
                "Section %03d of the report, written to be read on a terminal "
                "that scrolls." % index
                for index in range(120)
            )
            + "\n\nReport end."
        )
        display = Display(100, 30)
        writer = lambda text: display.write(text)
        painter = screen.ScreenPainter(writer, 100, identity=["IDENTITY"])
        painter.paint(comp, 100, 30, "", "forgel> ", 0)
        # The request ends: the live part loses rows it no longer needs.
        comp.set_indicator(None)
        comp.set_section([])
        painter.paint(comp, 100, 30, "", "forgel> ", 0)
        rows = ["".join(row).rstrip() for row in display.rows]
        self.assertEqual(rows[-1], "no task under way", "\n".join(rows))
        prompt = next(
            index for index, row in enumerate(rows) if "forgel>" in row
        )
        self.assertGreaterEqual(prompt, 24, "\n".join(rows))


class StreamedConstructTest(unittest.TestCase):
    """A block still arriving holds back the rows the next piece can change."""

    def test_a_streamed_code_block_and_table_are_drawn_whole_and_once(self) -> None:
        labels = interactive._screen_labels("en")
        comp = screen.Composition(labels, screen.markup.MARKUP)
        comp.add_answer(screen.LIVE)
        display = Display(100, 30)
        painter = screen.ScreenPainter(lambda text: display.write(text), 100)
        pieces = [
            "```python\n",
            "def greet(name):\n",
            "    return 'hello ' + name\n",
            "```\n\n",
            "| name | kind  |\n",
            "|:-----|------:|\n",
            "| a    | first |\n",
            "| b    | second |\n\n",
        ]
        for piece in pieces:
            comp.append_text(piece)
            painter.paint(comp, 100, 30, "", "forgel> ", 0)
        comp.finish(screen.DONE)
        painter.paint(comp, 100, 30, "", "forgel> ", 0)
        rows = ["".join(row).rstrip() for row in display.rows]
        shown = "\n".join(rows)
        content = rows[
            : next(
                index
                for index, row in enumerate(rows)
                if row.startswith(screen.INPUT_TOP_LEFT)
                and row.endswith(screen.INPUT_TOP_RIGHT)
            )
        ]
        self.assertIn("  def greet(name):", shown)
        self.assertIn("      return 'hello ' + name", shown)
        self.assertEqual(
            sum(1 for row in content if row.startswith(screen.FENCE_CLOSE)), 1, shown
        )
        self.assertTrue(
            any(screen.TABLE_BAR in row and "kind" in row for row in rows), shown
        )
        self.assertNotIn("| name | kind", shown)


if __name__ == "__main__":
    unittest.main()
