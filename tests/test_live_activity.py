"""The session renders the live activity the engine reports, continuously.

While a request runs and while the owner sits at the prompt, the reported task
status changes and release stage transitions appear in the dialog as their own
entries, in the order the engine reports them, and stay in the scrollback.
Activity arriving while the owner types keeps the typed text and the input
window intact, arrives while a question waits without dismissing it, and leaves
the screen clean after a window resize. A report that says nothing new writes
nothing at all.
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

from forgel_code import interactive, screen  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from forgel_code.terminal import Terminal  # noqa: E402
from tests.display import Display  # noqa: E402
from tests.fake_daemon import close_session, start_daemon  # noqa: E402

PROMPT = "forgel> "

ACTIVITY_MARKER = screen.ACTIVITY_MARKER

STUB_ENGINE = textwrap.dedent(
    """\
    import json
    import os
    import sys
    import time

    argv = sys.argv[1:]
    command = argv[0] if argv else ""
    STATE = os.environ["ACTIVITY_STUB_STATE"]
    LOG = os.environ.get("ACTIVITY_STUB_LOG") or ""
    PROJECT = os.environ.get("ACTIVITY_STUB_PROJECT") or ""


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


    if LOG:
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv, ensure_ascii=False) + chr(10))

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
        state = read_state()
        emit({"ok": True, "kind": "session", "text": "session",
              "session": "local", "project": None,
              "questions": state.get("questions") or []})
    elif command == "tasks":
        emit({"ok": True, "tasks": read_state().get("tasks") or []})
    elif command == "status":
        state = read_state()
        release = {"version": "0.10.0", "state": "running"}
        if state.get("stage"):
            release["stage"] = state["stage"]
        emit({"ok": True, "release": release})
    elif command == "answer":
        emit({"ok": True, "kind": "answer", "text": "The answer is recorded."})
    elif command == "use":
        emit({"ok": True, "kind": "use", "text": "selected " + PROJECT})
    elif command == "say":
        steps = read_state().get("say") or []
        for step in steps:
            if "sleep" in step:
                time.sleep(float(step["sleep"]))
            elif "publish" in step:
                publish(step["publish"])
            elif "action" in step:
                emit(dict(step["action"]))
            elif "text" in step:
                payload = {"kind": "text", "text": step["text"]}
                if PROJECT:
                    payload["project"] = PROJECT
                emit(payload)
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
    script = directory / "activity_stub.py"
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


class Window(Display):
    """A terminal whose window changes size, as dragging its edge does."""

    def resize(self, columns: int, lines: int) -> None:
        columns, lines = max(1, columns), max(1, lines)
        self.rows = [self._cells(row, columns) for row in self.rows]
        self.columns = columns
        self.column = min(self.column, columns - 1)
        while len(self.rows) > lines and self.row >= lines:
            self.history.append("".join(self.rows[0]).rstrip())
            self.rows.pop(0)
            self.row -= 1
        del self.rows[lines:]
        while len(self.rows) < lines:
            self.rows.append([" "] * columns)
        self.lines = lines
        self.row = min(self.row, lines - 1)

    @staticmethod
    def _cells(row: list, columns: int) -> list:
        cells = list(row[:columns])
        cells.extend([" "] * (columns - len(cells)))
        return cells


class Screen(io.StringIO):
    """Output that is a terminal: what is written is drawn on its display."""

    def __init__(self, columns: int = 90, lines: int = 30) -> None:
        super().__init__()
        self.display = Window(columns, lines)
        self.output = ""

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.output += text
        self.display.write(text)
        return len(text)

    def text(self) -> str:
        return self.display.text()

    def visible_rows(self) -> list:
        return ["".join(row).rstrip() for row in self.display.rows]


