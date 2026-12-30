"""The daemon's live work-event feed drives the session's work display.

The session subscribes to the daemon's work-event feed, takes a fresh
subscription's snapshot as the current state, follows the events the daemon
delivers while work moves, restores itself from a fresh snapshot after a lost
connection and keeps today's project scope. It also states the end of answer
input for a running request and starts the local daemon through the engine's
own life-cycle operation when none is running.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import sdk  # noqa: E402

from forgel_code import interactive, screen, stream  # noqa: E402
from forgel_code.daemon import Daemon  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from tests.fake_daemon import DaemonServer, close_session, start_daemon  # noqa: E402


def wait_for(predicate, timeout: float = 15.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def state_handler(state):
    """A daemon fixture whose work state the test changes in place."""

    def handler(request) -> bool:
        name = request.name
        params = request.params
        if name == "project-for":
            request.result(
                {"ok": True, "project": state.get("project")}
            )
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
                    "questions": state.get("questions") or [],
                }
            )
            return True
        if name == "say":
            request.result(
                {"ok": True, "reply": state.get("reply") or "the agent answered"}
            )
            return True
        request.result({"ok": True})
        return True

    return handler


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

    def start(self, state, project=None):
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
        self.out = io.StringIO()
        session = interactive.InteractiveSession(
            Engine("forgel"),
            Session(self.home / "session" / "session.json"),
            self.out,
            io.StringIO(""),
        )
        self.addCleanup(close_session, session)
        if project is not None:
            session.project = project
            session.origin = interactive.SELECTION
        return session

    def drain_until(self, session, predicate, description: str) -> None:
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            session.drain_work_feed()
            if predicate():
                return
            time.sleep(0.02)
        self.fail(
            "%s\nThe section said: %r\nThe dialog said:\n%s"
            % (
                description,
                session.section,
                "\n".join(session.composition.conversation(120)),
            )
        )

    def dialog(self, session) -> str:
        return "\n".join(session.composition.conversation(120))


class SnapshotAndEventsTest(FeedCase):
    def test_a_snapshot_establishes_state_and_later_events_move_it(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"},
                {"id": "t-2", "state": "ready", "title": "record the decision"},
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1 open the entry point" in row and "release stage: audit" in row for row in session.section),
            "the subscription's snapshot never reached the section",
        )
        # A snapshot is the current state, never a reported transition.
        self.assertNotIn(screen.ACTIVITY_MARKER, self.dialog(session))

        state["tasks"] = [
            {"id": "t-1", "state": "done", "title": "open the entry point"},
            {"id": "t-2", "state": "running", "title": "record the decision"},
        ]
        state["release"] = {
            "version": "0.9.0",
            "state": "running",
            "stage": "finalize",
        }
        self.drain_until(
            session,
            lambda: any("in progress: t-2 record the decision" in row and "release stage: finalize" in row for row in session.section),
            "the work events never moved the section",
        )
        dialog = self.dialog(session)
        self.assertIn("task t-1 open the entry point: running → done", dialog)
        self.assertIn("task t-2 record the decision: ready → running", dialog)
        self.assertIn("release stage: finalize", dialog)
        # The work came from the daemon's feed, not from another request.
        operations = [entry["operation"] for entry in self.daemon.requests]
        self.assertEqual(operations, [])


class RestoredSubscriptionTest(FeedCase):
    def test_a_restored_subscription_continues_from_a_fresh_snapshot(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"},
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: t-1 open the entry point" in row for row in session.section),
            "the opening snapshot never reached the section",
        )
        state["tasks"] = [
            {"id": "t-1", "state": "done", "title": "open the entry point"},
            {"id": "t-2", "state": "running", "title": "record the decision"},
        ]
        self.drain_until(
            session,
            lambda: any("in progress: t-2 record the decision" in row for row in session.section),
            "the first event never moved the section",
        )
        first = "task t-1 open the entry point: running → done"
        self.assertEqual(self.dialog(session).count(first), 1)
        self.assertEqual(self.daemon.event_subscriptions, ["acme"])

        # The connection drops while the work moves on: the restored
        # subscription brings a fresh snapshot of the new state first.
        self.daemon.drop_event_connections()
        state["tasks"] = [
            {"id": "t-1", "state": "done", "title": "open the entry point"},
            {"id": "t-2", "state": "done", "title": "record the decision"},
        ]
        self.assertTrue(
            wait_for(lambda: len(self.daemon.event_subscriptions) >= 2),
            self.daemon.event_subscriptions,
        )
        self.drain_until(
            session,
            lambda: any("completed 2, last: t-2 record the decision" in row for row in session.section),
            "the fresh snapshot never replaced the state",
        )
        # The fresh snapshot is state, not a replayed transition, and nothing
        # from the earlier subscription is reported again.
        self.assertNotIn("task t-2 record the decision: running → done", self.dialog(session))
        self.assertEqual(self.dialog(session).count(first), 1)

        # A further event continues from the fresh snapshot.
        state["tasks"] = [
            {"id": "t-1", "state": "done", "title": "open the entry point"},
            {"id": "t-2", "state": "running", "title": "record the decision"},
            {"id": "t-3", "state": "ready", "title": "publish the release"},
        ]
        self.drain_until(
            session,
            lambda: any("in progress: t-2 record the decision" in row for row in session.section),
            "the event after restoration never reached the section",
        )
        self.assertIn("task t-2 record the decision: done → running", self.dialog(session))
        self.assertEqual(self.dialog(session).count(first), 1)
        self.assertEqual(self.daemon.event_subscriptions, ["acme", "acme"])


class ProjectScopeTest(FeedCase):
    def test_with_a_project_set_the_feed_subscribes_to_that_project_only(self) -> None:
        state = {
            "project": "acme",
            "projects": [
                {"id": "acme", "name": "acme"},
                {"id": "other", "name": "other"},
            ],
            "work": {
                "acme": [
                    {"id": "a-1", "state": "running", "title": "acme work"},
                ],
                "other": [
                    {"id": "o-1", "state": "running", "title": "other work"},
                ],
            },
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: a-1 acme work" in row for row in session.section),
            "the selected project's work never appeared",
        )
        self.assertEqual(self.daemon.event_subscriptions, ["acme"])
        shown = "\n".join(session.section)
        self.assertNotIn("o-1", shown)

        state["work"]["other"] = [
            {"id": "o-1", "state": "done", "title": "other work"},
            {"id": "o-2", "state": "running", "title": "other next"},
        ]
        before = list(session.section)
        for _ in range(20):
            session.drain_work_feed()
            time.sleep(0.02)
        self.assertEqual(session.section, before)

    def test_with_no_project_set_the_feed_shows_every_project_unfiltered(self) -> None:
        state = {
            "project": None,
            "projects": [
                {"id": "acme", "name": "acme"},
                {"id": "beta", "name": "beta"},
            ],
            "work": {
                "acme": [
                    {"id": "a-1", "state": "running", "title": "acme work"},
                ],
                "beta": [
                    {"id": "b-1", "state": "done", "title": "beta finished"},
                    {"id": "b-2", "state": "ready", "title": "beta next"},
                ],
            },
            "release": {"version": "0.9.0", "state": "running"},
        }
        session = self.start(state, project=None)
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any("in progress: a-1 acme work" in row for row in session.section),
            "the unfiltered work never appeared",
        )
        self.assertEqual(self.daemon.event_subscriptions, [None])
        shown = "\n".join(session.section)
        self.assertIn("completed 1, last: b-1 beta finished", shown)
        self.assertIn("queued 1, next: b-2 beta next", shown)

        # A quiet moment leaves the display as it stands.
        before = list(session.section)
        output = self.out.getvalue()
        for _ in range(20):
            session.drain_work_feed()
            time.sleep(0.02)
        self.assertEqual(session.section, before)
        self.assertEqual(self.out.getvalue(), output)


class AnswerInputEndTest(unittest.TestCase):
    def test_owner_input_reaches_the_running_request_and_its_end_is_stated(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        script = home / "script.json"
        answer_log = home / "answers.log"
        script.write_text(
            json.dumps(
                [
                    {
                        "question": {
                            "kind": "question",
                            "id": "q-1",
                            "question": "which database should the service use?",
                            "options": [
                                {"id": "postgres", "label": "Postgres"},
                                {"id": "sqlite", "label": "SQLite"},
                            ],
                        }
                    },
                    {"await_answer": True},
                    {"text": "I have the answer"},
                    {"final": {"ok": True}},
                ]
            ),
            encoding="utf-8",
        )
        daemon = start_daemon(self, home / "engine-home")
        previous = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(previous)))
        os.environ.clear()
        os.environ.update(previous)
        os.environ.update(
            {
                "NO_COLOR": "1",
                "FORGEL_HOME": str(daemon.home),
                "FORGEL_CODE_HOME": str(home / "session"),
                "FORGEL_CODE_NO_DAEMON": "1",
                "STREAM_SCRIPT": str(script),
                "STREAM_SAY_LOG": str(home / "say.log"),
                "STREAM_ANSWER_LOG": str(answer_log),
            }
        )
        daemon.env = dict(os.environ)
        out = io.StringIO()
        session = interactive.InteractiveSession(
            Engine("forgel"),
            Session(home / "session" / "session.json"),
            out,
            io.StringIO(""),
        )
        self.addCleanup(close_session, session)
        session.submit("ask me something")
        self.assertTrue(
            wait_for(lambda: session.current_question() is not None),
            out.getvalue(),
        )
        session.dispatch(Key("enter"))
        self.assertTrue(
            wait_for(
                lambda: answer_log.exists()
                and answer_log.read_text(encoding="utf-8").strip()
            ),
            out.getvalue(),
        )
        self.assertTrue(session.wait_for_idle(20), out.getvalue())
        recorded = json.loads(answer_log.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(
            recorded,
            {"question": "q-1", "selected": ["postgres"], "text": ""},
        )
        # The same request keeps delivering its output and outcome.
        self.assertIn("I have the answer", out.getvalue())
        # The end of answer input is stated for the request that asked for it.
        say_requests = [
            entry["request_id"]
            for entry in daemon.requests
            if entry["operation"] == "say"
        ]
        self.assertEqual(len(say_requests), 1)
        self.assertTrue(
            wait_for(lambda: say_requests[0] in daemon.input_ends),
            "the end of answer input was never stated: %r" % (daemon.input_ends,),
        )


class EngineLifecycleTest(unittest.TestCase):
    def test_a_work_request_starts_the_local_daemon_when_none_is_running(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name) / "engine-home"
        previous = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(previous)))
        os.environ["FORGEL_HOME"] = str(home)
        os.environ.pop("FORGEL_CODE_NO_DAEMON", None)
        engine = Engine("forgel")
        servers = []

        def ensure():
            def handler(request) -> bool:
                request.result({"ok": True, "reply": "done"})
                return True

            server = DaemonServer(home, handler=handler)
            servers.append(server)
            self.addCleanup(server.close)
            return {"ok": True}

        engine.ensure_daemon = ensure
        stream = Daemon(engine).stream("say", {"text": "start the work"})
        result = None
        for item in stream:
            if hasattr(item, "to_dict"):
                result = item.to_dict()
        self.assertIsNotNone(result)
        self.assertTrue(result.get("ok"))
        self.assertEqual(len(servers), 1)
        self.assertEqual(
            [entry["operation"] for entry in servers[0].requests], ["say"]
        )


class ProtocolFailureTest(FeedCase):
    def test_an_incompatible_protocol_version_is_reported_and_the_session_continues(
        self,
    ) -> None:
        state = {"project": "acme", "reply": "the next answer"}
        session = self.start(state, project="acme")
        self.daemon.api_version = 2
        session.submit("do the work")
        self.assertTrue(session.wait_for_idle(20), self.out.getvalue())
        shown = self.out.getvalue().lower()
        self.assertIn("version_mismatch", shown)
        self.assertIn("api version(s) 2", shown)

        self.daemon.api_version = 1
        session.submit("try again")
        self.assertTrue(session.wait_for_idle(20), self.out.getvalue())
        self.assertIn("the next answer", self.out.getvalue())

    def test_an_unavailable_daemon_is_reported_and_the_session_continues(self) -> None:
        self.daemon = start_daemon(self, self.home / "engine-home", handler=state_handler({}))
        self.daemon.close()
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
        out = io.StringIO()
        session = interactive.InteractiveSession(
            Engine("forgel"),
            Session(self.home / "session" / "session.json"),
            out,
            io.StringIO(""),
        )
        self.addCleanup(close_session, session)
        session.project = "acme"
        session.origin = interactive.SELECTION
        session.submit("do the work")
        self.assertTrue(session.wait_for_idle(20), out.getvalue())
        self.assertIn("daemon is unavailable", out.getvalue())
        self.assertIn("daemon --ensure", out.getvalue())

        server = DaemonServer(
            self.daemon.home, handler=state_handler({"project": "acme", "reply": "answered"})
        )
        self.addCleanup(server.close)
        session.submit("try again")
        self.assertTrue(session.wait_for_idle(20), out.getvalue())
        self.assertIn("answered", out.getvalue())


class WorkFrameShapeTest(FeedCase):
    def test_the_snapshot_work_kind_never_becomes_a_task(self) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"},
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any(
                "in progress: t-1 open the entry point" in row
                for row in session.section
            ),
            "the snapshot's work never reached the section",
        )
        keys = [interactive.task_key(entry) for entry in session.work_entries]
        self.assertEqual(keys, ["t-1"])
        shown = "\n".join(session.section)
        self.assertIn("in progress: t-1 open the entry point", shown)
        self.assertIn("release stage: audit", shown)

    def test_action_activity_never_moves_a_task_status_or_the_release_stage(
        self,
    ) -> None:
        state = {
            "project": "acme",
            "tasks": [
                {"id": "t-1", "state": "running", "title": "open the entry point"},
            ],
            "release": {"version": "0.9.0", "state": "running", "stage": "audit"},
        }
        session = self.start(state, project="acme")
        session.start_work_feed()
        self.drain_until(
            session,
            lambda: any(
                "in progress: t-1 open the entry point" in row
                and "release stage: audit" in row
                for row in session.section
            ),
            "the snapshot's work never reached the section",
        )
        before_section = list(session.section)
        shared = {
            "project": "acme",
            "release": "0.9.0",
            "task": "t-1",
            "stage": "developer",
            "work": "task",
            "work_id": "t-1",
            "actor": "coder",
            "action": "edit",
            "text": "coder: edit [src/app.py] — completed",
        }
        self.daemon.push_event("activity", id="a-1", state="running", **shared)
        self.daemon.push_event(
            "activity_progress", id="a-1", state="running", elapsed=1.0, **shared
        )
        for status in ("completed", "failed"):
            self.daemon.push_event("activity", id="a-1", state=status, **shared)
        # The action frames are delivered and shown as one concrete action
        # entry without moving the task status or the release stage.
        for _ in range(30):
            session.drain_work_feed()
            time.sleep(0.02)
        self.assertEqual(list(session.section), before_section)
        dialog = self.dialog(session)
        rows = dialog.splitlines()
        starts = [
            index
            for index, line in enumerate(rows)
            if line.startswith(screen.ACTION_MARKER)
        ]
        self.assertEqual(len(starts), 1, dialog)
        entry = [rows[starts[0]]]
        for line in rows[starts[0] + 1:]:
            if not line.startswith("    "):
                break
            entry.append(line)
        # The entry keeps the one row every action has and carries what the
        # work reported about it on the rows beneath it.
        self.assertRegex(
            rows[starts[0]], r"^• edit src/app\.py  failed$"
        )
        text = "\n".join(entry)
        for fragment in (
            "coder",
            "stage developer",
            "release 0.9.0",
            "task t-1",
            "failed",
        ):
            self.assertIn(fragment, text)
        self.assertEqual(session.work_entries[0].get("status"), "running")
        self.assertEqual(session.release_stage, "audit")


class RecordingOutput(io.StringIO):
    """Output a test can read while the session keeps writing to it."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()

    def write(self, text: str) -> int:
        with self._lock:
            return super().write(text)

    def getvalue(self) -> str:
        with self._lock:
            return super().getvalue()


