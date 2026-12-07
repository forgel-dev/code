"""The project a session is on, resolved automatically when it opens.

The client decides the project of a session from what the engine reports, in a
fixed order: the project of the startup folder (the project that owns that
folder or a folder above it), and then the project the engine is currently
working on. A project selected earlier never decides it. These tests run a
stand-in engine as a child process, exactly as the client does, and check both
the resolution itself and what the session shows and asks the engine about.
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

# The stand-in engine speaks the recorded contract: ``project-for <folder>``
# reports the project whose attached repository contains that folder, ``active``
# reports the project holding the engine's current work, and ``use`` selects a
# project in a session. The repositories a project has attached live under
# ``attached``, the project the engine is working on under ``active`` and the
# projects selected in a session under ``sessions``, kept apart so a test can
# show that a selection never decides a folder; all live in ``PLACE_STUB_STATE``
# so they survive the process. Every argv is appended to ``PLACE_STUB_LOG``.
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

    def fail(kind, message):
        sys.stderr.write(message + chr(10))
        sys.stderr.flush()
        emit({"ok": False, "kind": kind, "text": "", "error": message}, 1)

    def ref(key):
        return {"id": key, "name": key} if key else None

    command = argv[0] if argv else ""
    state = load()
    if command == "version":
        emit({"ok": True, "kind": "version", "text": "0.5.0", "version": "0.5.0"})
    down = os.environ.get("PLACE_STUB_FAIL")
    if down and (down == "*" or down == command):
        sys.stderr.write("the engine is down" + chr(10))
        raise SystemExit(3)
    if command == "project-for":
        if os.environ.get("PLACE_STUB_FAIL_PLACE"):
            fail("project_for", "the folder cannot be read")
        folder = [item for item in argv[1:] if not item.startswith("--")][0]
        if not os.path.isdir(folder):
            fail("project_for", "the folder %s does not exist or cannot be read" % folder)
        resolved = os.path.realpath(folder)
        owning = [
            (len(root), key)
            for root, key in state.get("attached", {}).items()
            if resolved == root
            or resolved.startswith(root.rstrip(os.sep) + os.sep)
        ]
        owning.sort(reverse=True)
        selected = owning[0][1] if owning else None
        emit(
            {
                "ok": True,
                "kind": "project_for",
                "text": "folder %s" % folder,
                "error": "",
                "folder": folder,
                "project": ref(selected),
            }
        )
    if command == "active":
        selected = state.get("active")
        emit(
            {
                "ok": True,
                "kind": "active",
                "text": "active",
                "error": "",
                "project": ref(selected),
            }
        )
    if command == "session":
        asked = value("--session") or state.get("default", "local")
        selected = state.get("sessions", {}).get(asked)
        emit(
            {
                "ok": True,
                "kind": "session",
                "text": "session %s" % asked,
                "session": asked,
                "project": ref(selected),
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
        self.set_state({"tasks": TASKS_OF, "status": {"version": "0.5.0"}})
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
        """Record that the engine has attached the repository at ``name``.

        A project owns a working place through the repositories attached to it,
        which the engine knows independently of anything selected in a session.
        """
        state = json.loads(self.state_file.read_text(encoding="utf-8"))
        state.setdefault("attached", {})[os.path.realpath(str(name))] = key
        self.set_state(state)

    def attach_engine(self, key: str) -> None:
        """Record the project the engine is currently working on."""
        state = json.loads(self.state_file.read_text(encoding="utf-8"))
        state["active"] = key
        self.set_state(state)

    def select_earlier(self, name, key: str) -> None:
        """Record a project selected before in the session of ``name``."""
        state = json.loads(self.state_file.read_text(encoding="utf-8"))
        state.setdefault("sessions", {})[os.path.realpath(str(name))] = key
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

    def resolve(self, place=None, fail=None):
        os.environ.update(self.env)
        if fail:
            os.environ["PLACE_STUB_FAIL"] = fail
        return project.resolve(self.engine(), str(place or self.place))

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

    def test_the_answer_names_the_project_as_a_key_or_as_an_object(self) -> None:
        self.assertEqual(project.project_key({"project": "acme"}), "acme")
        self.assertEqual(project.project_key({"project": {"id": "acme"}}), "acme")
        self.assertEqual(project.project_key({"project": {"name": "acme"}}), "acme")
        self.assertIsNone(project.project_key({"project": None}))
        self.assertIsNone(project.project_key({}))
        self.assertIsNone(project.project_key([]))

    def test_a_folder_of_an_attached_repository_names_its_project(self) -> None:
        self.attach(str(self.place), "acme")
        found = self.resolve()
        self.assertEqual(found.project, "acme")
        self.assertEqual(found.origin, project.FOLDER)
        self.assertIsNone(found.folder_failure)
        self.assertIsNone(found.engine_failure)

    def test_an_attached_repository_resolves_although_the_client_never_ran_there(
        self,
    ) -> None:
        # Nothing was ever selected in this place and no session of the client
        # has been held here: the answer comes from the attachment alone.
        self.attach(str(self.place), "acme")
        self.assertFalse(self.store.selected())
        self.assertEqual(self.resolve().origin, project.FOLDER)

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

    def test_a_project_selected_earlier_does_not_decide_the_place(self) -> None:
        self.select_earlier(self.place, "chosen")
        found = self.resolve()
        self.assertIsNone(found.project)
        self.assertEqual(found.origin, project.UNKNOWN)

    def test_a_project_selected_earlier_never_decides_an_attached_folder(self) -> None:
        # The same place was selected before, and the repository there is
        # attached to another project: the attachment decides.
        self.select_earlier(self.place, "chosen")
        self.attach(str(self.place), "acme")
        found = self.resolve()
        self.assertEqual(found.project, "acme")
        self.assertEqual(found.origin, project.FOLDER)

    def test_the_resolution_asks_the_folder_and_the_engine_project(self) -> None:
        self.attach_engine("other")
        self.clear_calls()
        self.resolve()
        self.assertEqual(
            [call[0] for call in self.calls()],
            ["project-for", "active"],
        )

    def test_a_project_selected_earlier_does_not_hide_the_engine_project(self) -> None:
        self.select_earlier(self.place, "chosen")
        self.attach_engine("other")
        found = self.resolve()
        self.assertEqual(found.project, "other")
        self.assertEqual(found.origin, project.ENGINE)

    def test_the_engine_project_is_used_when_no_folder_names_one(self) -> None:
        self.attach_engine("other")
        found = self.resolve()
        self.assertEqual(found.project, "other")
        self.assertEqual(found.origin, project.ENGINE)

    def test_no_project_is_named_when_neither_source_has_one(self) -> None:
        found = self.resolve()
        self.assertIsNone(found.project)
        self.assertEqual(found.origin, project.UNKNOWN)
        self.assertIsNone(found.folder_failure)
        self.assertIsNone(found.engine_failure)

    def test_a_source_that_cannot_be_asked_is_reported(self) -> None:
        found = self.resolve(fail="*")
        self.assertIsNone(found.project)
        self.assertEqual(found.origin, project.UNKNOWN)
        # An engine that cannot be asked at all leaves neither source readable.
        self.assertIsNotNone(found.folder_failure)
        self.assertIsNotNone(found.engine_failure)
        self.assertIn("engine is down", found.engine_failure)

    def test_a_folder_that_cannot_be_consulted_is_reported(self) -> None:
        self.attach_engine("other")
        os.environ.update(self.env)
        os.environ["PLACE_STUB_FAIL_PLACE"] = "1"
        try:
            found = project.resolve(self.engine(), str(self.place))
        finally:
            os.environ.pop("PLACE_STUB_FAIL_PLACE", None)
        self.assertEqual(found.project, "other")
        self.assertEqual(found.origin, project.ENGINE)
        self.assertIn("folder cannot be read", found.folder_failure)
        self.assertIsNone(found.engine_failure)

    def test_a_folder_that_cannot_be_read_is_reported(self) -> None:
        self.attach_engine("other")
        missing = self.home / "no-such-folder"
        self.clear_calls()
        os.environ.update(self.env)
        found = project.resolve(self.engine(), str(missing))
        self.assertEqual(found.project, "other")
        self.assertEqual(found.origin, project.ENGINE)
        self.assertIn("cannot be read", found.folder_failure)
        self.assertIsNone(found.engine_failure)
        # The unreadable folder is never presented as folder-derived: the engine
        # reports that the folder cannot be read, and the answer used is the
        # engine's own project.
        self.assertNotEqual(found.origin, project.FOLDER)

    def test_the_folder_is_asked_about_before_the_engine(self) -> None:
        self.attach(str(self.place), "acme")
        self.clear_calls()
        self.resolve()
        calls = self.calls()
        self.assertEqual(calls[0][:2], ["project-for", os.path.abspath(str(self.place))])
        self.assertNotIn(["active", "--json"], calls)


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

    def test_every_project_request_of_the_session_names_the_active_project(self) -> None:
        self.attach(str(self.place), "acme")
        self.attach_engine("other")
        self.clear_calls()
        self.run_session(
            [
                "please look at the work",
                "plan ship v1",
                "accept t-1",
                "rework t-2 the button is dead",
            ]
        )
        scoped = [
            call
            for call in self.calls()
            if call and call[0] in ("say", "plan", "task")
        ]
        self.assertTrue(scoped, self.calls())
        for call in scoped:
            self.assertIn("--project", call)
            self.assertEqual(call[call.index("--project") + 1], "acme", call)

    def test_an_installation_request_names_no_project(self) -> None:
        self.attach(str(self.place), "acme")
        self.clear_calls()
        self.run_session(["pause", "resume"])
        installation = [
            call for call in self.calls() if call and call[0] in ("pause", "resume")
        ]
        self.assertTrue(installation, self.calls())
        for call in installation:
            self.assertNotIn("--project", call)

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

    def test_a_project_selected_by_an_earlier_session_is_not_shown(self) -> None:
        self.store.save_project("chosen")
        self.attach(str(self.place), "acme")
        _, text = self.run_session()
        self.assertIn("project: acme (from the startup folder)", text)
        self.assertNotIn("project: chosen", text)

    def test_a_selection_for_the_place_does_not_decide_the_screen(self) -> None:
        self.select_earlier(self.place, "chosen")
        self.attach(str(self.place), "acme")
        _, text = self.run_session()
        self.assertIn("project: acme (from the startup folder)", text)
        self.assertNotIn("project: chosen", text)

    def test_a_project_selected_by_an_earlier_session_does_not_fill_an_empty_start(
        self,
    ) -> None:
        self.store.save_project("chosen")
        _, text = self.run_session()
        self.assertIn("project: none", text)
        self.assertNotIn("project: chosen", text)

    def test_a_source_that_cannot_be_asked_is_stated_on_the_screen(self) -> None:
        os.environ["PLACE_STUB_FAIL"] = "*"
        try:
            _, text = self.run_session()
        finally:
            os.environ.pop("PLACE_STUB_FAIL", None)
        self.assertIn("the active project could not be determined", text)
        self.assertIn("the engine is down", text)
        self.assertIn("project: none", text)

    def test_a_folder_that_cannot_be_consulted_leaves_the_engine_project(self) -> None:
        self.attach_engine("other")
        os.environ["PLACE_STUB_FAIL_PLACE"] = "1"
        try:
            _, text = self.run_session()
        finally:
            os.environ.pop("PLACE_STUB_FAIL_PLACE", None)
        self.assertIn("project: other (inherited from the engine)", text)
        self.assertIn("the startup folder could not be consulted", text)
        self.assertIn("the folder cannot be read", text)
        self.assertNotIn("(from the startup folder)", text)

    def test_a_folder_that_cannot_be_read_leaves_the_engine_project(self) -> None:
        self.attach_engine("other")
        _, text = self.run_session(place=self.home / "no-such-folder")
        self.assertIn("project: other (inherited from the engine)", text)
        self.assertIn("the startup folder could not be consulted", text)
        self.assertNotIn("(from the startup folder)", text)

    def test_a_switch_during_the_session_replaces_the_resolved_project(self) -> None:
        self.attach(str(self.place), "acme")
        self.clear_calls()
        _, text = self.run_session(["switch to other", "status"])
        self.assertIn("project: acme (from the startup folder)", text)
        self.assertIn("project: other (your own selection)", text)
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
        asked = [call for call in after if call[:1] == ["session"]]
        self.assertEqual(
            asked,
            [],
            "the project was resolved again after the owner switched it",
        )

    def test_a_switch_records_no_working_place(self) -> None:
        self.clear_calls()
        self.run_session(["switch to other"])
        recorded = [
            call
            for call in self.calls()
            if call[:2] == ["use", "other"] and "--session" in call
        ]
        self.assertEqual(
            recorded,
            [],
            "the switch was recorded as the project of the working place",
        )

    def test_a_switch_does_not_decide_a_later_session_in_the_same_place(self) -> None:
        self.attach(str(self.place), "acme")
        self.run_session(["switch to other"])
        self.clear_calls()
        _, text = self.run_session()
        # The restored dialog still shows the switch that was made, but the
        # session that opens now is on the project of its folder.
        self.assertIn("project: acme (from the startup folder)", text)
        self.assertNotIn("project: other (inherited from the engine)", text)
        self.assertNotIn("project: other (from the startup folder)", text)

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
        os.environ["PLACE_STUB_FAIL"] = "active"
        try:
            resolution = project.resolve(self.engine(), str(self.place))
        finally:
            os.environ.pop("PLACE_STUB_FAIL", None)
        self.assertIsNone(resolution.project)
        self.assertIsNotNone(resolution.engine_failure)

    def test_the_resolution_reports_the_engine_error(self) -> None:
        os.environ["PLACE_STUB_FAIL"] = "active"
        try:
            with self.assertRaises(EngineError):
                self.engine().run(["active"])
        finally:
            os.environ.pop("PLACE_STUB_FAIL", None)


if __name__ == "__main__":
    unittest.main()
