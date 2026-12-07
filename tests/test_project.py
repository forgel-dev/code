"""The project a session is on, resolved automatically when it opens.

The client decides the project of a session from the sources the engine keeps,
in a fixed order: a project the owner selected explicitly, the project of the
startup folder (that folder or any folder above it), and then the project the
engine is currently working on. These tests run a stand-in engine as a child
process, exactly as the client does, and check both the resolution itself and
what the session shows and asks the engine about.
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

from forgel_code import interactive, project  # noqa: E402
from forgel_code.engine import Engine, EngineError  # noqa: E402
from forgel_code.session import Session  # noqa: E402

# The stand-in engine speaks the recorded contract: ``session`` reports the
# session it answered for and the project selected in it, ``use`` selects a
# project in a session, and a project-scoped read answers the state of the
# project it was asked about. The selections live in ``PLACE_STUB_STATE`` so
# they survive the process, exactly as the engine's own do; every argv is
# appended to ``PLACE_STUB_LOG``.
STUB_ENGINE = textwrap.dedent(
    """\
    import json
    import os
    import sys

    argv = sys.argv[1:]
    log = os.environ.get("PLACE_STUB_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv, ensure_ascii=False) + chr(10))

    def value(name):
        for index, argument in enumerate(argv):
            if argument == name and index + 1 < len(argv):
                return argv[index + 1]
            if argument.startswith(name + "="):
                return argument.split("=", 1)[1]
        return None

    def load():
        try:
            with open(os.environ["PLACE_STUB_STATE"], encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return {}

    def emit(payload, code=0):
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + chr(10))
        sys.stdout.flush()
        raise SystemExit(code)

    command = argv[0] if argv else ""
    state = load()
    if command == "version":
        emit({"ok": True, "kind": "version", "text": "0.4.0", "version": "0.4.0"})
    if os.environ.get("PLACE_STUB_FAIL") == command:
        sys.stderr.write("the engine is down" + chr(10))
        raise SystemExit(3)
    if command == "session":
        name = value("--session") or state.get("default", "local")
        selected = state.get("sessions", {}).get(name)
        emit(
            {
                "ok": True,
                "kind": "session",
                "text": "session %s" % name,
                "session": name,
                "project": {"id": selected, "name": selected} if selected else None,
            }
        )
    if command == "use":
        name = value("--session") or state.get("default", "local")
        key = value("--project") or (argv[1] if len(argv) > 1 else "")
        sessions = state.setdefault("sessions", {})
        sessions[name] = key
        with open(os.environ["PLACE_STUB_STATE"], "w", encoding="utf-8") as handle:
            json.dump(state, handle)
        emit(
            {
                "ok": True,
                "kind": "use",
                "text": "selected %s" % key,
                "session": name,
                "project": {"id": key, "name": key},
            }
        )
    asked = value("--project")
    if command == "tasks":
        emit({"ok": True, "tasks": state.get("tasks", {}).get(asked, [])})
    if command == "status":
        emit({"ok": True, "release": state.get("status", {})})
    if command == "say":
        emit({"ok": True, "reply": "the agent answered"})
    emit({"ok": True, "command": command})
    """
)


def _write_engine(directory: Path) -> Path:
    script = directory / "place_stub.py"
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


TASKS_OF = {
    "acme": [
        {"id": "a-1", "state": "running", "title": "acme entry point"},
        {"id": "a-2", "state": "done", "title": "acme settings"},
    ],
    "other": [
        {"id": "o-1", "state": "running", "title": "open the entry point"},
    ],
}


class PlaceCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin_dir = self.home / "bin"
        self.bin_dir.mkdir()
        self.engine_path = _write_engine(self.bin_dir)
        self.state_file = self.home / "engine.json"
        self.log = self.home / "argv.log"
        self.store = Session(self.home / "session" / "session.json")
        self.place = self.home / "work" / "repo"
        self.place.mkdir(parents=True)
        self.set_state({"tasks": TASKS_OF, "status": {"version": "0.4.0"}})
        self.env = {
            "PATH": os.environ.get("PATH", ""),
            "PLACE_STUB_STATE": str(self.state_file),
            "PLACE_STUB_LOG": str(self.log),
            "FORGEL_CODE_HOME": str(self.home / "session"),
            "FORGEL_CODE_NO_DAEMON": "1",
        }
        self.addCleanup(self.restore_environment)
        self.previous = dict(os.environ)

    def restore_environment(self) -> None:
        os.environ.clear()
        os.environ.update(self.previous)

    def set_state(self, state) -> None:
        temporary = self.state_file.with_name("engine.json.tmp")
        temporary.write_text(json.dumps(state), encoding="utf-8")
        os.replace(temporary, self.state_file)

    def attach(self, name, key: str) -> None:
        """Record that the working place ``name`` is attached to ``key``.

        The place is recorded by the name the client asks about, which is
        the canonical one.
        """
        state = json.loads(self.state_file.read_text(encoding="utf-8"))
        state.setdefault("sessions", {})[os.path.realpath(str(name))] = key
        self.set_state(state)

    def attach_engine(self, key: str) -> None:
        """Record the project the engine is currently working on."""
        state = json.loads(self.state_file.read_text(encoding="utf-8"))
        state.setdefault("sessions", {})["local"] = key
        self.set_state(state)

    def engine(self) -> Engine:
        return Engine(str(self.engine_path))

    def calls(self):
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def clear_calls(self) -> None:
        self.log.unlink(missing_ok=True)

    def resolve(self, place=None, selected=None, fail=None):
        os.environ.update(self.env)
        if fail:
            os.environ["PLACE_STUB_FAIL"] = fail
        return project.resolve(self.engine(), str(place or self.place), selected)

    def run_session(self, lines=(), place=None):
        os.environ.update(self.env)
        out = io.StringIO()
        session = interactive.InteractiveSession(
            self.engine(),
            self.store,
            out,
            io.StringIO("".join(line + "\n" for line in lines)),
            place=str(place or self.place),
        )
        code = session.run()
        return code, out.getvalue()


class ResolutionTest(PlaceCase):
    """The resolution itself, before anything is shown."""

    def test_the_startup_place_and_every_folder_above_it_are_asked_about(self) -> None:
        names = project.places(str(self.place))
        self.assertEqual(names[0], os.path.realpath(str(self.place)))
        self.assertIn(os.path.realpath(str(self.home)), names)
        self.assertIn(os.path.realpath(os.sep), names)

    def test_the_answer_names_the_project_as_a_key_or_as_an_object(self) -> None:
        self.assertEqual(project.project_key({"project": "acme"}), "acme")
        self.assertEqual(project.project_key({"project": {"id": "acme"}}), "acme")
        self.assertEqual(project.project_key({"project": {"name": "acme"}}), "acme")
        self.assertIsNone(project.project_key({"project": None}))
        self.assertIsNone(project.project_key({}))
        self.assertIsNone(project.project_key([]))

    def test_a_folder_of_an_attached_place_names_its_project(self) -> None:
        self.attach(str(self.place), "acme")
        found = self.resolve()
        self.assertEqual(found.project, "acme")
        self.assertEqual(found.origin, project.FOLDER)
        self.assertIsNone(found.failure)

    def test_an_enclosing_folder_attaches_the_project_it_carries(self) -> None:
        self.attach(str(self.home / "work"), "acme")
        found = self.resolve()
        self.assertEqual(found.project, "acme")
        self.assertEqual(found.origin, project.FOLDER)

    def test_the_closest_attached_folder_decides(self) -> None:
        self.attach(str(self.home / "work"), "other")
        self.attach(str(self.place), "acme")
        found = self.resolve()
        self.assertEqual(found.project, "acme")
        self.assertEqual(found.origin, project.FOLDER)

    def test_the_folder_wins_over_the_engine(self) -> None:
        self.attach(str(self.place), "acme")
        self.attach_engine("other")
        found = self.resolve()
        self.assertEqual(found.project, "acme")
        self.assertEqual(found.origin, project.FOLDER)

    def test_the_engine_project_is_used_when_no_folder_names_one(self) -> None:
        self.attach_engine("other")
        found = self.resolve()
        self.assertEqual(found.project, "other")
        self.assertEqual(found.origin, project.ENGINE)

    def test_no_project_is_named_when_neither_source_has_one(self) -> None:
        found = self.resolve()
        self.assertIsNone(found.project)
        self.assertEqual(found.origin, project.UNKNOWN)
        self.assertIsNone(found.failure)

    def test_an_explicit_selection_wins_over_both_sources(self) -> None:
        self.attach(str(self.place), "acme")
        self.attach_engine("other")
        self.clear_calls()
        found = self.resolve(selected="chosen")
        self.assertEqual(found.project, "chosen")
        self.assertEqual(found.origin, project.SELECTION)
        self.assertEqual(self.calls(), [], "an explicit choice asked the engine")

    def test_a_source_that_cannot_be_asked_is_reported(self) -> None:
        found = self.resolve(fail="session")
        self.assertIsNone(found.project)
        self.assertIsNotNone(found.failure)
        self.assertIn("engine is down", found.failure)

    def test_the_folder_is_asked_about_before_the_engine(self) -> None:
        self.attach(str(self.place), "acme")
        self.clear_calls()
        self.resolve()
        calls = self.calls()
        self.assertEqual(calls[0][:2], ["session", "--session"])
        self.assertNotIn(["session", "--json"], calls)


class ScreenTest(PlaceCase):
    """What the session shows and asks the engine about once it is resolved."""

    def test_a_folder_project_is_active_on_the_first_screen(self) -> None:
        self.attach(str(self.place), "acme")
        self.attach_engine("other")
        code, text = self.run_session()
        self.assertEqual(code, 0)
        self.assertIn("project: acme (from the startup folder)", text)
        self.assertNotIn("project: other", text)

    def test_a_folder_project_scopes_every_read_of_the_session(self) -> None:
        self.attach(str(self.place), "acme")
        self.attach_engine("other")
        self.clear_calls()
        _, text = self.run_session(["status"])
        reads = [call for call in self.calls() if call and call[0] in ("tasks", "status")]
        self.assertTrue(reads)
        for call in reads:
            self.assertIn("--project", call)
            self.assertEqual(call[call.index("--project") + 1], "acme", call)
        # The work the screen speaks about is the work of that one project.
        self.assertIn("acme entry point", text)
        self.assertNotIn("open the entry point", text)

    def test_an_engine_project_reads_as_inherited(self) -> None:
        self.attach_engine("other")
        _, text = self.run_session()
        self.assertIn("project: other (inherited from the engine)", text)

    def test_no_project_is_stated_plainly_with_no_task_of_any_project(self) -> None:
        _, text = self.run_session()
        self.assertIn("project: none", text)
        self.assertNotIn("project: acme", text)
        self.assertNotIn("acme entry point", text)
        self.assertNotIn("open the entry point", text)

    def test_a_source_that_cannot_be_asked_is_stated_on_the_screen(self) -> None:
        os.environ["PLACE_STUB_FAIL"] = "session"
        try:
            _, text = self.run_session()
        finally:
            os.environ.pop("PLACE_STUB_FAIL", None)
        self.assertIn("the active project could not be determined", text)
        self.assertIn("the engine is down", text)
        self.assertIn("project: none", text)

    def test_a_switch_during_the_session_replaces_the_resolved_project(self) -> None:
        self.attach(str(self.place), "acme")
        self.clear_calls()
        _, text = self.run_session(["switch to other", "status"])
        self.assertIn("project: acme (from the startup folder)", text)
        self.assertIn("project: other", text)
        selected = [call for call in self.calls() if call[:2] == ["use", "other"]]
        self.assertTrue(selected, self.calls())
        later = self.calls()[self.calls().index(selected[0]) + 1:]
        reads = [call for call in later if call and call[0] in ("tasks", "status")]
        self.assertTrue(reads, "the state was not read after the switch")
        for call in reads:
            self.assertEqual(call[call.index("--project") + 1], "other", call)

    def test_a_switch_is_not_overwritten_by_a_later_source(self) -> None:
        self.attach(str(self.place), "acme")
        self.clear_calls()
        self.run_session(["switch to other", "status"])
        calls = self.calls()
        switched = [call for call in calls if call[:2] == ["use", "other"]]
        self.assertTrue(switched, calls)
        after = calls[calls.index(switched[0]) + 1:]
        asked = [
            call for call in after if call[:1] == ["session"]
        ]
        self.assertEqual(
            asked,
            [],
            "the project was resolved again after the owner switched it",
        )

    def test_a_switch_is_remembered_for_the_working_place(self) -> None:
        self.clear_calls()
        self.run_session(["switch to other"])
        calls = self.calls()
        recorded = [
            call
            for call in calls
            if call[:2] == ["use", "other"] and "--session" in call
        ]
        self.assertTrue(recorded, calls)
        self.assertEqual(
            recorded[0][recorded[0].index("--session") + 1],
            os.path.realpath(str(self.place)),
        )

    def test_the_working_place_of_a_previous_switch_is_found_again(self) -> None:
        self.run_session(["switch to acme"])
        # A session that carries no selection of its own still finds the
        # project the place was put in.
        self.store.path.unlink()
        self.clear_calls()
        _, text = self.run_session()
        self.assertIn("project: acme (from the startup folder)", text)

    def test_a_folder_below_an_attached_place_inherits_that_place(self) -> None:
        self.attach(str(self.place), "acme")
        below = self.place / "src"
        below.mkdir()
        _, text = self.run_session(place=below)
        self.assertIn("project: acme (from the startup folder)", text)


class EngineFailureTest(PlaceCase):
    """A source that fails is stated, never filled in with a guessed project."""

    def test_an_engine_that_cannot_be_asked_leaves_no_project_active(self) -> None:
        self.attach_engine("other")
        os.environ["PLACE_STUB_FAIL"] = "session"
        try:
            resolution = project.resolve(self.engine(), str(self.place))
        finally:
            os.environ.pop("PLACE_STUB_FAIL", None)
        self.assertIsNone(resolution.project)
        self.assertIsNotNone(resolution.failure)

    def test_the_resolution_reports_the_engine_error(self) -> None:
        os.environ["PLACE_STUB_FAIL"] = "session"
        try:
            with self.assertRaises(EngineError):
                self.engine().run(["session"])
        finally:
            os.environ.pop("PLACE_STUB_FAIL", None)


if __name__ == "__main__":
    unittest.main()