def wait_for(predicate, timeout: float = 20.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class ActivityCase(unittest.TestCase):
    """A session on an active project whose work the test moves."""

    size = (90, 30)
    project = "acme"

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
                "ACTIVITY_STUB_STATE": str(self.state_file),
                "ACTIVITY_STUB_LOG": str(self.log),
                "ACTIVITY_STUB_PROJECT": self.project or "",
            }
        )
        self.daemon.env = dict(os.environ)
        self.set_state(self.state([]))

    def restore(self, saved: dict) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def set_state(self, value) -> None:
        temporary = self.state_file.with_name("state.json.tmp")
        temporary.write_text(json.dumps(value), encoding="utf-8")
        os.replace(temporary, self.state_file)

    def state(self, tasks, stage="", say=None, questions=None) -> dict:
        return {
            "tasks": list(tasks),
            "stage": stage,
            "say": list(say or []),
            "questions": list(questions or []),
        }

    def open(self, tasks=None, stage: str = "audit") -> None:
        if tasks is not None:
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

    def calls(self):
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]


class LiveActivityTest(ActivityCase):
    """Reported activity is shown as entries while the work runs."""

    def test_status_stage_and_tool_activity_appear_in_order_and_stay(self) -> None:
        self.set_state(
            self.state(
                [
                    {"id": "t-1", "state": "running", "title": "open the entry point"},
                    {"id": "t-2", "state": "ready", "title": "record the decision"},
                ],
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
                                {
                                    "id": "t-3",
                                    "state": "ready",
                                    "title": "publish the release",
                                },
                            ],
                            "stage": "audit",
                        }
                    },
                    {"sleep": 0.7},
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
                    {"sleep": 0.7},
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
                                {
                                    "id": "t-3",
                                    "state": "running",
                                    "title": "publish the release",
                                },
                            ],
                            "stage": "finalize",
                        }
                    },
                    {"sleep": 0.7},
                    {"text": "The work moves on."},
                    {"final": {"ok": True}},
                ],
            )
        )
        self.open()
        self.session.submit("move the work")
        self.assertTrue(
            self.session.wait_for_idle(30.0),
            "the request never ended:\n%s" % self.screen.text(),
        )
        rows = self.rows()
        transitions = [
            "%s task t-1 open the entry point: running → done" % ACTIVITY_MARKER,
            "%s task t-2 record the decision: ready → running" % ACTIVITY_MARKER,
            "%s task t-2 record the decision: running → done" % ACTIVITY_MARKER,
            "%s task t-3 publish the release: ready → running" % ACTIVITY_MARKER,
            "%s release stage: finalize" % ACTIVITY_MARKER,
        ]
        positions = [
            next(index for index, row in enumerate(rows) if line in row)
            for line in transitions
        ]
        self.assertEqual(positions, sorted(positions), "\n".join(rows))
        # The tool activity is its own entry, apart from the ordinary text.
        action_rows = [row for row in rows if row.startswith(screen.ACTION_MARKER)]
        self.assertTrue(
            any("read_file" in row and "src/app.py" in row for row in action_rows),
            "\n".join(rows),
        )
        # The ordinary answer text is still dialog text, not an activity entry.
        answer_rows = [row for row in rows if "The work moves on." in row]
        self.assertTrue(answer_rows, "\n".join(rows))
        self.assertFalse(
            any(row.startswith(ACTIVITY_MARKER) for row in answer_rows),
            answer_rows,
        )
        # Every entry stays in the session after the request has ended.
        shown = self.screen.text()
        for line in transitions:
            self.assertIn(line, shown)
        # The section names the work in progress and the stage reached last.
        section = "\n".join(self.session.section)
        self.assertIn("in progress: t-3 publish the release", section)
        self.assertIn("release stage: finalize", section)


