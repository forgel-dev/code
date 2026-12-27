"""An idle session reads what the agent waits for and writes nothing of its own.

The session reads the task and release state when it opens and after a request
the owner made, so an owner who pauses costs nothing of the work state. While the
owner waits it reads the questions the agent waits for and, with no project set,
the daemon's own report, so a decision the agent needs and a message of any
project reach the owner without a request of theirs. A read that finds nothing
new writes nothing at all.

The read never costs the owner a decision or a message: a state the engine could
not report keeps the questions it last reported, a question the engine's session
reports is answered on the project that session names, each project of the
daemon's report keeps its own message while the other projects' messages stay
where they are, and the session's short engine commands reach the engine one
after the other.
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
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import interactive  # noqa: E402
from forgel_code import screen  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from tests.fake_daemon import start_daemon  # noqa: E402

# The stand-in engine reads its task and release state from a file the test
# changes while the session waits. ``IDLE_STUB_FAIL`` names a marker: while it
# exists the state commands fail.
STUB_ENGINE = textwrap.dedent(
    """\
    import json
    import os
    import sys
    import time

    argv = sys.argv[1:]
    if not argv:
        sys.stdout.write(json.dumps({"ok": True}) + chr(10))
        raise SystemExit(0)
    log = os.environ.get("IDLE_STUB_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv, ensure_ascii=False) + chr(10))
    command = argv[0]
    busy = os.environ.get("IDLE_STUB_BUSY")
    if busy:
        # A command that finds another one running records it: the session's
        # own commands reach one engine whose session they share, so no two of
        # them may run at the same time.
        if os.path.exists(busy):
            with open(busy + ".overlap", "a", encoding="utf-8") as handle:
                handle.write(json.dumps(argv, ensure_ascii=False) + chr(10))
        else:
            with open(busy, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(argv, ensure_ascii=False))
    slow = os.environ.get("IDLE_STUB_SLOW")
    if slow and command == slow:
        # A command that takes long enough for another one to be attempted
        # while it runs.
        time.sleep(float(os.environ.get("IDLE_STUB_SLOW_SECONDS") or 2.0))
    fail = os.environ.get("IDLE_STUB_FAIL")
    if command in ("tasks", "status") and fail and os.path.exists(fail):
        sys.stderr.write("the engine is down" + chr(10))
        raise SystemExit(3)
    unreadable = os.environ.get("IDLE_STUB_FAIL_READ")
    if (
        command in ("session", "projects", "tasks", "status")
        and unreadable
        and os.path.exists(unreadable)
    ):
        sys.stderr.write("the engine is down" + chr(10))
        raise SystemExit(3)
    stall = os.environ.get("IDLE_STUB_STALL")
    refuse = os.environ.get("IDLE_STUB_REFUSE")
    if refuse and command == refuse:
        # A command the engine of its own refuses: the session states it and
        # stays usable for the next message.
        payload = {
            "ok": False,
            "error": {
                "code": "work_disabled",
                "message": "the work cannot be resumed: the installation "
                "owner has stopped it",
            },
        }
    elif stall and command == stall:
        # A command of the engine's own that does not answer: it goes on until
        # the test releases it, or until the stand-in itself gives up.
        release = os.environ.get("IDLE_STUB_RELEASE")
        deadline = time.monotonic() + 120.0
        while release and not os.path.exists(release):
            if time.monotonic() > deadline:
                break
            time.sleep(0.05)
        payload = {"ok": True, "text": "the work is resumed"}
    elif command == "say":
        payload = {"ok": True, "reply": "the agent answered"}
    elif command == "project-for":
        # The places these sessions run in belong to no project.
        payload = {"ok": True, "kind": "project_for", "project": None}
    else:
        with open(os.environ["IDLE_STUB_STATE"], encoding="utf-8") as handle:
            state = json.load(handle)
        project = ""
        if "--project" in argv:
            project = argv[argv.index("--project") + 1]
        if command == "projects":
            # The daemon names the projects it holds; the work each of them is
            # in is that project's own state, read on its own key.
            payload = {
                "ok": True,
                "kind": "projects",
                "text": str(state.get("text") or ""),
                "projects": list(state.get("projects") or []),
            }
        elif project and isinstance(state.get("work"), dict):
            payload = state["work"].get(project) or {"ok": True}
        else:
            payload = state
    if busy and os.path.exists(busy):
        os.unlink(busy)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + chr(10))
    sys.stdout.flush()
    """
)

STATE_ONE = {
    "ok": True,
    "tasks": [
        {"id": "t-1", "state": "ready", "title": "add a login screen"},
        {"id": "t-2", "state": "done", "title": "write the docs"},
    ],
    "release": {"version": "0.1.1", "state": "open"},
}

STATE_TWO = {
    "ok": True,
    "tasks": [
        {"id": "t-1", "state": "done", "title": "add a login screen"},
        {"id": "t-2", "state": "done", "title": "write the docs"},
    ],
    "release": {"version": "0.1.2", "state": "closed"},
}

# The question the agent waits for while the owner sits at the prompt, as the
# engine keeps it in the state it reports.
QUESTION_STATE = {
    "ok": True,
    "questions": [
        {
            "project": "acme",
            "id": "q-database",
            "question": "which database should the service use?",
            "state": "pending",
            "options": [
                {
                    "id": "postgres",
                    "label": "Postgres",
                    "description": "the managed instance",
                },
                {
                    "id": "sqlite",
                    "label": "SQLite",
                    "description": "one file beside the code",
                },
            ],
        }
    ],
}

# A question the engine's own session reports: the session names the project the
# question belongs to, and the question itself names none.
SESSION_QUESTION = {
    "ok": True,
    "project": {"id": "acme-1", "name": "acme"},
    "questions": [
        {
            "id": "q-database",
            "question": "which database should the service use?",
            "state": "pending",
            "options": [
                {"id": "postgres", "label": "Postgres"},
                {"id": "sqlite", "label": "SQLite"},
            ],
        }
    ],
}

# The projects the daemon holds, as the engine names them, and the work each of
# them is in, as that project's own state reports it.
DAEMON_TWO = {
    "ok": True,
    "text": "Two projects hold work.",
    "projects": [
        {"id": "acme-1", "name": "acme"},
        {"id": "beta-1", "name": "beta"},
    ],
    "work": {
        "acme-1": {
            "ok": True,
            "tasks": [
                {"id": "a-1", "state": "pending", "title": "acme entry point"},
            ],
        },
        "beta-1": {
            "ok": True,
            "tasks": [
                {"id": "b-1", "state": "pending", "title": "beta entry point"},
            ],
        },
    },
}


def _write_engine(directory: Path) -> Path:
    script = directory / "idle_stub.py"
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


def wait_for(predicate, timeout: float = 20.0, interval: float = 0.05) -> bool:
    """Wait until ``predicate`` holds; the engine calls are real processes."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class RecordingOutput(io.StringIO):
    """Output a test can read while the session thread keeps writing."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()

    def write(self, text: str) -> int:
        with self._lock:
            return super().write(text)

    def getvalue(self) -> str:
        with self._lock:
            return super().getvalue()


class IdleCase(unittest.TestCase):
    """A session whose input supplies no sentence until the test types one."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin_dir = self.home / "bin"
        self.bin_dir.mkdir()
        self.engine_path = _write_engine(self.bin_dir)
        self.state_file = self.home / "state.json"
        self.log = self.home / "argv.log"
        self.fail_marker = self.home / "engine-down"
        self.read_fail = self.home / "read-down"
        self.store = Session(self.home / "session" / "session.json")
        self.daemon = start_daemon(self, self.home / "engine-home")
        self.env = dict(os.environ)
        self.env["IDLE_STUB_STATE"] = str(self.state_file)
        self.env["IDLE_STUB_LOG"] = str(self.log)
        self.env["IDLE_STUB_FAIL"] = str(self.fail_marker)
        self.env["IDLE_STUB_FAIL_READ"] = str(self.read_fail)
        self.env["FORGEL_CODE_HOME"] = str(self.home / "session")
        self.env["FORGEL_HOME"] = str(self.daemon.home)
        self.daemon.env = self.env

    def set_state(self, state) -> None:
        temporary = self.state_file.with_name("state.json.tmp")
        temporary.write_text(json.dumps(state), encoding="utf-8")
        os.replace(temporary, self.state_file)

    def calls(self):
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def start(self):
        """Run the session in a thread; its input waits for the test."""
        read_fd, self.write_fd = os.pipe()
        reader = os.fdopen(read_fd, "r", encoding="utf-8")
        self.out = RecordingOutput()
        session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            self.store,
            self.out,
            reader,
        )
        self.code = []
        previous = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.env)
        thread = threading.Thread(
            target=lambda: self.code.append(session.run()), daemon=True
        )
        thread.start()

        def stop() -> None:
            self.end_input()
            thread.join(30)
            # Nothing the session started may outlive it: end its request,
            # release a fixture that is still waiting, and let every thread it
            # began finish before its daemon and environment go away.
            session.stopped = True
            runner = getattr(session, "worker", None)
            if runner is not None and runner.running():
                runner.interrupt()
            release = self.env.get("IDLE_STUB_RELEASE")
            if release:
                path = Path(release)
                path.parent.mkdir(parents=True, exist_ok=True)
                if not path.exists():
                    path.write_text("go", encoding="utf-8")
            worker = getattr(session, "worker_thread", None)
            if worker is not None and worker is not threading.current_thread():
                worker.join(10)
            session.join_state_reader()
            reader.close()
            os.environ.clear()
            os.environ.update(previous)

        self.addCleanup(stop)
        return session, thread

    def type(self, text: str) -> None:
        os.write(self.write_fd, text.encode("utf-8"))

    def end_input(self) -> None:
        if self.write_fd is not None:
            os.close(self.write_fd)
            self.write_fd = None

    def wait_for_exit(self, thread) -> int:
        self.end_input()
        thread.join(30)
        self.assertFalse(thread.is_alive(), "the session did not end on end of input")
        self.assertTrue(self.code, "the session thread produced no outcome")
        return self.code[0]


