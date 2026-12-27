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

from forgel_code import interactive, screen  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