class ScriptCase(unittest.TestCase):
    """A session whose requests are driven by a scripted stand-in daemon."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.script_path = self.home / "script.json"
        self.say_log = self.home / "say.log"
        self.daemon = start_daemon(self, self.home / "engine-home")
        previous = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(previous)))
        os.environ.clear()
        os.environ.update(previous)
        os.environ.update(
            {
                "NO_COLOR": "1",
                "FORGEL_HOME": str(self.daemon.home),
                "FORGEL_CODE_HOME": str(self.home / "session"),
                "FORGEL_CODE_NO_DAEMON": "1",
                "STREAM_SCRIPT": str(self.script_path),
                "STREAM_SAY_LOG": str(self.say_log),
                "STREAM_ANSWER_LOG": str(self.home / "answers.log"),
            }
        )
        self.daemon.env = dict(os.environ)

    def script(self, steps) -> None:
        self.script_path.write_text(json.dumps(steps), encoding="utf-8")

    def session(self):
        self.out = RecordingOutput()
        session = interactive.InteractiveSession(
            Engine("forgel"),
            Session(self.home / "session" / "session.json"),
            self.out,
            io.StringIO(""),
        )
        self.addCleanup(close_session, session)
        return session

    def output(self) -> str:
        return self.out.getvalue()

    def said(self):
        if not self.say_log.exists():
            return []
        return [
            json.loads(line)["text"]
            for line in self.say_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def held_text(self, session) -> str:
        return "\n".join(
            str(item.data.get("text") or "")
            for block in session.composition.blocks
            for item in block.items
            if isinstance(item.data, dict) and item.data.get("text")
        )

    def interrupts(self):
        return [
            entry
            for entry in self.daemon.requests
            if entry["operation"] == "interrupt"
        ]


class InterruptOutcomeTest(ScriptCase):
    def test_an_interrupted_request_reaches_the_daemon_and_keeps_the_shown_text(
        self,
    ) -> None:
        self.script(
            [
                {"text": "the shown part "},
                {"sleep": 5.0},
                {"text": "the rest"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("write it")
        self.assertTrue(wait_for(lambda: "the shown part" in self.output()))
        session.interrupt()
        self.assertTrue(session.wait_for_idle(20), self.output())
        text = self.output()
        self.assertIn("the shown part", text)
        self.assertIn("(interrupted", text)
        self.assertNotIn("the rest", text)
        said = [
            entry for entry in self.daemon.requests if entry["operation"] == "say"
        ]
        self.assertEqual(len(said), 1)
        interrupts = self.interrupts()
        self.assertEqual(len(interrupts), 1)
        self.assertEqual(
            interrupts[0]["params"].get("request_id"), said[0]["request_id"]
        )

    def test_a_request_whose_answer_has_not_started_is_reached_by_the_interrupt(
        self,
    ) -> None:
        self.script([{"sleep": 30.0}, {"final": {"ok": True}}])
        session = self.session()
        session.submit("hang on")
        self.assertTrue(
            wait_for(
                lambda: any(
                    entry["operation"] == "say"
                    for entry in self.daemon.requests
                )
            )
        )
        started = time.monotonic()
        session.interrupt()
        self.assertTrue(session.wait_for_idle(10), self.output())
        self.assertLess(
            time.monotonic() - started,
            5.0,
            "the interrupted request only ended after its stream timed out",
        )
        self.assertIn("(interrupted", self.output())
        said = [
            entry for entry in self.daemon.requests if entry["operation"] == "say"
        ]
        self.assertEqual(len(said), 1)
        interrupts = self.interrupts()
        self.assertEqual(len(interrupts), 1)
        self.assertEqual(
            interrupts[0]["params"].get("request_id"), said[0]["request_id"]
        )

    def test_a_completed_request_is_not_reported_interrupted(self) -> None:
        self.script([{"text": "the finished answer"}, {"final": {"ok": True}}])
        session = self.session()
        session.submit("answer it")
        self.assertTrue(session.wait_for_idle(20), self.output())
        self.assertIsNotNone(session.result)
        self.assertFalse(session.result.interrupted)
        self.assertFalse(session.result.failed())
        before = self.output()
        session.interrupt()
        self.assertTrue(session.wait_for_idle(5))
        self.assertEqual(self.output(), before)
        self.assertNotIn("(interrupted", self.output())
        self.assertEqual(self.interrupts(), [])

    def test_an_interrupt_with_no_request_running_leaves_the_session_unchanged(
        self,
    ) -> None:
        session = self.session()
        before_output = self.output()
        before_blocks = list(session.composition.blocks)
        before_section = list(session.section)
        session.interrupt()
        self.assertEqual(self.output(), before_output)
        self.assertEqual(list(session.composition.blocks), before_blocks)
        self.assertEqual(list(session.section), before_section)
        self.assertFalse(session.active)
        self.assertIsNone(session.worker)
        self.assertFalse(session.interrupt_pending)
        self.assertIsNone(session.work_outcome)
        self.assertNotIn("(interrupted", self.output())
        self.assertEqual(self.interrupts(), [])


class _CompletedStream:
    def __init__(self, result) -> None:
        self.request_id = "req-1"
        self._items = [result]
        self.closed = False

    def __iter__(self):
        return iter(self._items)

    def close(self) -> None:
        self.closed = True


class _CompletedDaemon:
    def __init__(self, result) -> None:
        self.result = result
        self.interrupts = []
        self.input_ends = []

    def stream(self, operation, params, request_id=None):
        return _CompletedStream(self.result)

    def interrupt(self, request_id):
        self.interrupts.append(request_id)
        return {"ok": True}

    def end_answer_input(self, request_id):
        self.input_ends.append(request_id)
        return {"ok": True}


class _OpeningDaemon:
    """A daemon whose stream stays open without answering until it is stopped."""

    def __init__(self, result) -> None:
        self.result = result
        self.opened = threading.Event()
        self.release = threading.Event()
        self.named = None
        self.interrupts = []
        self.input_ends = []

    def stream(self, operation, params, request_id=None):
        self.named = request_id
        self.opened.set()
        self.release.wait(5.0)
        return _CompletedStream(self.result)

    def interrupt(self, request_id):
        self.interrupts.append(request_id)
        self.release.set()
        return {"ok": True}

    def end_answer_input(self, request_id):
        self.input_ends.append(request_id)
        return {"ok": True}


class RunnerCompletionTest(unittest.TestCase):
    def result(self):
        return sdk.OperationResult(
            "say",
            {"ok": True, "kind": "say", "text": "", "error": "", "reply": "done"},
        )

    def test_interrupt_after_the_outcome_arrived_keeps_the_request_completed(
        self,
    ) -> None:
        daemon = _CompletedDaemon(self.result())
        finished = []
        runner = stream.Runner(daemon, "say", {}, lambda event: None, finished.append)
        runner.start()
        runner.join(5)
        self.assertEqual(len(finished), 1)
        self.assertFalse(finished[0].interrupted)
        self.assertFalse(finished[0].failed())
        runner.interrupt()
        self.assertEqual(daemon.interrupts, [])
        self.assertEqual(len(finished), 1)
        self.assertFalse(finished[0].interrupted)

    def test_the_request_names_itself_before_its_answer_starts_arriving(self) -> None:
        daemon = _OpeningDaemon(self.result())
        finished = []
        runner = stream.Runner(daemon, "say", {}, lambda event: None, finished.append)
        runner.start()
        self.assertTrue(daemon.opened.wait(5.0))
        self.assertTrue(daemon.named)
        self.assertEqual(daemon.named, runner.request_id)
        # The answer has not started arriving yet; stopping the request still
        # reaches the request the daemon is running.
        runner.interrupt()
        self.assertEqual(daemon.interrupts, [daemon.named])
        runner.join(5.0)
        self.assertEqual(len(finished), 1)
        self.assertTrue(finished[0].interrupted)

    def test_an_interrupt_during_the_outcome_still_reports_the_completion(self) -> None:
        daemon = _CompletedDaemon(None)
        holder = []

        class RacingResult(sdk.OperationResult):
            def to_dict(self):
                holder[0].interrupt()
                return super().to_dict()

        daemon.result = RacingResult(
            "say",
            {"ok": True, "kind": "say", "text": "", "error": "", "reply": "done"},
        )
        finished = []
        runner = stream.Runner(daemon, "say", {}, lambda event: None, finished.append)
        holder.append(runner)
        runner.start()
        runner.join(5)
        self.assertEqual(len(finished), 1)
        self.assertFalse(finished[0].interrupted)
        self.assertFalse(finished[0].failed())


class InterruptHookFailureTest(unittest.TestCase):
    """A hook the fixture runs as a request stops must not fail unnoticed."""

    def test_a_failing_interrupt_hook_surfaces_when_the_daemon_closes(self) -> None:
        def failing_hook() -> None:
            raise RuntimeError("the stop hook failed")

        def handler(request) -> bool:
            if request.name == "say":
                request.on_interrupt.append(failing_hook)
                request.interrupted.wait(5.0)
                return True
            request.result({"ok": True})
            return True

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        server = start_daemon(self, home / "hook-home", handler=handler, env={})
        daemon = Daemon(Engine("forgel"))

        def start() -> None:
            try:
                daemon.stream("say", {"text": "work"}, request_id="req-hook")
            except Exception:
                pass

        thread = threading.Thread(target=start, daemon=True)
        thread.start()
        self.assertTrue(
            wait_for(
                lambda: any(
                    entry["request_id"] == "req-hook"
                    for entry in server.requests
                )
            )
        )
        try:
            daemon.interrupt("req-hook")
        except Exception:
            pass
        thread.join(5.0)
        self.assertTrue(server.interrupt_failures)
        with self.assertRaisesRegex(RuntimeError, "the stop hook failed"):
            server.close()


class StreamFailureTest(ScriptCase):
    def test_a_failed_stream_after_text_keeps_the_shown_text_and_the_session_continues(
        self,
    ) -> None:
        self.script(
            [
                {"text": "the shown part "},
                {
                    "exit": 1,
                    "error": {
                        "code": "operation_failed",
                        "message": "the engine fell over",
                    },
                    "stderr": "the engine fell over",
                },
            ]
        )
        session = self.session()
        session.submit("write it")
        self.assertTrue(session.wait_for_idle(20), self.output())
        text = self.output()
        self.assertIn("the shown part", text)
        self.assertIn("failed:", text)
        self.assertIn("the engine fell over", " ".join(text.split()))
        self.assertIn("the shown part", self.held_text(session))

        self.script([{"text": "the next answer"}, {"final": {"ok": True}}])
        session.submit("try again")
        self.assertTrue(session.wait_for_idle(20), self.output())
        self.assertIn("the next answer", self.output())
        said = self.said()
        self.assertEqual(said[0], "write it")
        self.assertTrue(said[1].startswith("try again"))

    def test_a_stream_that_ends_before_the_outcome_keeps_the_shown_text_and_continues(
        self,
    ) -> None:
        self.script([{"text": "the shown part "}, {"abandon": True}])
        session = self.session()
        session.submit("write it")
        self.assertTrue(session.wait_for_idle(20), self.output())
        text = self.output()
        self.assertIn("the shown part", text)
        self.assertIn("failed:", text)
        self.assertIn("the shown part", self.held_text(session))

        self.script([{"text": "the next answer"}, {"final": {"ok": True}}])
        session.submit("try again")
        self.assertTrue(session.wait_for_idle(20), self.output())
        self.assertIn("the next answer", self.output())
        said = self.said()
        self.assertEqual(said[0], "write it")
        self.assertTrue(said[1].startswith("try again"))


if __name__ == "__main__":
    unittest.main()