class IdleActivityTest(ActivityCase):
    """Activity continues while the owner sits at the prompt."""

    def test_activity_arrives_while_the_owner_is_idle_without_typing(self) -> None:
        self.set_state(
            self.state(
                [{"id": "t-1", "state": "running", "title": "open the entry point"}],
                "audit",
            )
        )
        read_fd, write_fd = os.pipe()
        reader = os.fdopen(read_fd, "r", encoding="utf-8")
        out = io.StringIO()
        session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            self.store,
            out,
            reader,
        )
        outcome: list = []
        thread = threading.Thread(
            target=lambda: outcome.append(session.run()), daemon=True
        )
        thread.start()

        def stop() -> None:
            try:
                os.close(write_fd)
            except OSError:
                pass
            thread.join(30)
            reader.close()

        self.addCleanup(stop)
        self.assertTrue(
            wait_for(
                lambda: "t-1  running" in out.getvalue()
                and "release: 0.10.0 running" in out.getvalue()
            ),
            "the opening state never appeared: %r" % out.getvalue(),
        )
        before = out.getvalue()
        # Nothing changed: the idle session writes nothing at all.
        time.sleep(2.2)
        self.assertEqual(out.getvalue(), before, "an unchanged state was repeated")

        self.set_state(
            self.state(
                [
                    {"id": "t-1", "state": "done", "title": "open the entry point"},
                    {"id": "t-2", "state": "running", "title": "record the decision"},
                ],
                "finalize",
            )
        )
        self.assertTrue(
            wait_for(
                lambda: "%s task t-1 open the entry point: running → done"
                % ACTIVITY_MARKER in out.getvalue()
                and "%s release stage: finalize" % ACTIVITY_MARKER
                in out.getvalue()
            ),
            "the reported change never reached the idle session: %r" % out.getvalue(),
        )
        self.assertEqual(
            [call for call in self.calls() if call[:1] == ["say"]],
            [],
            "activity was only shown after a request of the owner's own",
        )
        os.close(write_fd)
        write_fd = -1
        thread.join(30)
        self.assertEqual(outcome, [0])

    def test_a_same_report_repeated_adds_no_entry(self) -> None:
        self.open(
            tasks=[{"id": "t-1", "state": "running", "title": "open the entry point"}],
            stage="audit",
        )
        before = self.screen.output
        for _ in range(3):
            self.session.read_reported_state()
        self.assertEqual(
            self.screen.output, before, "a read that found the same work wrote"
        )
        self.assertIn(
            "%s release stage: audit" % ACTIVITY_MARKER, self.screen.text()
        )

        self.set_state(
            self.state(
                [{"id": "t-1", "state": "done", "title": "open the entry point"}],
                "finalize",
            )
        )
        self.session.read_reported_state()
        shown = self.screen.text()
        entry = "%s task t-1 open the entry point: running → done" % ACTIVITY_MARKER
        stage = "%s release stage: finalize" % ACTIVITY_MARKER
        self.assertEqual(shown.count(entry), 1, shown)
        self.assertEqual(shown.count(stage), 1, shown)

        # The next reads report the same state and repeat neither entry.
        mark = self.screen.output
        for _ in range(3):
            self.session.read_reported_state()
        self.assertEqual(self.screen.output, mark, "the last entry was repeated")