class IdleSessionTest(IdleCase):
    def test_the_state_is_shown_when_the_session_opens(self) -> None:
        self.set_state(STATE_ONE)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(
            wait_for(lambda: "release: 0.1.1 open" in output()),
            "the opening state never appeared: %r" % output(),
        )
        self.assertIn("t-1  ready", output())
        self.assertEqual(self.wait_for_exit(thread), 0)
        self.assertIn("session ended", output())

    def test_an_idle_session_reads_only_what_the_owner_waits_for(self) -> None:
        self.set_state(STATE_ONE)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(wait_for(lambda: "release: 0.1.1 open" in output()))

        # Nobody types and nothing changes: the session writes nothing of its
        # own and reads no work state, so the owner's screen stays as it is.
        before_calls = len(self.calls())
        before_output = output()
        time.sleep(3.0)
        self.assertEqual(output(), before_output, "an idle session wrote on its own")
        read = [call[0] for call in self.calls()[before_calls:]]
        self.assertIn(
            "session", read, "an idle session never read the questions it waits for"
        )
        self.assertNotIn(
            "tasks", read, "an idle session read the work state of its own"
        )
        self.assertNotIn(
            "status", read, "an idle session read the work state of its own"
        )

        self.assertEqual(self.wait_for_exit(thread), 0)
        self.assertIn("session ended", output())

    def test_a_question_that_arrives_while_the_owner_waits_is_shown_and_answered(
        self,
    ) -> None:
        self.set_state(STATE_ONE)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(wait_for(lambda: "release: 0.1.1 open" in output()))

        # The agent asks its question while the owner is sitting at the prompt:
        # nothing of the owner's own goes to the engine, and the question is
        # drawn with every option it offers as it is asked.
        self.set_state(QUESTION_STATE)
        self.assertTrue(
            wait_for(
                lambda: "which database should the service use?" in output()
                and "Postgres — the managed instance" in output()
                and "SQLite — one file beside the code" in output()
                and "your own answer: (type it here)" in output()
            ),
            "the question that arrived while the owner waited was never shown: %r"
            % output(),
        )
        self.assertEqual(
            [call for call in self.calls() if call[0] == "say"],
            [],
            "the question was only shown after a request of the owner's own",
        )

        # The owner picks the second answer, and exactly it is recorded against
        # the question that asked it.
        self.type("\x1b[B")
        self.type("\r")
        self.assertTrue(
            wait_for(lambda: any(call[0] == "answer" for call in self.calls())),
            "the picked answer never reached the engine: %r" % self.calls(),
        )
        recorded = [call for call in self.calls() if call[0] == "answer"][-1]
        self.assertEqual(recorded[recorded.index("--question") + 1], "q-database")
        self.assertEqual(recorded[recorded.index("--option") + 1], "sqlite")
        self.assertNotIn("--text", recorded)
        self.assertTrue(
            wait_for(lambda: "answer taken:" in output()),
            "the session did not state that the answer was taken: %r" % output(),
        )
        self.assertEqual(self.wait_for_exit(thread), 0)
        self.assertIn("session ended", output())

    def test_a_question_keeps_its_place_when_the_state_cannot_be_read(self) -> None:
        self.set_state(QUESTION_STATE)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(
            wait_for(
                lambda: "which database should the service use?" in output()
            ),
            "the question the engine keeps was never shown: %r" % output(),
        )

        # The engine stops answering the state read: the question the owner
        # never answered still waits, and it can still be answered.
        self.read_fail.write_text("down", encoding="utf-8")
        time.sleep(3.0)
        self.type("\r")
        self.assertTrue(
            wait_for(lambda: any(call[0] == "answer" for call in self.calls())),
            "a read that failed took the question with it: %r" % self.calls(),
        )
        recorded = [call for call in self.calls() if call[0] == "answer"][-1]
        self.assertEqual(recorded[recorded.index("--question") + 1], "q-database")
        self.read_fail.unlink()
        self.assertEqual(self.wait_for_exit(thread), 0)

    def test_a_question_the_session_reports_is_answered_on_its_project(self) -> None:
        self.set_state(SESSION_QUESTION)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(
            wait_for(
                lambda: "which database should the service use?" in output()
            ),
            "the question the session reported was never shown: %r" % output(),
        )

        # The question names no project of its own; the session that reports it
        # names the project it belongs to, so the answer reaches that work.
        self.type("\r")
        self.assertTrue(
            wait_for(lambda: any(call[0] == "answer" for call in self.calls())),
            "the answer never reached the engine: %r" % self.calls(),
        )
        recorded = [call for call in self.calls() if call[0] == "answer"][-1]
        self.assertEqual(recorded[recorded.index("--project") + 1], "acme-1")
        self.assertEqual(recorded[recorded.index("--question") + 1], "q-database")
        self.assertEqual(recorded[recorded.index("--option") + 1], "postgres")
        # The project the engine's session named is where the decision went; the
        # session itself is still on no project of its own.
        self.assertIn("project: none (no project is set)", output())
        self.assertNotIn("project: acme", output())
        self.assertEqual(self.wait_for_exit(thread), 0)

    def test_a_question_naming_its_project_is_answered_on_that_project(self) -> None:
        state = json.loads(json.dumps(SESSION_QUESTION))
        state["questions"][0]["project"] = "beta-1"
        self.set_state(state)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(
            wait_for(
                lambda: "which database should the service use?" in output()
            ),
            "the question the session reported was never shown: %r" % output(),
        )

        # The question names its own project, which decides where its answer
        # reaches even when the session that reports it names another.
        self.type("\r")
        self.assertTrue(
            wait_for(lambda: any(call[0] == "answer" for call in self.calls())),
            "the answer never reached the engine: %r" % self.calls(),
        )
        recorded = [call for call in self.calls() if call[0] == "answer"][-1]
        self.assertEqual(recorded[recorded.index("--project") + 1], "beta-1")
        self.assertEqual(recorded[recorded.index("--question") + 1], "q-database")
        self.assertEqual(self.wait_for_exit(thread), 0)

    def test_a_report_that_states_a_projects_work_is_shown_as_it_gave_it(self) -> None:
        """Work the daemon states itself is shown in its own words."""

        state = json.loads(json.dumps(DAEMON_TWO))
        state["projects"][0]["state"] = "waiting for the review"
        self.set_state(state)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(
            wait_for(lambda: "acme (acme-1): waiting for the review" in output()),
            "the work the daemon stated itself never appeared: %r" % output(),
        )
        self.assertIn("beta (beta-1): queued 1, next: b-1 beta entry point", output())
        self.assertEqual(self.wait_for_exit(thread), 0)

    def test_a_change_of_one_projects_work_keeps_the_other_projects_message(
        self,
    ) -> None:
        self.set_state(DAEMON_TWO)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(
            wait_for(
                lambda: "acme (acme-1): queued 1, next: a-1 acme entry point"
                in output()
                and "beta (beta-1): queued 1, next: b-1 beta entry point" in output(),
            ),
            "the daemon's report of two projects never appeared: %r" % output(),
        )

        # The daemon's listing names its projects; the work of each of them is
        # read on that project's own key, so no project's state stands in for
        # another's.
        calls = self.calls()
        self.assertIn(["tasks", "--project", "acme-1", "--json"], calls)
        self.assertIn(["tasks", "--project", "beta-1", "--json"], calls)

        # One project's work moves: its message changes, while the other
        # project's message stays where the daemon reported it.
        moved = json.loads(json.dumps(DAEMON_TWO))
        moved["text"] = "acme moved on."
        moved["work"]["acme-1"]["tasks"][0]["state"] = "running"
        self.set_state(moved)
        shown = wait_for(
            lambda: "acme (acme-1): in progress: a-1 acme entry point" in output()
        )
        text = output()
        self.assertTrue(shown, "the changed work of one project never appeared")
        self.assertIn("beta (beta-1): queued 1, next: b-1 beta entry point", text)
        self.assertIn("Two projects hold work.", text)
        self.assertIn("project: none (no project is set)", text)
        self.assertLess(
            text.index("acme (acme-1): queued 1"), text.index("acme moved on.")
        )
        self.assertLess(
            text.index("beta (beta-1): queued 1"), text.index("acme moved on.")
        )
        self.assertEqual(self.wait_for_exit(thread), 0)

    def test_every_project_the_daemon_holds_is_shown_with_its_own_work(self) -> None:
        """A report that names only its projects still shows each one's state."""

        self.set_state(DAEMON_TWO)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(
            wait_for(
                lambda: "acme (acme-1): queued 1, next: a-1 acme entry point"
                in output()
                and "beta (beta-1): queued 1, next: b-1 beta entry point" in output(),
            ),
            "the work of every project the daemon holds never appeared: %r"
            % output(),
        )
        text = output()
        self.assertIn("project: none (no project is set)", text)
        self.assertLess(
            text.index("acme (acme-1):"), text.index("beta (beta-1):")
        )
        self.assertEqual(self.wait_for_exit(thread), 0)

    def test_projects_the_daemon_holds_are_shown_from_their_own_keys(self) -> None:
        """A project the listing names by a bare key is still shown with its work."""

        state = json.loads(json.dumps(DAEMON_TWO))
        state["projects"] = ["acme-1"]
        self.set_state(state)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(
            wait_for(
                lambda: "acme-1: queued 1, next: a-1 acme entry point" in output()
            ),
            "the work of a project named by its key never appeared: %r" % output(),
        )
        self.assertNotIn("beta-1", output())
        self.assertEqual(self.wait_for_exit(thread), 0)

    def test_a_listing_that_states_every_project_is_shown_once(self) -> None:
        """A report that writes the whole list itself is not repeated per project."""

        state = json.loads(json.dumps(DAEMON_TWO))
        # The daemon's own answer: its text is the list of the projects it
        # holds, each by its key with its own generation and state.
        state["text"] = (
            "Projects: 2\n"
            "* acme-1  acme\n"
            "    gen 1  task paused\n"
            "  beta-1  beta\n"
            "    gen 1  task paused"
        )
        state["projects"] = [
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
        ]
        self.set_state(state)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(
            wait_for(lambda: "Projects: 2" in output()),
            "the list the daemon wrote never appeared: %r" % output(),
        )
        text = output()
        # The list states every project at its own key with its own state, and
        # keeps the rows the daemon wrote it in: an identity stands whole on
        # its row with its own state on the row beneath it.
        self.assertIn("acme-1  acme\n    gen 1  task paused", text)
        self.assertIn("beta-1  beta\n    gen 1  task paused", text)
        # It is not repeated as a row per project below itself. The work of
        # each project is read on its own key for the work area, so the
        # daemon's work is shown unfiltered and attributed to no project of
        # this session's own.
        self.assertNotIn("acme (acme-1):", text)
        self.assertNotIn("beta (beta-1):", text)
        calls = self.calls()
        for key in ("acme-1", "beta-1"):
            self.assertIn(["tasks", "--project", key, "--json"], calls)
        self.assertEqual(self.wait_for_exit(thread), 0)

    def test_a_projects_identity_stays_whole_on_a_narrow_screen(self) -> None:
        """A narrow screen never cuts an identity or moves its state away."""

        state = json.loads(json.dumps(DAEMON_TWO))
        # Two projects as the daemon reports them, the second named so that
        # its own key and name carry the first one's as their beginning: run
        # together into one row, a screen too narrow for the whole text breaks
        # that name apart and leaves its state beside nothing.
        state["text"] = (
            "Projects: 2\n"
            "  terminal-e2e  terminal e2e\n"
            "    gen 1  task paused\n"
            "  terminal-e2e-second  terminal e2e second\n"
            "    gen 1  task paused"
        )
        state["projects"] = [
            {
                "id": "terminal-e2e",
                "name": "terminal e2e",
                "generation": 1,
                "state": "task paused",
            },
            {
                "id": "terminal-e2e-second",
                "name": "terminal e2e second",
                "generation": 1,
                "state": "task paused",
            },
        ]
        self.set_state(state)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(
            wait_for(lambda: "Projects: 2" in output()),
            "the list the daemon wrote never appeared: %r" % output(),
        )
        rows = [row.strip() for row in screen.plain_lines(output(), 60)]
        for identity, name in (
            ("terminal-e2e", "terminal e2e"),
            ("terminal-e2e-second", "terminal e2e second"),
        ):
            naming = [
                index for index, row in enumerate(rows) if row.startswith(identity)
            ]
            self.assertTrue(
                naming,
                "no row of a screen 60 cells wide names %r whole: %r"
                % (identity, rows),
            )
            row = naming[0]
            self.assertIn(
                name,
                rows[row],
                "the row naming %r does not hold its whole name: %r"
                % (identity, rows[row]),
            )
            self.assertEqual(
                rows[row + 1],
                "gen 1  task paused",
                "the row beneath %r does not hold its own state: %r"
                % (identity, rows[row + 1]),
            )
        self.assertEqual(self.wait_for_exit(thread), 0)

    def test_a_listing_summary_keeps_every_projects_own_work_and_changes(self) -> None:
        """Each project's own work is read on its key alongside the summary."""

        state = {
            "ok": True,
            "text": (
                "Projects: 2\n"
                "* acme-1  acme\n"
                "    gen 1  task paused\n"
                "  beta-1  beta\n"
                "    gen 1  task paused"
            ),
            "projects": [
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
            "work": {
                "acme-1": {
                    "ok": True,
                    "tasks": [
                        {"id": "a-1", "state": "pending", "title": "acme entry point"}
                    ],
                },
                "beta-1": {
                    "ok": True,
                    "tasks": [
                        {"id": "b-1", "state": "pending", "title": "beta entry point"}
                    ],
                },
            },
        }
        self.set_state(state)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(
            wait_for(lambda: "Projects: 2" in output()),
            "the list the daemon wrote never appeared: %r" % output(),
        )
        text = output()
        self.assertIn("acme-1  acme\n    gen 1  task paused", text)
        self.assertIn("beta-1  beta\n    gen 1  task paused", text)
        self.assertIn("project: none (no project is set)", text)
        self.assertNotIn("project: acme", text)
        # The list the daemon wrote states each project once and is not
        # repeated as a summary row per project below itself.
        self.assertNotIn("acme (acme-1):", text)
        self.assertNotIn("beta (beta-1):", text)
        calls = self.calls()
        self.assertNotIn(["tasks", "--json"], calls)
        self.assertNotIn(["status", "--json"], calls)
        self.assertIn(["tasks", "--project", "acme-1", "--json"], calls)
        self.assertIn(["status", "--project", "acme-1", "--json"], calls)
        self.assertIn(["tasks", "--project", "beta-1", "--json"], calls)
        self.assertIn(["status", "--project", "beta-1", "--json"], calls)

        # One project's own state moves past the listing text: its own message
        # changes while the other project's message stays where it was.
        mark = len(output())
        moved = json.loads(json.dumps(state))
        moved["projects"][0]["generation"] = 2
        moved["projects"][0]["state"] = "running the audit"
        self.set_state(moved)
        self.assertTrue(
            wait_for(
                lambda: "acme (acme-1): running the audit" in output()
            ),
            "the moved state of one project never appeared: %r" % output(),
        )
        movement = output()[mark:]
        self.assertIn("acme (acme-1): running the audit", movement)
        self.assertIn("beta (beta-1): task paused", movement)
        self.assertIn("beta (beta-1): task paused", output())
        self.assertIn("project: none (no project is set)", output())
        self.assertNotIn("project: acme", output())
        self.assertEqual(self.wait_for_exit(thread), 0)

    def test_each_projects_stage_transition_reaches_a_no_project_session(self) -> None:
        """A project's own release stage stays current without asking."""

        state = {
            "ok": True,
            "text": "Projects: 2\n* acme-1  acme\n* beta-1  beta",
            "projects": [
                {"id": "acme-1", "name": "acme"},
                {"id": "beta-1", "name": "beta"},
            ],
            "work": {
                "acme-1": {
                    "ok": True,
                    "tasks": [
                        {"id": "a-1", "state": "running", "title": "acme entry point"}
                    ],
                    "release": {
                        "version": "0.10.0",
                        "state": "running",
                        "stage": "audit",
                    },
                },
                "beta-1": {
                    "ok": True,
                    "tasks": [
                        {"id": "b-1", "state": "pending", "title": "beta entry point"}
                    ],
                    "release": {
                        "version": "0.10.0",
                        "state": "running",
                        "stage": "audit",
                    },
                },
            },
        }
        self.set_state(state)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(
            wait_for(
                lambda: "acme (acme-1): in progress: a-1 acme entry point"
                " \u00b7 release stage: audit" in output()
                and "beta (beta-1): release stage: audit"
                in output(),
            ),
            "each project's own stage never appeared: %r" % output(),
        )
        mark = len(output())
        moved = json.loads(json.dumps(state))
        moved["work"]["acme-1"]["release"]["stage"] = "finalize"
        self.set_state(moved)
        self.assertTrue(
            wait_for(
                lambda: "acme (acme-1): in progress: a-1 acme entry point"
                " \u00b7 release stage: finalize" in output(),
            ),
            "the moved stage of one project never appeared: %r" % output(),
        )
        text = output()
        movement = text[mark:]
        self.assertIn("\u25b8 release stage: finalize", movement)
        self.assertIn("release stage: audit", text)
        self.assertNotIn("beta (beta-1): release stage: finalize", text)
        self.assertIn("project: none (no project is set)", text)
        self.assertEqual(self.wait_for_exit(thread), 0)

    def test_a_listing_that_only_names_its_projects_shows_their_work(
        self,
    ) -> None:
        """A list that names its projects never stands in for their work."""

        state = json.loads(json.dumps(DAEMON_TWO))
        # The daemon's text is the list of the projects it holds and nothing
        # more: what each of them is doing is carried by the project's own
        # entry, and that work reaches the screen under its own key.
        state["text"] = "Projects: 2\n* acme-1  acme\n* beta-1  beta"
        state["projects"] = [
            {"id": "acme-1", "name": "acme", "state": "waiting for the review"},
            {"id": "beta-1", "name": "beta", "state": "running the audit"},
        ]
        self.set_state(state)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(
            wait_for(
                lambda: "acme (acme-1): waiting for the review" in output()
                and "beta (beta-1): running the audit" in output(),
            ),
            "the work each project states itself never appeared: %r" % output(),
        )
        text = output()
        self.assertIn("Projects: 2", text)
        self.assertIn("project: none (no project is set)", text)
        self.assertLess(text.index("acme (acme-1):"), text.index("beta (beta-1):"))

        # One project's work moves on: its own message changes while the other
        # project's message keeps its place on the screen.
        moved = json.loads(json.dumps(state))
        moved["projects"][0]["state"] = "finished the review"
        self.set_state(moved)
        self.assertTrue(
            wait_for(lambda: "acme (acme-1): finished the review" in output()),
            "the moved work of one project never appeared: %r" % output(),
        )
        text = output()
        self.assertIn("beta (beta-1): running the audit", text)
        self.assertIn("project: none (no project is set)", text)
        self.assertEqual(self.wait_for_exit(thread), 0)

    def test_work_that_moved_past_the_reports_text_still_appears(
        self,
    ) -> None:
        """A project whose state moved on is shown, though the text says the old one."""

        state = json.loads(json.dumps(DAEMON_TWO))
        # The daemon's text is the list it wrote earlier, with the work each
        # project was in at that moment; the projects themselves carry what
        # they are doing now.
        state["text"] = (
            "Projects: 2\n"
            "* acme-1  acme\n"
            "    gen 1  task paused\n"
            "* beta-1  beta\n"
            "    gen 1  task paused"
        )
        state["projects"] = [
            {"id": "acme-1", "name": "acme", "generation": 1, "state": "task paused"},
            {"id": "beta-1", "name": "beta", "generation": 1, "state": "task paused"},
        ]
        self.set_state(state)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(
            wait_for(lambda: "Projects: 2" in output()),
            "the list the daemon wrote never appeared: %r" % output(),
        )

        # Both projects are listed as paused; one of them moves on and the
        # list the daemon wrote for them is not rewritten, so the work that
        # moved is shown from the project's own state while the other
        # project's state keeps its place on the screen.
        moved = json.loads(json.dumps(state))
        moved["projects"][0]["generation"] = 2
        moved["projects"][0]["state"] = "running the audit"
        self.set_state(moved)
        self.assertTrue(
            wait_for(lambda: "acme (acme-1): running the audit" in output()),
            "the work of a project that moved past the report never appeared: %r"
            % output(),
        )
        text = output()
        self.assertIn("beta (beta-1): task paused", text)
        self.assertIn("Projects: 2", text)
        self.assertIn("project: none (no project is set)", text)
        self.assertEqual(self.wait_for_exit(thread), 0)

    def test_a_project_that_states_its_work_in_its_own_words_is_shown(
        self,
    ) -> None:
        """A project whose message is written as its text is shown with it."""

        state = json.loads(json.dumps(DAEMON_TWO))
        state["projects"] = [
            {"id": "acme-1", "name": "acme", "text": "the review is waiting"},
            {"id": "beta-1", "name": "beta", "text": "the audit is running"},
        ]
        self.set_state(state)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(
            wait_for(
                lambda: "acme (acme-1): the review is waiting" in output()
                and "beta (beta-1): the audit is running" in output(),
            ),
            "the message each project states itself never appeared: %r" % output(),
        )
        self.assertIn("project: none (no project is set)", output())
        self.assertEqual(self.wait_for_exit(thread), 0)

    def test_a_listing_states_its_projects_only_when_it_states_their_work(
        self,
    ) -> None:
        """A report's own text counts as their work only when it carries it."""

        entries = [
            {"id": "acme-1", "name": "acme", "state": "task paused"},
            {"id": "beta-1", "name": "beta", "state": "running the audit"},
        ]
        self.assertFalse(
            interactive.lists_its_projects(
                "Projects: 2\n* acme-1  acme\n* beta-1  beta", entries
            ),
            "a list that only names its projects was taken for their work",
        )
        self.assertTrue(
            interactive.lists_its_projects(
                "Projects: 2\n* acme-1  acme  task paused\n"
                "* beta-1  beta  running the audit",
                entries,
            )
        )
        self.assertFalse(
            interactive.lists_its_projects(
                "Projects: 2\n* acme-1  acme  task paused\n* beta-1  beta", entries
            ),
            "a list that states one project's work was taken for every project's",
        )

    def test_an_answer_never_runs_beside_a_read_of_the_state(self) -> None:
        self.set_state(SESSION_QUESTION)
        self.env["IDLE_STUB_BUSY"] = str(self.home / "busy")
        self.env["IDLE_STUB_SLOW"] = "session"
        self.env["IDLE_STUB_SLOW_SECONDS"] = "2.0"
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(
            wait_for(
                lambda: "which database should the service use?" in output()
            ),
            "the question the session reported was never shown: %r" % output(),
        )

        # While the state is being read the owner gives the answer: the answer
        # and the read are the same engine's, so they reach it one after the
        # other and neither acts on what the other is half done with.
        reads = len([call for call in self.calls() if call[0] == "session"])
        self.assertTrue(
            wait_for(
                lambda: len(
                    [call for call in self.calls() if call[0] == "session"]
                )
                > reads
            ),
            "the state was never read again beside the input: %r" % self.calls(),
        )
        self.type("\r")
        self.assertTrue(
            wait_for(lambda: any(call[0] == "answer" for call in self.calls())),
            "the answer never reached the engine: %r" % self.calls(),
        )
        time.sleep(2.5)
        overlap = self.home / "busy.overlap"
        self.assertFalse(
            overlap.exists(),
            "an answer and a read of the state ran at the same time: %r"
            % (overlap.read_text(encoding="utf-8") if overlap.exists() else ""),
        )
        self.assertEqual(self.wait_for_exit(thread), 0)

    def test_a_change_made_elsewhere_appears_with_the_next_request(self) -> None:
        self.set_state(STATE_ONE)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(wait_for(lambda: "release: 0.1.1 open" in output()))

        self.set_state(STATE_TWO)
        time.sleep(1.0)
        self.assertNotIn(
            "release: 0.1.2 closed",
            output(),
            "a state read while the owner was idle",
        )

        self.type("status\n")
        self.assertTrue(
            wait_for(lambda: "release: 0.1.2 closed" in output()),
            "the owner's request did not show the state that changed: %r"
            % output(),
        )
        self.assertIn("t-1  done", output())
        self.assertIn(["say", "--text", "status", "--json"], self.calls())
        self.assertEqual(self.wait_for_exit(thread), 0)

    def test_a_half_written_sentence_is_kept_and_sent_whole(self) -> None:
        self.set_state(STATE_ONE)
        _, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(wait_for(lambda: "release: 0.1.1 open" in output()))

        # A sentence begun while the session waits stays as it was written and
        # is sent whole once it is finished.
        self.type("sta")
        time.sleep(1.0)
        self.type("tus\n")
        self.assertTrue(
            wait_for(lambda: "the agent answered" in output()),
            "the sentence never reached the engine: %r" % output(),
        )
        self.assertIn(["say", "--text", "status", "--json"], self.calls())
        self.assertEqual(self.wait_for_exit(thread), 0)
        self.assertIn("session ended", output())

    def test_a_failure_is_stated_when_the_owner_asks_and_the_session_goes_on(
        self,
    ) -> None:
        self.set_state(STATE_ONE)
        self.fail_marker.write_text("down", encoding="utf-8")
        _, thread = self.start()
        output = self.out.getvalue
        time.sleep(1.0)
        self.assertNotIn(
            "the engine is down",
            output(),
            "a failure was stated while the owner was idle",
        )

        self.type("status\n")
        self.assertTrue(
            wait_for(lambda: "the engine is down" in output()),
            "the owner's request never stated the failure: %r" % output(),
        )
        self.assertIn("failed:", output())
        self.assertIn("next step:", output())

        # The engine comes back: the same session answers the next request.
        self.fail_marker.unlink()
        self.type("status\n")
        self.assertTrue(
            wait_for(lambda: "the agent answered" in output()),
            "the session stopped answering after a failure: %r" % output(),
        )
        self.assertEqual(self.wait_for_exit(thread), 0)
        self.assertIn("session ended", output())

    def test_input_that_ends_at_once_still_prompts_and_ends_cleanly(self) -> None:
        self.set_state(STATE_ONE)
        _, thread = self.start()
        code = self.wait_for_exit(thread)
        text = self.out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn(interactive.PROMPT, text)
        self.assertIn("session ended", text)


class LeavingSessionTest(IdleCase):
    """A session the owner leaves while work of the engine still goes on."""

    def setUp(self) -> None:
        super().setUp()
        self.release = self.home / "release-the-command"
        self.env["IDLE_STUB_STALL"] = "resume"
        self.env["IDLE_STUB_RELEASE"] = str(self.release)

    def test_leaving_the_session_ends_it_though_a_command_still_runs(self) -> None:
        self.set_state(STATE_ONE)
        session, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(wait_for(lambda: "release: 0.1.1 open" in output()))

        # The owner puts the session in a project and asks for a command step.
        session.switch_project("acme")
        self.type("/resume\n")
        self.assertTrue(
            wait_for(lambda: any(call[:1] == ["resume"] for call in self.calls())),
            "the command never reached the engine: %r" % (self.calls(),),
        )

        # Leaving ends the session although that command never answers.
        self.type("exit\n")
        self.end_input()
        thread.join(30)
        self.assertFalse(
            thread.is_alive(), "the client did not end after leaving the session"
        )
        self.assertEqual(self.code, [0])
        self.assertTrue(
            output().rstrip().endswith("session ended"),
            "the session did not part as it left: %r" % output()[-200:],
        )

        # The command the owner left comes back later; it no longer holds the
        # session open.
        self.release.write_text("go", encoding="utf-8")

    def test_leaving_ends_the_session_after_a_command_the_engine_refuses(
        self,
    ) -> None:
        """A refused command is stated, and leaving still ends the session."""
        self.set_state(STATE_ONE)
        self.env["IDLE_STUB_REFUSE"] = "resume"
        self.env.pop("IDLE_STUB_STALL")
        session, thread = self.start()
        output = self.out.getvalue
        self.assertTrue(wait_for(lambda: "release: 0.1.1 open" in output()))

        session.switch_project("acme")
        self.type("/resume\n")
        self.assertTrue(
            wait_for(lambda: "the work cannot be resumed" in output()),
            "the refused command was not stated: %r" % output(),
        )

        # The owner leaves: the session ends at once, though the command it asked
        # for was refused rather than answered.
        self.type("exit\n")
        self.end_input()
        thread.join(30)
        self.assertFalse(
            thread.is_alive(), "the client did not end after leaving the session"
        )
        self.assertEqual(self.code, [0])

    def test_leaving_ends_the_session_while_an_answer_is_arriving(self) -> None:
        """The owner leaves while a request is still being answered."""
        self.set_state(STATE_ONE)
        self.env["IDLE_STUB_STALL"] = "say"
        _, thread = self.start()
        self.assertTrue(wait_for(lambda: "release: 0.1.1 open" in self.out.getvalue()))

        # One request reaches the engine and stays unanswered; the owner leaves.
        self.type("hello agent\n")
        self.assertTrue(
            wait_for(lambda: any(call[:1] == ["say"] for call in self.calls())),
            "the message never reached the engine: %r" % (self.calls(),),
        )
        self.type("exit\n")
        self.end_input()
        thread.join(30)
        self.assertFalse(
            thread.is_alive(), "the client did not end after leaving the session"
        )
        self.assertEqual(self.code, [0])

        # The stopped request no longer holds anything open.
        self.release.write_text("go", encoding="utf-8")

    def test_a_request_that_ended_unexpectedly_holds_no_session(self) -> None:
        """One request that ended without running to its end frees the session."""
        self.set_state(STATE_ONE)
        session, thread = self.start()
        self.assertTrue(wait_for(lambda: "release: 0.1.1 open" in self.out.getvalue()))

        class Ended(RuntimeError):
            """The request stopped before it reached its own end."""

        def broken() -> None:
            raise Ended()

        # The request ends inside its own work, before it reaches its end.
        session.show_section = broken
        session.active = True
        with self.assertRaises(Ended):
            session.work({"kind": "say", "text": "a message", "lang": "en"})
        self.assertFalse(
            session.active,
            "a request that ended still counted as the running work",
        )

        # The session still ends when the owner leaves.
        self.type("exit\n")
        self.end_input()
        thread.join(30)
        self.assertFalse(
            thread.is_alive(), "the client did not end after leaving the session"
        )
        self.assertEqual(self.code, [0])


if __name__ == "__main__":
    unittest.main()
