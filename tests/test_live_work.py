"""The running work and its progress, shown live in the working-state section.

While a request runs the section names the work in progress — the task the
engine reports as being worked on, and the stage a running release has reached —
and follows it as it moves, in place and within the section's two rows. When the
work ends the section settles on the outcome that work actually reached, and
progress touches nothing but the section and the input line: the journal above
it keeps every row, a selection on it stays, and the text the owner is typing is
never taken away.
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
from forgel_code.terminal import RESET, SHOW_CURSOR, Terminal  # noqa: E402
from tests.display import Display  # noqa: E402
from tests.fake_daemon import close_session, start_daemon  # noqa: E402

PROMPT = "forgel> "

# The rows of the section, whatever it is saying: the work it names, its stage
# and the outcome it settled on.
SECTION_PREFIXES = (
    "in progress: ",
    "completed ",
    "queued ",
    "release stage: ",
    "no task in progress",
    "no project selected",
)

# A stand-in engine that runs a scripted piece of work: while a request is open
# it publishes what the project's tasks and the release stage are, so a read
# made meanwhile reports the work moving. A request that fails ends with the
# engine's own failure, and one that is stopped keeps running until the client
# stops it.
STUB_ENGINE = textwrap.dedent(
    """\
    import json
    import os
    import sys
    import time

    argv = sys.argv[1:]
    command = argv[0] if argv else ""
    STATE = os.environ["LIVE_STUB_STATE"]
    OPEN = os.environ.get("LIVE_STUB_OPEN") or ""

    def option(name):
        for index, argument in enumerate(argv):
            if argument == name and index + 1 < len(argv):
                return argv[index + 1]
            if argument.startswith(name + "="):
                return argument.split("=", 1)[1]
        return ""

    # The project the request being answered acts on, named on its messages.
    PROJECT = option("--project")


    def publish(tasks=(), stage=""):
        value = {"tasks": list(tasks), "stage": stage}
        temporary = STATE + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(value, handle)
        os.replace(temporary, STATE)


    def read_state():
        try:
            with open(STATE, encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return {}


    def emit(payload):
        if PROJECT and "project" not in payload and payload.get("kind") == "text":
            # The work a request reports belongs to the project it acts on.
            payload = dict(payload, project=PROJECT)
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + chr(10))
        sys.stdout.flush()


    def mark(text):
        if OPEN:
            with open(OPEN, "w", encoding="utf-8") as handle:
                handle.write(text)


    def unmark():
        if OPEN:
            try:
                os.unlink(OPEN)
            except OSError:
                pass


    def text_option():
        for index, argument in enumerate(argv):
            if argument == "--text" and index + 1 < len(argv):
                return argv[index + 1]
            if argument.startswith("--text="):
                return argument.split("=", 1)[1]
        return ""


    def say(text):
        mark(text)
        if text.startswith("watch the work"):
            publish([{"id": "t-1", "state": "running", "title": "open the entry point"},
                     {"id": "t-2", "state": "ready", "title": "record the decision"}])
            time.sleep(1.2)
            publish([{"id": "t-1", "state": "done", "title": "open the entry point"},
                     {"id": "t-2", "state": "running", "title": "record the decision"}])
            time.sleep(1.2)
            publish([{"id": "t-1", "state": "done", "title": "open the entry point"},
                     {"id": "t-2", "state": "done", "title": "record the decision"}])
            emit({"kind": "text", "text": "The work is done."})
        elif text.startswith("run the release"):
            publish((), "audit")
            time.sleep(1.2)
            emit({"kind": "text", "text": chr(10) + "The release is being audited."})
            publish((), "finalize")
            time.sleep(1.2)
            emit({"kind": "text", "text": chr(10) + "The release is being finalized."})
            publish(())
            emit({"kind": "text", "text": chr(10) + "The release is published."})
        elif text.startswith("quiet work"):
            publish([{"id": "t-5", "state": "running", "title": "wait for the check"}])
            time.sleep(2.4)
            emit({"kind": "text", "text": "The quiet work ended."})
        elif text.startswith("fail the work"):
            publish([{"id": "t-3", "state": "running", "title": "publish the release"}])
            time.sleep(1.2)
            emit({"ok": False, "error": {"code": "work_failed",
                                         "message": "the work cannot be finished"}})
            unmark()
            raise SystemExit(1)
        elif text.startswith("hang on"):
            publish([{"id": "t-4", "state": "running", "title": "wait for the lock"}])
            time.sleep(30.0)
        elif text.startswith("watch the locked task"):
            publish([{"id": "t-6", "state": "running",
                      "title": "use password=hunter2"}])
            time.sleep(1.2)
        unmark()


    if command == "version":
        emit({"ok": True, "kind": "version", "text": "0.4.0", "version": "0.4.0"})
    elif command == "project-for":
        project = os.environ.get("LIVE_STUB_PROJECT") or ""
        emit({"ok": True, "kind": "project_for", "text": "folder",
              "folder": argv[1] if len(argv) > 1 else "",
              "project": {"id": project, "name": project} if project else None})
    elif command == "active":
        emit({"ok": True, "text": "active", "project": None})
    elif command == "projects":
        emit({"ok": True, "kind": "projects", "text": "",
              "projects": [{"id": "acme-1", "name": "acme"}]})
    elif command == "tasks":
        state = read_state()
        emit({"ok": True, "tasks": state.get("tasks")
              or [{"id": "t-9", "state": "ready", "title": "the queued work"}]})
    elif command == "status":
        state = read_state()
        release = {"version": "0.4.0", "state": "open"}
        if state.get("stage"):
            release["stage"] = state["stage"]
        emit({"ok": True, "release": release})
    elif command == "say":
        say(text_option())
        emit({"ok": True})
    else:
        emit({"ok": True})
    """
)


def _write_engine(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "live_stub.py"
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

    def __init__(self, columns: int = 80, lines: int = 24) -> None:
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

    def __init__(self, columns: int = 80, lines: int = 20) -> None:
        super().__init__()
        self.display = Watched(columns, lines)

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.display.write(text)
        return len(text)

    def text(self) -> str:
        return self.display.text()


class SectionShapeTest(unittest.TestCase):
    """The section as it is composed from the work the session holds."""

    def test_the_running_task_is_named_and_the_stage_is_named_beside_it(self) -> None:
        rows = interactive.work_section(
            [
                {"id": "t-1", "state": "running", "title": "open the entry point"},
                {"id": "t-2", "state": "ready", "title": "record the decision"},
            ],
            "en",
            running="t-1 open the entry point",
            stage="audit",
        )
        self.assertLessEqual(len(rows), 2, rows)
        self.assertEqual(
            rows[0], "in progress: t-1 open the entry point · release stage: audit"
        )
        self.assertIn("queued 1, next: t-2 record the decision", rows[1])

    def test_a_release_stage_is_named_even_with_no_task_of_its_own(self) -> None:
        rows = interactive.work_section([], "en", stage="finalize")
        self.assertEqual(rows, ["release stage: finalize"])

    def test_a_failed_work_settles_on_what_it_reached(self) -> None:
        rows = interactive.work_section(
            [],
            "en",
            running="t-3 publish the release",
            outcome=screen.FAILED,
        )
        self.assertEqual(rows[0], "failed: t-3 publish the release")

    def test_an_interrupted_work_settles_on_what_it_reached(self) -> None:
        rows = interactive.work_section(
            [], "en", running="t-4 wait for the lock", outcome=screen.INTERRUPTED
        )
        self.assertEqual(rows[0], "interrupted: t-4 wait for the lock")

    def test_an_outcome_with_no_work_named_is_still_stated(self) -> None:
        failed = interactive.work_section([], "en", outcome=screen.FAILED)
        interrupted = interactive.work_section(
            [], "en", outcome=screen.INTERRUPTED
        )
        self.assertEqual(failed[0], "the work failed")
        self.assertEqual(interrupted[0], "the work was interrupted")

    def test_the_settled_outcome_takes_the_place_of_the_running_work(self) -> None:
        rows = interactive.work_section(
            [{"id": "t-1", "state": "running", "title": "open the entry point"}],
            "en",
            running="t-1 open the entry point",
            outcome=screen.FAILED,
        )
        self.assertNotIn("in progress", "\n".join(rows))
        self.assertEqual(rows[0], "failed: t-1 open the entry point")

    def test_the_section_speaks_the_owners_language(self) -> None:
        for language, wording in (
            ("ru", "не выполнено: t-1"),
            ("fr", "échec : t-1"),
            ("es", "falló: t-1"),
        ):
            with self.subTest(language=language):
                rows = interactive.work_section(
                    [], language, running="t-1", outcome=screen.FAILED
                )
                self.assertIn(wording, rows[0])

    def test_a_long_running_work_is_shortened_to_the_display(self) -> None:
        comp = screen.Composition(
            {"dialog": "dialog", "answer": "answer", "state": "state"}
        )
        comp.set_section(
            interactive.work_section(
                [],
                "en",
                running="t-1 a task name that is far longer than any row can hold",
                stage="a stage name that is long as well",
            )
        )
        drawn = comp.section_lines(30)
        self.assertLessEqual(len(drawn), 2, drawn)
        for row in drawn:
            self.assertLessEqual(screen.cell_width(row), 30, row)
        self.assertIn("t-1", drawn[0])


class LiveCase(unittest.TestCase):
    """A session whose engine moves the work while a request runs."""

    size = (80, 24)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.engine_path = _write_engine(self.home / "bin")
        self.state_file = self.home / "live.json"
        self.open_marker = self.home / "open"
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
                "LIVE_STUB_STATE": str(self.state_file),
                "LIVE_STUB_OPEN": str(self.open_marker),
            }
        )
        self.daemon.env = dict(os.environ)

    def restore(self, saved: dict) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def open(self, project: str = "acme", read: bool = True):
        if project is not None:
            os.environ["LIVE_STUB_PROJECT"] = project
            self.daemon.env["LIVE_STUB_PROJECT"] = project
        else:
            os.environ.pop("LIVE_STUB_PROJECT", None)
            self.daemon.env.pop("LIVE_STUB_PROJECT", None)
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

    # -- driving ---------------------------------------------------------

    def send(self, text: str) -> None:
        """Send one message; its request runs while the test watches."""
        self.session.submit(text)

    def wait_for(self, predicate, description: str, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.02)
        raise AssertionError(
            "%s\nThe section said: %r\nThe screen showed:\n%s"
            % (description, self.session.section, self.screen.text())
        )

    def wait_for_section(self, *fragments: str) -> None:
        self.wait_for(
            lambda: any(
                all(fragment in row for fragment in fragments)
                for row in self.session.section
            ),
            "the section never showed: %s" % ", ".join(fragments),
        )

    def wait_for_painted_section(self, *fragments: str) -> None:
        """Wait until the painted screen itself carries a section row."""
        self.wait_for(
            lambda: any(
                all(fragment in row for fragment in fragments)
                for row in self.layout()[1]
            ),
            "the screen never showed: %s" % ", ".join(fragments),
        )

    def wait_for_idle(self) -> None:
        self.assertTrue(
            self.session.wait_for_idle(30.0),
            "the request never ended:\n%s" % self.screen.text(),
        )

    def section(self):
        return list(self.session.section)

    # -- reading the screen ----------------------------------------------

    def layout(self):
        """The screen as its journal, its section rows and its input row."""
        rows = [row.rstrip() for row in self.screen.text().split("\n")]
        top = len(rows) - 1
        while top >= 0 and not rows[top].startswith(screen.INPUT_TOP_LEFT):
            top -= 1
        input_row = rows[top + 1] if 0 <= top < len(rows) - 1 else ""
        index = top - 1
        section_rows = []
        # The work area keeps its two rows, a part it has nothing to say about
        # leaving its row empty, so a row of it may be blank. The in-flight
        # indicator is a live row as well and belongs to neither the journal
        # nor the section.
        while index >= 0 and (
            rows[index] == ""
            or rows[index].startswith(SECTION_PREFIXES)
            or (
                rows[index].startswith(screen.INDICATOR_MARKER + " ")
                and "current action:" in rows[index]
            )
        ):
            if rows[index].startswith(SECTION_PREFIXES):
                section_rows.insert(0, rows[index])
            index -= 1
        return rows[: index + 1], section_rows, input_row

    def section_start_row(self) -> int:
        """The row of the display the section starts on."""
        rows = ["".join(row).rstrip() for row in self.screen.display.rows]
        for index, row in enumerate(rows):
            if row.startswith(SECTION_PREFIXES):
                return index
        return len(rows)


class RunningWorkTest(LiveCase):
    """The work in progress while its request still runs."""

    def test_the_section_names_the_running_task_before_the_answer_arrives(self) -> None:
        self.open()
        self.send("watch the work")
        self.wait_for_painted_section("in progress: t-1 open the entry point")
        self.assertTrue(
            self.open_marker.exists(),
            "the running work was only shown once the request had ended",
        )
        _journal, rows, _input = self.layout()
        self.assertLessEqual(len(rows), 2, rows)
        self.assertEqual(rows[0], "in progress: t-1 open the entry point")
        self.wait_for_idle()

    def test_the_section_follows_the_work_as_it_moves(self) -> None:
        self.open()
        self.send("watch the work")
        self.wait_for_painted_section("in progress: t-1 open the entry point")
        self.wait_for_painted_section("in progress: t-2 record the decision")
        _journal, rows, _input = self.layout()
        self.assertLessEqual(len(rows), 2, rows)
        self.assertEqual(rows[0], "in progress: t-2 record the decision")
        # The work that moved on is not left behind anywhere on the screen: the
        # section was replaced in place instead of being appended to.
        shown = self.screen.text()
        self.assertNotIn("in progress: t-1", shown)
        self.assertEqual(shown.count("in progress:"), 1, shown)
        self.assertIn("completed 1, last: t-1 open the entry point", rows[1])
        self.wait_for_idle()

    def test_the_section_settles_on_the_work_it_reached(self) -> None:
        self.open()
        self.send("watch the work")
        self.wait_for_idle()
        self.assertIn(
            "completed 2, last: t-2 record the decision", self.section()
        )
        self.assertNotIn("in progress", "\n".join(self.section()))

    def test_the_section_names_the_stage_a_release_reached_and_follows_it(self) -> None:
        self.open()
        self.send("run the release")
        self.wait_for_painted_section("release stage: audit")
        # The release the stage belongs to is stated in its own area; the
        # reported stage is also an activity entry of the session.
        before = self.screen.text()
        # The release is stated once in the state area and once in the block
        # under the input window, and nowhere else.
        self.assertEqual(before.count("release: 0.4.0 open"), 1, before)
        self.assertEqual(before.count("release:"), 2, before)
        self.assertIn("▸ release stage: audit", before)
        self.wait_for_painted_section("release stage: finalize")
        shown = self.screen.text()
        # The section names the current stage only; the stage the release left
        # stays in the scrollback as the activity entry it was reported as.
        self.assertIn("release stage: finalize", self.session.section)
        self.assertNotIn("release stage: audit", self.session.section)
        self.assertIn("▸ release stage: audit", shown)
        self.assertIn("▸ release stage: finalize", shown)
        self.assertEqual(
            shown.count("release: 0.4.0 open"),
            before.count("release: 0.4.0 open"),
            "the progress of the release added a line outside the section",
        )
        self.wait_for_idle()
        self.wait_for(
            lambda: not any("release stage:" in row for row in self.session.section),
            "the section kept naming a stage after the release ended",
        )
        self.assertIn("The release is published.", self.screen.text())
        self.assertIn("▸ release stage: audit", self.screen.text())
        self.assertIn("▸ release stage: finalize", self.screen.text())

    def test_a_quiet_period_keeps_the_running_work_and_writes_nothing(self) -> None:
        self.open()
        self.send("quiet work")
        self.wait_for_painted_section("in progress: t-5 wait for the check")
        before = self.screen.text()
        self.screen.display.erased.clear()
        # Several reads report the same work: it stays named, and the screen is
        # left exactly as it is.
        time.sleep(1.2)
        self.assertIn("in progress: t-5 wait for the check", self.section())
        self.assertEqual(self.screen.text(), before)
        self.assertEqual(self.screen.display.erased, [])
        self.assertTrue(self.open_marker.exists(), "the work had already ended")
        self.wait_for_idle()

    def test_the_section_of_a_session_with_no_project_shows_the_daemons_work(
        self,
    ) -> None:
        self.open(project=None)
        self.send("watch the work")
        self.wait_for(
            lambda: self.open_marker.exists(),
            "the request never started",
        )
        self.wait_for_painted_section("in progress: t-1 open the entry point")
        rows = self.section()
        self.assertLessEqual(len(rows), 2, rows)
        # The work the daemon reports is shown unfiltered and attributed to no
        # project of this session.
        self.assertNotIn("acme", "\n".join(rows))
        self.assertIn("project: none (no project is set)", self.screen.text())
        self.wait_for_idle()
        self.assertIn(
            "completed 2, last: t-2 record the decision", self.section()
        )

    def test_the_running_work_is_masked_before_it_is_shown(self) -> None:
        self.open()
        self.send("watch the locked task")
        self.wait_for_painted_section("in progress: t-6")
        self.assertIn("[redacted]", self.screen.text())
        self.assertNotIn("hunter2", self.screen.text())
        self.assertNotIn("hunter2", "\n".join(self.section()))
        self.wait_for_idle()


class _DeliveredFeed:
    """A feed whose delivered items the test hands over itself.

    Each item carries the work position the session held when the daemon
    delivered it, so a test can deliver a report before or after a settle.
    """

    project = None

    def __init__(self) -> None:
        self.items: list = []

    def deliver(self, kind: str, payload: dict, observed: int) -> None:
        self.items.append((kind, payload, observed))

    def drain(self):
        items, self.items = self.items, []
        return items

    def running(self) -> bool:
        return True

    def stop(self) -> None:
        pass

    def join(self, timeout=None) -> None:
        pass


class SettledOutcomeTest(LiveCase):
    """What the section says once the work has ended."""

    def test_work_that_fails_is_shown_as_failed(self) -> None:
        self.open()
        self.send("fail the work")
        self.wait_for_section("in progress: t-3 publish the release")
        self.wait_for_idle()
        rows = self.section()
        self.assertTrue(rows[0].startswith("failed: t-3 publish the release"), rows)
        self.assertNotIn("in progress", "\n".join(rows))
        # The completed result is shown exactly as it was before the change.
        shown = self.screen.text()
        self.assertIn("failed: the engine did not complete the request.", shown)
        self.assertIn("the engine said:", shown)

    def test_a_report_of_no_work_before_the_failure_keeps_the_failed_task_named(
        self,
    ) -> None:
        self.open()
        self.session.apply_feed_snapshot(
            {
                "project": "acme",
                "tasks": [
                    {"id": "t-3", "state": "running", "title": "publish the release"}
                ],
            }
        )
        self.assertIn("in progress: t-3 publish the release", self.section())
        # The work is reported as no longer in progress before the request
        # settles on its failure.
        self.session.apply_feed_snapshot({"project": "acme", "tasks": []})
        self.assertNotIn("in progress: t-3", "\n".join(self.section()))
        self.session.settle_section(screen.FAILED)
        rows = self.section()
        self.assertTrue(rows[0].startswith("failed: t-3 publish the release"), rows)
        self.assertNotIn("in progress", "\n".join(rows))

    def test_a_report_delivered_before_the_work_settled_keeps_the_outcome(
        self,
    ) -> None:
        self.open()
        feed = _DeliveredFeed()
        self.session.work_feed = feed  # type: ignore[assignment]
        self.session.apply_feed_snapshot(
            {
                "project": "acme",
                "tasks": [
                    {"id": "t-4", "state": "running", "title": "wait for the lock"}
                ],
            }
        )
        self.assertIn("in progress: t-4 wait for the lock", self.section())
        # The daemon delivered the report before the work settled; it reaches
        # the session after the settle and still describes the work as it
        # stood before it ended.
        feed.deliver(
            interactive.SNAPSHOT,
            {
                "project": "acme",
                "tasks": [
                    {"id": "t-4", "state": "running", "title": "wait for the lock"},
                    {"id": "t-5", "state": "queued", "title": "wait for the check"},
                ],
            },
            self.session.work_serial,
        )
        self.session.settle_section(screen.INTERRUPTED)
        self.assertTrue(
            self.section()[0].startswith("interrupted: t-4 wait for the lock"),
            self.section(),
        )
        self.session.drain_work_feed()
        rows = self.section()
        self.assertTrue(
            rows[0].startswith("interrupted: t-4 wait for the lock"), rows
        )
        self.assertNotIn("in progress", "\n".join(rows))

    def test_work_taken_up_again_on_the_ended_task_is_shown_in_progress(
        self,
    ) -> None:
        self.open()
        feed = _DeliveredFeed()
        self.session.work_feed = feed  # type: ignore[assignment]
        self.session.apply_feed_snapshot(
            {
                "project": "acme",
                "tasks": [
                    {"id": "t-3", "state": "running", "title": "publish the release"}
                ],
            }
        )
        self.session.settle_section(screen.FAILED)
        self.assertTrue(
            self.section()[0].startswith("failed: t-3 publish the release"),
            self.section(),
        )
        # The engine takes the very same task up again after the failure; the
        # report was delivered after the settle, so it is the work as it is.
        feed.deliver(
            interactive.SNAPSHOT,
            {
                "project": "acme",
                "tasks": [
                    {"id": "t-3", "state": "running", "title": "publish the release"}
                ],
            },
            self.session.work_serial,
        )
        self.session.drain_work_feed()
        rows = self.section()
        self.assertEqual(rows[0], "in progress: t-3 publish the release")
        self.assertNotIn("failed:", "\n".join(rows))
        # The task ends; the report delivered now ends the work in progress.
        feed.deliver(
            interactive.SNAPSHOT,
            {"project": "acme", "tasks": []},
            self.session.work_serial,
        )
        self.session.drain_work_feed()
        self.assertIn("no task in progress", "\n".join(self.section()))
        self.assertNotIn("in progress: t-3", "\n".join(self.section()))

    def test_a_read_of_the_retaken_task_shows_it_in_progress(self) -> None:
        self.open()
        self.session.apply_feed_snapshot(
            {
                "project": "acme",
                "tasks": [
                    {"id": "t-3", "state": "running", "title": "publish the release"}
                ],
            }
        )
        self.session.settle_section(screen.FAILED)
        self.assertTrue(
            self.section()[0].startswith("failed: t-3 publish the release"),
            self.section(),
        )
        taken = {
            "tasks": [
                {"id": "t-3", "state": "running", "title": "publish the release"}
            ]
        }

        def reader(operation: str, params=None) -> dict:
            if operation == "tasks":
                return {"ok": True, **taken}
            return {"ok": True, "release": {"version": "0.4.0", "state": "open"}}

        self.session.daemon_read = reader  # type: ignore[method-assign]
        self.session.follow_project_work()
        self.assertEqual(
            self.section()[0], "in progress: t-3 publish the release"
        )
        self.assertNotIn("failed:", "\n".join(self.section()))
        # A read of no work keeps the settled outcome standing.
        self.session.settle_section(screen.FAILED)
        empty = {"tasks": []}

        def quiet(operation: str, params=None) -> dict:
            if operation == "tasks":
                return {"ok": True, **empty}
            return {"ok": True, "release": {"version": "0.4.0", "state": "open"}}

        self.session.daemon_read = quiet  # type: ignore[method-assign]
        self.session.follow_project_work()
        rows = self.section()
        self.assertTrue(
            rows[0].startswith("failed: t-3 publish the release"), rows
        )
        self.assertNotIn("in progress", "\n".join(rows))

    def test_new_work_of_another_task_replaces_the_settled_outcome(self) -> None:
        self.open()
        self.session.apply_feed_snapshot(
            {
                "project": "acme",
                "tasks": [
                    {"id": "t-3", "state": "running", "title": "publish the release"}
                ],
            }
        )
        self.session.settle_section(screen.FAILED)
        self.session.apply_feed_snapshot(
            {
                "project": "acme",
                "tasks": [
                    {"id": "t-5", "state": "running", "title": "wait for the check"}
                ],
            }
        )
        rows = self.section()
        self.assertEqual(rows[0], "in progress: t-5 wait for the check")
        self.assertNotIn("failed:", "\n".join(rows))

    def test_work_that_is_interrupted_is_shown_as_interrupted(self) -> None:
        self.open()
        self.send("hang on")
        self.wait_for_section("in progress: t-4 wait for the lock")
        started = time.monotonic()
        self.session.dispatch(Key("interrupt"))
        self.wait_for_idle()
        self.assertLess(
            time.monotonic() - started,
            5.0,
            "the interrupted request only ended once its answer stream ended",
        )
        rows = self.section()
        self.assertTrue(
            rows[0].startswith("interrupted: t-4 wait for the lock"), rows
        )
        self.assertNotIn("in progress", "\n".join(rows))
        # The stop reached the request the daemon was running, not a request
        # the daemon had never heard of.
        said = [
            entry for entry in self.daemon.requests if entry["operation"] == "say"
        ]
        interrupts = [
            entry
            for entry in self.daemon.requests
            if entry["operation"] == "interrupt"
        ]
        self.assertEqual(len(interrupts), 1)
        self.assertEqual(
            interrupts[0]["params"].get("request_id"), said[0]["request_id"]
        )

    def test_the_next_work_replaces_the_settled_outcome(self) -> None:
        self.open()
        self.send("fail the work")
        self.wait_for_idle()
        self.assertTrue(self.section()[0].startswith("failed: "), self.section())
        self.send("quiet work")
        self.wait_for_section("in progress: t-5 wait for the check")
        self.assertNotIn("failed:", "\n".join(self.section()))
        self.wait_for_idle()

    def test_an_interrupt_before_the_request_starts_still_interrupts_it(self) -> None:
        self.open()
        # A state read holds the state while the request is accepted; the
        # owner interrupts before the request's runner has been made.
        self.session.state_lock.acquire()
        try:
            self.send("watch the work")
            self.wait_for(
                lambda: self.session.active
                and self.session.worker_thread is not None
                and self.session.worker_thread.is_alive(),
                "the request never started",
            )
            self.session.dispatch(Key("interrupt"))
        finally:
            self.session.state_lock.release()

        self.wait_for_idle()
        self.assertIn("(interrupted", self.screen.text())
        self.assertIn(
            "the work was interrupted",
            "\n".join(self.section()),
            self.section(),
        )
        # The session stays open and answers the next message.
        self.send("watch the work")
        self.wait_for_idle()
        self.assertIn("The work is done.", self.screen.text())


class TerminalStaysUsableTest(LiveCase):
    """Progress is written to the section and to the input line, and nowhere else."""

    def test_progress_leaves_the_journal_and_the_typed_text_as_they_are(self) -> None:
        self.open()
        self.send("watch the work")
        self.wait_for_painted_section("in progress: t-1 open the entry point")
        for character in "abc":
            self.session.dispatch(Key("char", character))
        journal_before, _section, input_before = self.layout()
        self.assertTrue(input_before.startswith(screen.INPUT_SIDE + " " + PROMPT + "abc"))
        self.screen.display.erased.clear()
        self.screen.display.written.clear()

        self.wait_for_painted_section("in progress: t-2 record the decision")

        journal_after, _section_after, input_after = self.layout()
        self.assertEqual(input_after, input_before)
        self.assertIn(PROMPT + "abc", input_after)
        # The earlier journal stays exactly as it was, and the reported status
        # changes joined it in the order the engine reported them.
        self.assertEqual(journal_after[: len(journal_before)], journal_before)
        added = "\n".join(journal_after[len(journal_before):])
        self.assertIn("▸ task t-1 open the entry point: running → done", added)
        self.assertIn("▸ task t-2 record the decision: ready → running", added)
        self.assertIn("in progress: t-2 record the decision", self.section())
        # The typed text was never sent while the activity arrived.
        self.assertEqual(self.session.composer.text(), "abc")
        self.wait_for_idle()

    def test_scrolling_and_a_window_that_kept_its_size_write_nothing(self) -> None:
        self.open()
        self.send("quiet work")
        self.wait_for_painted_section("in progress: t-5 wait for the check")
        before = self.screen.getvalue()
        for name in ("page-up", "page-down", "dialog-top", "dialog-bottom", "redraw"):
            self.session.dispatch(Key(name))
        self.assertEqual(self.screen.getvalue(), before)
        self.wait_for_idle()


class EndingRequestTest(LiveCase):
    """A request still counts as running while it composes and draws its end."""

    def test_the_last_state_is_composed_while_the_request_still_runs(self) -> None:
        self.open()
        real_sync_work = self.session.sync_work
        drawn_while_idle: list = []

        def checked_sync_work() -> bool:
            thread = threading.current_thread()
            if (
                self.session.worker is None
                and thread is not threading.main_thread()
                and self.session.worker_thread is not thread
            ):
                # The request composed a state of its own after the session had
                # already stopped counting it as the running work.
                drawn_while_idle.append(thread.name)
            return real_sync_work()

        self.session.sync_work = checked_sync_work  # type: ignore[method-assign]
        self.send("watch the work")
        self.assertTrue(self.session.wait_for_idle(30.0), "the request never ended")
        self.assertEqual(
            drawn_while_idle,
            [],
            "a request composed and drew its last state after it stopped counting "
            "as the running work",
        )


class TerminalGivenBackTest(unittest.TestCase):
    """A terminal the session gave back is not drawn on by anything after it."""

    def test_nothing_is_written_after_the_terminal_is_given_back(self) -> None:
        class Recorded(io.StringIO):
            def isatty(self) -> bool:
                return True

        output = Recorded()
        terminal = Terminal(output, output, size=(80, 24))
        terminal.enter()
        terminal.write("a drawn frame")
        terminal.leave()
        terminal.write("a late drawing")
        shown = output.getvalue()
        self.assertTrue(
            shown.endswith(RESET + SHOW_CURSOR + "\r\n"),
            "the terminal was not left on a fresh line with its cursor shown: %r"
            % shown[-120:],
        )
        self.assertNotIn("a late drawing", shown)


class CapturedStreamTest(unittest.TestCase):
    """A run read as text is not given the progress of a drawn screen."""

    def test_the_state_of_a_captured_stream_is_unchanged(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        engine_path = _write_engine(home / "bin")
        saved = dict(os.environ)
        self.addCleanup(self.restore, saved)
        os.environ.clear()
        daemon = start_daemon(self, home / "engine-home")
        os.environ.update(
            {
                "NO_COLOR": "1",
                "FORGEL_HOME": str(daemon.home),
                "FORGEL_CODE_HOME": str(home / "session"),
                "LIVE_STUB_STATE": str(home / "live.json"),
                "LIVE_STUB_OPEN": str(home / "open"),
                "LIVE_STUB_PROJECT": "acme",
            }
        )
        daemon.env = dict(os.environ)
        out = io.StringIO()
        session = interactive.InteractiveSession(
            Engine(str(engine_path)),
            Session(home / "session" / "session.json"),
            out,
            io.StringIO(""),
        )
        session.resolve_active_project()
        session.speak("watch the work")
        shown = out.getvalue()
        self.assertIn("The work is done.", shown)
        self.assertNotIn("in progress:", shown)
        self.assertNotIn("release stage:", shown)

    def restore(self, saved: dict) -> None:
        os.environ.clear()
        os.environ.update(saved)


if __name__ == "__main__":
    unittest.main()