class ActivityCoexistsTest(ActivityCase):
    """Activity does not disturb typing, a waiting question or a resize."""

    def test_typed_text_is_preserved_and_not_submitted_by_activity(self) -> None:
        self.open(
            tasks=[{"id": "t-1", "state": "running", "title": "open the entry point"}],
            stage="audit",
        )
        for character in "abc":
            self.session.dispatch(Key("char", character))
        self.set_state(
            self.state(
                [{"id": "t-1", "state": "done", "title": "open the entry point"}],
                "finalize",
            )
        )
        self.session.read_reported_state()
        self.assertEqual(self.session.composer.text(), "abc")
        self.assertNotIn(
            ["say"],
            [call[:1] for call in self.calls()],
            "the typed text was submitted by arriving activity",
        )
        shown = self.screen.text()
        self.assertIn(
            "%s task t-1 open the entry point: running → done" % ACTIVITY_MARKER,
            shown,
        )
        self.assertIn(PROMPT + "abc", shown)

        self.session.dispatch(Key("enter"))
        self.assertTrue(self.session.wait_for_idle(20.0))
        said = [call for call in self.calls() if call[:1] == ["say"]]
        self.assertTrue(said, self.calls())
        self.assertEqual(said[-1][said[-1].index("--text") + 1], "abc")

    def test_activity_arrives_while_a_question_waits_and_keeps_it(self) -> None:
        question = {
            "project": "acme",
            "id": "q-database",
            "question": "which database should the service use?",
            "state": "pending",
            "options": [
                {"id": "postgres", "label": "Postgres"},
                {"id": "sqlite", "label": "SQLite"},
            ],
        }
        self.open(
            tasks=[{"id": "t-1", "state": "running", "title": "open the entry point"}],
            stage="audit",
        )
        self.set_state(
            self.state(
                [{"id": "t-1", "state": "running", "title": "open the entry point"}],
                "audit",
                questions=[question],
            )
        )
        self.session.read_reported_state()
        self.assertIn("which database should the service use?", self.screen.text())
        self.assertTrue(self.session.pending_questions())
        # The work moves while the question waits: the new entry appears and
        # the question keeps its place and its priority.
        self.set_state(
            self.state(
                [{"id": "t-1", "state": "done", "title": "open the entry point"}],
                "finalize",
                questions=[question],
            )
        )
        self.session.read_reported_state()
        shown = self.screen.text()
        self.assertIn(
            "%s task t-1 open the entry point: running → done" % ACTIVITY_MARKER,
            shown,
        )
        self.assertIn("which database should the service use?", shown)
        self.assertTrue(self.session.pending_questions())
        # The question still takes the owner's key before the message input.
        self.session.dispatch(Key("enter"))
        self.assertTrue(
            wait_for(lambda: any(call[:1] == ["answer"] for call in self.calls())),
            "the waiting question was not answered: %r" % self.calls(),
        )

    def test_resize_while_activity_is_shown_leaves_the_screen_clean(self) -> None:
        self.open(
            tasks=[{"id": "t-1", "state": "running", "title": "open the entry point"}],
            stage="audit",
        )
        self.set_state(
            self.state(
                [
                    {"id": "t-1", "state": "done", "title": "open the entry point"},
                    {"id": "t-2", "state": "running", "title": "record the decision"},
                ],
                "finalize",
            )
        )
        self.session.read_reported_state()
        entry = "%s task t-1 open the entry point: running → done" % ACTIVITY_MARKER
        self.assertIn(entry, self.screen.text())

        self.screen.display.resize(64, 20)
        self.session.terminal.size_override = (64, 20)
        self.session.paint()

        rows = self.screen.visible_rows()
        tops = [i for i, row in enumerate(rows) if row.startswith(screen.INPUT_TOP_LEFT)]
        bottoms = [
            i for i, row in enumerate(rows) if row.startswith(screen.INPUT_BOTTOM_LEFT)
        ]
        self.assertEqual(len(tops), 1, "\n".join(rows))
        self.assertEqual(len(bottoms), 1, "\n".join(rows))
        self.assertLess(tops[0], bottoms[0], "\n".join(rows))
        for index in range(tops[0], bottoms[0] + 1):
            self.assertEqual(screen.visible_width(rows[index]), 64, rows[index])
        for row in rows[bottoms[0] + 1 + screen.BLOCK_ROWS:]:
            self.assertEqual(row.strip(), "", "a stray row stayed below the window")
        section_rows = [
            row
            for row in rows[:tops[0]]
            if row.startswith(("in progress: ", "completed ", "queued "))
        ]
        self.assertLessEqual(len(section_rows), screen.MAX_SECTION_ROWS, rows)
        self.assertTrue(section_rows, rows)
        # The activity entry stays in the terminal's scrollback after the resize
        # and the section follows the work at the new size.
        self.assertIn(entry, self.screen.text())
        self.assertIn("in progress: t-2 record the decision", "\n".join(rows))


if __name__ == "__main__":
    unittest.main()
