"""The persistent live indicator of the current action while a request is in flight.

From the moment a request is submitted the screen carries one indicator that
stays visible for the whole wait, shows a clear in-progress label before a
concrete action is reported, then names the action the engine actually reported
and updates in place as newer actions arrive. It coexists with the input window,
the working-state section and the conversation, survives a terminal resize
cleanly, and leaves the screen as soon as the turn ends.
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

from forgel_code import interactive, markup, screen  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from forgel_code.terminal import Terminal  # noqa: E402
from tests.display import Display  # noqa: E402
from tests.fake_daemon import close_session, start_daemon  # noqa: E402

PROMPT = "forgel> "
MARKER = screen.INDICATOR_MARKER
GENERIC = interactive._message("indicator_generic", "en")
ACTION = interactive._message("indicator_action", "en")


def indicator_row_text(action: str = "") -> str:
    text = ACTION % action if action else GENERIC
    return MARKER + " " + text


STUB_ENGINE = textwrap.dedent(
    """\
    import json
    import os
    import sys
    import time

    argv = sys.argv[1:]
    command = argv[0] if argv else ""
    STATE = os.environ["INDICATOR_STUB_STATE"]
    LOG = os.environ.get("INDICATOR_STUB_LOG") or ""
    PROJECT = os.environ.get("INDICATOR_STUB_PROJECT") or ""


    def emit(payload):
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + chr(10))
        sys.stdout.flush()


    def read_state():
        try:
            with open(STATE, encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return {}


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
        emit({"ok": True, "kind": "session", "text": "session",
              "session": "local", "project": None, "questions": []})
    elif command == "tasks":
        emit({"ok": True, "tasks": read_state().get("tasks") or []})
    elif command == "status":
        emit({"ok": True, "release": {"version": "0.10.0", "state": "running"}})
    elif command == "say":
        steps = read_state().get("say") or []
        for step in steps:
            if "sleep" in step:
                time.sleep(float(step["sleep"]))
            elif "action" in step:
                emit(dict(step["action"]))
            elif "text" in step:
                payload = {"kind": "text", "text": step["text"]}
                if PROJECT:
                    payload["project"] = PROJECT
                emit(payload)
            elif "error" in step:
                sys.stderr.write(step["error"] + chr(10))
                raise SystemExit(3)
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
    script = directory / "indicator_stub.py"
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

    def all_rows(self) -> list:
        return list(self.display.history) + self.visible_rows()


def wait_for(predicate, timeout: float = 20.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class IndicatorCase(unittest.TestCase):
    """A session on an active project whose request the test drives."""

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
                "INDICATOR_STUB_STATE": str(self.state_file),
                "INDICATOR_STUB_LOG": str(self.log),
                "INDICATOR_STUB_PROJECT": self.project,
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

    def state(self, say, tasks=None) -> dict:
        return {"say": list(say or []), "tasks": list(tasks or [])}

    def open(self, tasks=None) -> None:
        if tasks is not None:
            self.set_state(self.state([], tasks))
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

    def indicator_rows(self) -> list:
        return [
            row for row in self.visible_rows()
            if row.startswith(MARKER + " ") and "current action:" in row
        ]

    def visible_rows(self) -> list:
        return self.screen.visible_rows()

    def shown(self) -> str:
        return self.screen.text()

    def calls(self):
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def frame(self, width: int) -> tuple:
        rows = self.visible_rows()
        tops = [i for i, row in enumerate(rows) if row.startswith(screen.INPUT_TOP_LEFT)]
        bottoms = [
            i for i, row in enumerate(rows) if row.startswith(screen.INPUT_BOTTOM_LEFT)
        ]
        self.assertEqual(len(tops), 1, "\n".join(rows))
        self.assertEqual(len(bottoms), 1, "\n".join(rows))
        self.assertLess(tops[0], bottoms[0], "\n".join(rows))
        for index in range(tops[0], bottoms[0] + 1):
            self.assertEqual(screen.visible_width(rows[index]), width, rows[index])
        for row in rows[bottoms[0] + 1 + screen.BLOCK_ROWS:]:
            self.assertEqual(row.strip(), "", "a stray row stayed below the window")
        return rows, tops[0], bottoms[0]


class PresenceTest(IndicatorCase):
    """The indicator appears at submission, persists and leaves at the end."""

    def test_indicator_appears_at_submission_persists_and_leaves(self) -> None:
        self.set_state(
            self.state(
                [
                    {"sleep": 1.0},
                    {"text": "The answer arrived."},
                    {"final": {"ok": True}},
                ]
            )
        )
        self.open()
        self.session.submit("do the work")
        self.assertIn(indicator_row_text(), self.shown())
        # The indicator stays visible through a long wait with no output.
        time.sleep(0.5)
        self.assertIn(indicator_row_text(), self.shown())
        self.assertEqual(len(self.indicator_rows()), 1, self.visible_rows())
        self.assertTrue(
            self.session.wait_for_idle(30.0),
            "the request never ended:\n%s" % self.shown(),
        )
        shown = self.shown()
        self.assertNotIn("current action:", shown)
        self.assertNotIn(indicator_row_text(), shown)
        self.assertIsNone(self.session.composition.indicator)
        self.assertIn("The answer arrived.", shown)

    def test_error_removes_the_indicator(self) -> None:
        self.set_state(
            self.state(
                [
                    {"sleep": 0.3},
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
                    {"error": "the engine failed"},
                ]
            )
        )
        self.open()
        self.session.submit("do the work")
        self.assertTrue(
            wait_for(
                lambda: indicator_row_text("read_file src/app.py") in self.shown()
            ),
            "the reported action never appeared:\n%s" % self.shown(),
        )
        self.assertTrue(self.session.wait_for_idle(30.0))
        shown = self.shown()
        self.assertNotIn("current action:", shown)
        self.assertIsNone(self.session.composition.indicator)

    def test_cancellation_removes_the_indicator(self) -> None:
        self.set_state(
            self.state(
                [
                    {
                        "action": {
                            "kind": "action",
                            "id": "call-1",
                            "tool": "run_tests",
                            "target": "tests",
                            "state": "started",
                        }
                    },
                    {"sleep": 5.0},
                    {"text": "too late"},
                    {"final": {"ok": True}},
                ]
            )
        )
        self.open()
        self.session.submit("do the work")
        self.assertTrue(
            wait_for(lambda: indicator_row_text("run_tests tests") in self.shown()),
            "the reported action never appeared:\n%s" % self.shown(),
        )
        self.session.interrupt()
        self.assertTrue(self.session.wait_for_idle(10.0))
        shown = self.shown()
        self.assertNotIn("current action:", shown)
        self.assertIsNone(self.session.composition.indicator)


class LiveActionTest(IndicatorCase):
    """The indicator names each reported action and replaces the old one."""

    def test_reported_actions_replace_each_other_in_place(self) -> None:
        self.set_state(
            self.state(
                [
                    {"sleep": 0.5},
                    {
                        "action": {
                            "kind": "action",
                            "id": "call-1",
                            "tool": "read_file",
                            "target": "src/app.py",
                            "state": "started",
                        }
                    },
                    {"sleep": 0.5},
                    {
                        "action": {
                            "kind": "action",
                            "id": "call-2",
                            "tool": "run_tests",
                            "target": "tests",
                            "state": "started",
                        }
                    },
                    {"sleep": 0.5},
                    {"text": "Done."},
                    {"final": {"ok": True}},
                ]
            )
        )
        self.open()
        self.session.submit("do the work")
        self.assertIn(indicator_row_text(), self.shown())
        self.assertTrue(
            wait_for(
                lambda: indicator_row_text("read_file src/app.py") in self.shown()
            ),
            "the first action never appeared:\n%s" % self.shown(),
        )
        self.assertNotIn(indicator_row_text(), self.shown())
        self.assertEqual(len(self.indicator_rows()), 1, self.visible_rows())
        self.assertTrue(
            wait_for(
                lambda: indicator_row_text("run_tests tests") in self.shown()
            ),
            "the second action never appeared:\n%s" % self.shown(),
        )
        self.assertNotIn("read_file src/app.py", self.visible_rows())
        self.assertEqual(len(self.indicator_rows()), 1, self.visible_rows())
        self.assertTrue(self.session.wait_for_idle(30.0))
        self.assertNotIn("current action:", self.shown())

    def test_a_burst_of_updates_leaves_one_indicator_with_the_newest_action(
        self,
    ) -> None:
        steps = []
        for number in range(12):
            steps.append(
                {
                    "action": {
                        "kind": "action",
                        "id": "call-%d" % number,
                        "tool": "step_%02d" % number,
                        "target": "part-%d" % number,
                        "state": "started",
                    }
                }
            )
        steps.extend([{"sleep": 0.4}, {"text": "Done."}, {"final": {"ok": True}}])
        self.set_state(self.state(steps))
        self.open()
        self.session.submit("do the work")
        self.assertTrue(
            wait_for(
                lambda: indicator_row_text("step_11 part-11") in self.shown()
            ),
            "the newest action never appeared:\n%s" % self.shown(),
        )
        rows = self.visible_rows()
        indicator_rows = self.indicator_rows()
        self.assertEqual(len(indicator_rows), 1, rows)
        self.assertIn("step_11 part-11", indicator_rows[0])
        for number in range(11):
            self.assertNotIn("step_%02d" % number, "\n".join(indicator_rows))
        self.assertTrue(self.session.wait_for_idle(30.0))
        self.assertNotIn("current action:", self.shown())


class CoexistenceTest(IndicatorCase):
    """Typing, the other regions and a resize stay intact while it shows."""

    def test_typing_and_submitting_while_the_indicator_is_shown(self) -> None:
        self.set_state(
            self.state(
                [
                    {"sleep": 2.0},
                    {"text": "First answer."},
                    {"final": {"ok": True}},
                ],
                tasks=[
                    {"id": "t-1", "state": "running", "title": "watch the work"}
                ],
            )
        )
        self.open()
        self.session.submit("first request")
        self.assertIn(indicator_row_text(), self.shown())
        self.frame(self.size[0])
        section_before = [
            row for row in self.visible_rows() if row.startswith(("in progress: ", "completed ", "queued "))
        ]
        self.assertTrue(section_before, self.visible_rows())

        for character in "abc":
            self.session.dispatch(Key("char", character))
        self.assertEqual(self.session.composer.text(), "abc")
        rows = self.visible_rows()
        self.assertTrue(any((PROMPT + "abc") in row for row in rows), rows)
        self.assertIn(indicator_row_text(), "\n".join(rows))
        self.frame(self.size[0])
        section_after = [
            row for row in rows if row.startswith(("in progress: ", "completed ", "queued "))
        ]
        self.assertEqual(section_after, section_before)

        # Submitting the next message while the first is still in flight keeps
        # the indicator and the input window intact and queues the message.
        self.session.dispatch(Key("enter"))
        self.assertEqual(self.session.composer.text(), "")
        self.assertTrue(self.session.queued or self.session.active)
        self.frame(self.size[0])
        with self.session.queue_lock:
            self.assertEqual(len(self.session.queued), 1)
        self.assertIn(indicator_row_text(), self.shown())
        self.assertTrue(self.session.wait_for_idle(30.0))
        said = [call for call in self.calls() if call[:1] == ["say"]]
        self.assertEqual(len(said), 2, said)
        self.assertNotIn("current action:", self.shown())

    def test_resize_while_the_indicator_is_shown_leaves_the_screen_clean(
        self,
    ) -> None:
        self.set_state(
            self.state(
                [
                    {
                        "action": {
                            "kind": "action",
                            "id": "call-1",
                            "tool": "read_file",
                            "target": "src/app.py",
                            "state": "started",
                        }
                    },
                    {"sleep": 0.8},
                    {
                        "action": {
                            "kind": "action",
                            "id": "call-2",
                            "tool": "run_tests",
                            "target": "tests",
                            "state": "started",
                        }
                    },
                    {"sleep": 0.8},
                    {"text": "Done."},
                    {"final": {"ok": True}},
                ]
            )
        )
        self.open()
        self.session.submit("do the work")
        self.assertTrue(
            wait_for(
                lambda: indicator_row_text("read_file src/app.py") in self.shown()
            ),
            "the first action never appeared:\n%s" % self.shown(),
        )
        self.screen.display.resize(64, 20)
        self.session.terminal.size_override = (64, 20)
        self.session.paint()
        rows, _top, _bottom = self.frame(64)
        self.assertIn(
            indicator_row_text("read_file src/app.py"), "\n".join(rows)
        )
        self.assertTrue(
            wait_for(
                lambda: indicator_row_text("run_tests tests")
                in "\n".join(self.visible_rows())
            ),
            "the update after the resize never appeared:\n%s" % self.shown(),
        )
        rows, _top, _bottom = self.frame(64)
        indicator_rows = self.indicator_rows()
        self.assertEqual(len(indicator_rows), 1, rows)
        self.assertIn("run_tests tests", indicator_rows[0])
        self.assertTrue(self.session.wait_for_idle(30.0))
        self.frame(64)
        self.assertNotIn("current action:", self.shown())


class TrackingDisplay(Display):
    """A display that records which rows were written and whether it was erased."""

    def __init__(self, columns: int = 80, lines: int = 24) -> None:
        super().__init__(columns, lines)
        self.written_rows: set = set()
        self.erased_below = 0

    def _put(self, character: str) -> None:
        self.written_rows.add(len(self.history) + self.row)
        super()._put(character)

    def _control(self, parameters: str, final: str) -> None:
        if final == "J":
            self.erased_below += 1
        super()._control(parameters, final)


class InPlaceTest(unittest.TestCase):
    """Rapid indicator updates touch only the indicator row."""

    def labels(self) -> dict:
        return interactive._screen_labels("en")

    def test_burst_updates_rewrite_only_the_indicator_row(self) -> None:
        comp = screen.Composition(self.labels(), markup.RAW)
        comp.set_work(["state: ready for the next message"], ["project: acme"])
        comp.set_section(
            [
                "in progress: t-1 watch the work",
                "queued 1, next: t-2 more work",
            ]
        )
        comp.add_owner("an earlier question")
        comp.add_answer()
        comp.append_text("an answer already written out")
        comp.finish(screen.DONE)
        display = TrackingDisplay(80, 24)
        painter = screen.ScreenPainter(display.write, 80)
        painter.paint(comp, 80, 24, "typed", PROMPT, 5)
        before_history = list(display.history)

        comp.set_indicator("read_file src/app.py")
        painter.paint(comp, 80, 24, "typed", PROMPT, 5)
        rows = ["".join(row).rstrip() for row in display.rows]
        indicator_index = next(
            index for index, row in enumerate(rows) if row.startswith(MARKER + " ")
        )
        painted_rows = list(rows)
        row_count = len(rows)
        caret = painter.caret

        display.written_rows.clear()
        display.erased_below = 0
        for number in range(20):
            comp.set_indicator("step_%02d target_%02d" % (number, number))
            painter.paint(comp, 80, 24, "typed", PROMPT, 5)
        after_rows = ["".join(row).rstrip() for row in display.rows]
        self.assertEqual(len(after_rows), row_count)
        self.assertEqual(display.written_rows, {indicator_index})
        self.assertEqual(display.erased_below, 0)
        self.assertEqual(display.history, before_history)
        self.assertEqual(painter.caret, caret)
        indicators = [
            row for row in after_rows if row.startswith(MARKER + " ")
        ]
        self.assertEqual(len(indicators), 1, after_rows)
        self.assertIn("step_19 target_19", indicators[0])
        self.assertNotIn(
            "read_file", "\n".join(after_rows), "the superseded action stayed"
        )
        self.assertTrue(any((PROMPT + "typed") in row for row in after_rows))
        # Everything outside the indicator row stayed exactly as it was.
        for index, row in enumerate(after_rows):
            if index == indicator_index:
                continue
            self.assertEqual(row, painted_rows[index])


if __name__ == "__main__":
    unittest.main()
