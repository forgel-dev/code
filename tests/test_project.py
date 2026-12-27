"""The two project modes of a session: an explicit project or no project.

The client decides the project of a session from the startup folder alone: the
project whose attached repository contains that folder. When no attached
repository contains it, the session has no project at all and shows every
daemon message unfiltered; a folder that cannot be consulted leaves the project
undetermined and states that plainly. The project the engine is working on never
becomes the client's project, and a project selected earlier never decides it.
These tests run a stand-in engine as a child process, exactly as the client
does, and check the resolution itself, what the session shows and asks the
engine about, and which daemon messages appear.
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

from forgel_code import interactive, project, screen  # noqa: E402
from tests.display import Display  # noqa: E402
from forgel_code.daemon import Daemon  # noqa: E402
from forgel_code.engine import Engine, EngineError  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from tests.fake_daemon import close_session, start_daemon  # noqa: E402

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
        messages = state.get("messages")
        if messages is None:
            emit({"ok": True, "reply": "the agent answered"})
        for message in messages:
            payload = {"kind": "text", "text": message.get("text", "")}
            if message.get("project"):
                payload["project"] = message["project"]
            sys.stdout.write(json.dumps(payload, ensure_ascii=False) + chr(10))
            sys.stdout.flush()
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
        self.daemon = start_daemon(self, self.home / "engine-home")
        self.env = {
            "PATH": os.environ.get("PATH", ""),
            "PLACE_STUB_STATE": str(self.state_file),
            "PLACE_STUB_LOG": str(self.log),
            "FORGEL_CODE_HOME": str(self.home / "session"),
            "FORGEL_HOME": str(self.daemon.home),
            "FORGEL_CODE_NO_DAEMON": "1",
        }
        self.addCleanup(self.restore_environment)
        self.daemon.env = self.env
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

    def channel(self) -> Daemon:
        return Daemon(self.engine())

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
            self.daemon.env["PLACE_STUB_FAIL"] = fail
        return project.resolve(self.channel(), str(place or self.place))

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

    def direct_session(self, place=None):
        """A session whose project is resolved and which the test drives directly."""
        os.environ.update(self.env)
        out = io.StringIO()
        session = interactive.InteractiveSession(
            self.engine(),
            self.store,
            out,
            io.StringIO(""),
            place=str(place or self.place),
        )
        self.addCleanup(close_session, session)
        session.resolve_active_project()
        return session, out


class ResolutionTest(PlaceCase):
    """The resolution itself, before anything is shown."""

    def test_the_answer_names_the_project_as_a_key_or_as_an_object(self) -> None:
        self.assertEqual(project.project_key({"project": "acme"}), "acme")
        self.assertEqual(project.project_key({"project": {"id": "acme"}}), "acme")
        self.assertEqual(project.project_key({"project": {"name": "acme"}}), "acme")
        self.assertIsNone(project.project_key({"project": None}))
        self.assertIsNone(project.project_key({}))
        self.assertIsNone(project.project_key([]))

    def test_a_project_object_keeps_every_name_it_gives(self) -> None:
        self.assertEqual(
            project.project_names({"project": {"id": "acme-1", "name": "acme"}}),
            ("acme-1", "acme"),
        )
        self.assertEqual(project.project_names({"project": "acme"}), ("acme",))
        self.assertEqual(project.project_names({"project": None}), ())

    def test_a_folder_of_an_attached_repository_names_its_project(self) -> None:
        self.attach(str(self.place), "acme")
        found = self.resolve()
        self.assertEqual(found.project, "acme")
        self.assertEqual(found.origin, project.FOLDER)
        self.assertIsNone(found.folder_failure)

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

    def test_the_folder_decides_although_the_engine_works_on_another_project(
        self,
    ) -> None:
        self.attach(str(self.place), "acme")
        self.attach_engine("other")
        found = self.resolve()
        self.assertEqual(found.project, "acme")
        self.assertEqual(found.origin, project.FOLDER)

    def test_a_project_selected_earlier_does_not_decide_the_place(self) -> None:
        self.select_earlier(self.place, "chosen")
        found = self.resolve()
        self.assertIsNone(found.project)
        self.assertEqual(found.origin, project.NONE)

    def test_a_project_selected_earlier_never_decides_an_attached_folder(self) -> None:
        # The same place was selected before, and the repository there is
        # attached to another project: the attachment decides.
        self.select_earlier(self.place, "chosen")
        self.attach(str(self.place), "acme")
        found = self.resolve()
        self.assertEqual(found.project, "acme")
        self.assertEqual(found.origin, project.FOLDER)

    def test_the_engine_project_is_never_asked_about(self) -> None:
        self.clear_calls()
        self.resolve()
        self.assertEqual([call[0] for call in self.calls()], ["project-for"])

    def test_a_project_selected_earlier_does_not_fill_an_empty_folder(self) -> None:
        self.select_earlier(self.place, "chosen")
        self.attach_engine("other")
        found = self.resolve()
        self.assertIsNone(found.project)
        self.assertEqual(found.origin, project.NONE)

    def test_the_engine_project_never_becomes_the_sessions_project(self) -> None:
        # The engine is working on a project, but no attached repository
        # contains the startup folder: the session has no project of its own.
        self.attach_engine("other")
        found = self.resolve()
        self.assertIsNone(found.project)
        self.assertEqual(found.origin, project.NONE)

    def test_no_project_is_the_outcome_when_no_attached_repository_contains_it(
        self,
    ) -> None:
        found = self.resolve()
        self.assertIsNone(found.project)
        self.assertEqual(found.origin, project.NONE)
        self.assertIsNone(found.folder_failure)

    def test_a_folder_that_cannot_be_consulted_leaves_the_project_undetermined(
        self,
    ) -> None:
        os.environ.update(self.env)
        os.environ["PLACE_STUB_FAIL_PLACE"] = "1"
        self.daemon.env["PLACE_STUB_FAIL_PLACE"] = "1"
        try:
            found = project.resolve(self.channel(), str(self.place))
        finally:
            os.environ.pop("PLACE_STUB_FAIL_PLACE", None)
            self.daemon.env.pop("PLACE_STUB_FAIL_PLACE", None)
        self.assertIsNone(found.project)
        self.assertEqual(found.origin, project.UNKNOWN)
        self.assertIn("folder cannot be read", found.folder_failure)

    def test_a_source_that_cannot_be_asked_is_reported_as_undetermined(self) -> None:
        found = self.resolve(fail="*")
        self.assertIsNone(found.project)
        # An engine that cannot be asked at all cannot relate the folder to any
        # project, and that is reported instead of being presented as none.
        self.assertEqual(found.origin, project.UNKNOWN)
        self.assertIsNotNone(found.folder_failure)
        self.assertIn("engine is down", found.folder_failure)

    def test_a_folder_that_cannot_be_read_is_reported(self) -> None:
        missing = self.home / "no-such-folder"
        self.clear_calls()
        os.environ.update(self.env)
        found = project.resolve(self.channel(), str(missing))
        self.assertIsNone(found.project)
        self.assertEqual(found.origin, project.UNKNOWN)
        self.assertIn("cannot be read", found.folder_failure)
        # The unreadable folder is never presented as folder-derived and is
        # never filled in with the project the engine is working on.
        self.assertNotEqual(found.origin, project.FOLDER)

    def test_only_the_folder_is_asked_about(self) -> None:
        self.attach(str(self.place), "acme")
        self.clear_calls()
        self.resolve()
        calls = self.calls()
        self.assertEqual(calls[0][:2], ["project-for", os.path.abspath(str(self.place))])
        self.assertEqual([call[0] for call in calls], ["project-for"])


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

    def test_an_installation_operation_names_no_project(self) -> None:
        self.attach(str(self.place), "acme")
        self.clear_calls()
        self.run_session(["/pause", "/resume"])
        installation = [
            call for call in self.calls() if call and call[0] in ("pause", "resume")
        ]
        self.assertTrue(installation, self.calls())
        for call in installation:
            self.assertNotIn("--project", call)

    def test_an_engine_project_is_never_shown_as_active(self) -> None:
        self.attach_engine("other")
        _, text = self.run_session()
        self.assertIn("project: none (no project is set)", text)
        self.assertNotIn("project: other", text)

    def test_no_project_is_stated_plainly_with_no_task_of_any_project(self) -> None:
        _, text = self.run_session()
        self.assertIn("project: none (no project is set)", text)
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

    def test_a_selection_of_another_place_does_not_decide_this_folder(self) -> None:
        # An earlier session selected a project in another place, whose
        # repository is attached to that project; the folder started in belongs
        # to a different attached repository, and that one decides.
        other = self.home / "elsewhere"
        other.mkdir()
        self.select_earlier(other, "chosen")
        self.attach(str(other), "chosen")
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
        self.daemon.env["PLACE_STUB_FAIL"] = "*"
        try:
            _, text = self.run_session()
        finally:
            os.environ.pop("PLACE_STUB_FAIL", None)
            self.daemon.env.pop("PLACE_STUB_FAIL", None)
        self.assertIn("the active project could not be determined", text)
        self.assertIn("the engine is down", text)
        # The undetermined project is never presented as no project being set.
        self.assertNotIn("project: none", text)

    def test_a_folder_that_cannot_be_consulted_is_undetermined(self) -> None:
        self.attach_engine("other")
        os.environ["PLACE_STUB_FAIL_PLACE"] = "1"
        self.daemon.env["PLACE_STUB_FAIL_PLACE"] = "1"
        try:
            _, text = self.run_session()
        finally:
            os.environ.pop("PLACE_STUB_FAIL_PLACE", None)
            self.daemon.env.pop("PLACE_STUB_FAIL_PLACE", None)
        self.assertIn("the active project could not be determined", text)
        self.assertIn("the startup folder could not be consulted", text)
        self.assertIn("the folder cannot be read", text)
        self.assertNotIn("project: none", text)
        self.assertNotIn("project: other", text)
        self.assertNotIn("(from the startup folder)", text)

    def test_a_folder_that_cannot_be_read_is_undetermined(self) -> None:
        self.attach_engine("other")
        _, text = self.run_session(place=self.home / "no-such-folder")
        self.assertIn("the active project could not be determined", text)
        self.assertIn("the startup folder could not be consulted", text)
        self.assertNotIn("project: none", text)
        self.assertNotIn("project: other", text)
        self.assertNotIn("(from the startup folder)", text)

    def test_a_switch_during_the_session_replaces_the_resolved_project(self) -> None:
        self.attach(str(self.place), "acme")
        self.clear_calls()
        session, out = self.direct_session()
        session.paint()
        session.switch_project("other")
        session.refresh()
        text = out.getvalue()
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
        session, _out = self.direct_session()
        self.clear_calls()
        session.switch_project("other")
        session.refresh()
        calls = self.calls()
        switched = [call for call in calls if call[:2] == ["use", "other"]]
        self.assertTrue(switched, calls)
        after = calls[calls.index(switched[0]) + 1:]
        asked = [call for call in after if call[:1] in (["project-for"], ["active"])]
        self.assertEqual(
            asked,
            [],
            "the project was resolved again after the owner switched it",
        )

    def test_a_switch_records_no_working_place(self) -> None:
        self.clear_calls()
        session, _out = self.direct_session()
        session.switch_project("other")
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
        session, _out = self.direct_session()
        session.switch_project("other")
        self.clear_calls()
        _, text = self.run_session()
        # The restored dialog still shows the switch that was made, but the
        # session that opens now is on the project of its folder.
        self.assertIn("project: acme (from the startup folder)", text)
        self.assertNotIn("project: other (from the startup folder)", text)

    def test_a_folder_below_an_attached_place_belongs_to_that_place(self) -> None:
        self.attach(str(self.place), "acme")
        below = self.place / "src"
        below.mkdir()
        _, text = self.run_session(place=below)
        self.assertIn("project: acme (from the startup folder)", text)

    def test_a_later_engine_project_never_becomes_the_sessions_project(self) -> None:
        # The engine worked on another project during this session, and the
        # project the folder gave is the only one the session is ever on.
        self.attach(str(self.place), "acme")
        self.clear_calls()
        _, text = self.run_session(["status", "please look at the work"])
        self.assertIn("project: acme (from the startup folder)", text)
        self.assertNotIn("project: other", text)
        scoped = [call for call in self.calls() if call and call[0] == "say"]
        self.assertTrue(scoped, self.calls())
        self.assertEqual(scoped[0][scoped[0].index("--project") + 1], "acme")

    def test_clearing_the_project_returns_the_session_to_no_project(self) -> None:
        self.attach(str(self.place), "acme")
        session, out = self.direct_session()
        session.paint()
        session.submit("please look at the work")
        self.assertTrue(session.wait_for_idle(20))
        session.clear_project()
        session.submit("status")
        self.assertTrue(session.wait_for_idle(20))
        text = out.getvalue()
        self.assertIn("project: acme (from the startup folder)", text)
        self.assertIn("project: none (no project is set)", text)
        calls = self.calls()
        said = [call for call in calls if call and call[0] == "say"]
        self.assertTrue(said, calls)
        self.assertEqual(said[0][said[0].index("--project") + 1], "acme")
        reads = [call for call in calls if call and call[0] in ("tasks", "status")]
        # The request before the clear read the project; the read after it is
        # attributed to no project at all.
        self.assertTrue(any("--project" in call for call in reads), reads)
        self.assertNotIn("--project", reads[-1])

    def test_a_cleared_project_is_not_restored_by_the_folder(self) -> None:
        self.attach(str(self.place), "acme")
        session, out = self.direct_session()
        session.clear_project()
        session.submit("please look at the work")
        self.assertTrue(session.wait_for_idle(20))
        text = out.getvalue()
        self.assertIn("project: none (no project is set)", text)
        scoped = [call for call in self.calls() if call and call[0] == "say"]
        self.assertTrue(scoped, self.calls())
        self.assertNotIn("--project", scoped[0])

    def test_the_owner_can_set_a_project_without_a_folder(self) -> None:
        session, out = self.direct_session()
        session.switch_project("acme")
        session.refresh()
        text = out.getvalue()
        self.assertIn("project: acme (your own selection)", text)
        calls = self.calls()
        selected = calls.index(["use", "acme", "--json"])
        reads = [
            call
            for call in calls[selected + 1:]
            if call and call[0] in ("tasks", "status")
        ]
        self.assertTrue(reads, calls)
        for call in reads:
            self.assertEqual(call[call.index("--project") + 1], "acme", call)


class MessageModeTest(PlaceCase):
    """The two modes decide which daemon messages appear on the screen."""

    def messages(self, *entries) -> None:
        state = json.loads(self.state_file.read_text(encoding="utf-8"))
        state["messages"] = [
            {"project": project_key, "text": text} for project_key, text in entries
        ]
        self.set_state(state)

    def forget_conversation(self) -> None:
        """Start the next session of this place with no kept conversation.

        A session shows the turns kept for its working place, so a turn read
        back from an earlier session says nothing about what this one shows.
        """
        for kept in (self.store.path.parent / "conversations").glob("*"):
            kept.unlink()

    def test_only_the_active_projects_messages_appear(self) -> None:
        self.attach(str(self.place), "acme")
        self.messages(("acme", "the acme work moved"), ("other", "the other work moved"))
        _, text = self.run_session(["please look at the work"])
        self.assertIn("the acme work moved", text)
        self.assertNotIn("the other work moved", text)

    def test_a_message_naming_the_project_by_another_of_its_names_appears(self) -> None:
        self.attach(str(self.place), "acme")
        state = json.loads(self.state_file.read_text(encoding="utf-8"))
        state["messages"] = [
            {"project": {"id": "acme-1", "name": "acme"}, "text": "the acme work moved"}
        ]
        self.set_state(state)
        _, text = self.run_session(["please look at the work"])
        self.assertIn("the acme work moved", text)

    def test_a_message_naming_no_project_is_shown_only_with_no_project(self) -> None:
        self.messages((None, "a message of no project"))
        _, text = self.run_session(["please look at the work"])
        self.assertIn("a message of no project", text)
        self.attach(str(self.place), "acme")
        self.forget_conversation()
        self.clear_calls()
        _, text = self.run_session(["please look at the work"])
        # A message that names no project belongs to no project, so it never
        # appears while this session is on one.
        self.assertNotIn("a message of no project", text)

    def test_every_projects_messages_appear_with_no_project_active(self) -> None:
        self.messages(
            ("acme", "the acme work moved"), ("other", "the other work moved")
        )
        _, text = self.run_session(["please look at the work"])
        self.assertIn("the acme work moved", text)
        self.assertIn("the other work moved", text)
        # Nothing the owner sends is attributed to a project the owner did not
        # set, so the daemon keeps the messages unfiltered.
        said = [call for call in self.calls() if call and call[0] == "say"]
        self.assertTrue(said, self.calls())
        self.assertNotIn("--project", said[0])

    def test_clearing_the_project_shows_the_previously_hidden_messages(self) -> None:
        self.attach(str(self.place), "acme")
        self.messages(("acme", "the acme work moved"), ("other", "the other work moved"))
        session, out = self.direct_session()
        session.submit("please look at the work")
        self.assertTrue(session.wait_for_idle(20))
        session.clear_project()
        session.submit("please look again")
        self.assertTrue(session.wait_for_idle(20))
        text = out.getvalue()
        cleared = text.index("project: none (no project is set)")
        self.assertIn("the acme work moved", text[:cleared])
        self.assertNotIn("the other work moved", text[:cleared])
        self.assertIn("the other work moved", text[cleared:])
        later = [
            call for call in self.calls() if call and call[0] == "say"
        ][-1]
        self.assertNotIn("--project", later)

    def test_every_message_is_shown_under_the_project_that_reported_it(self) -> None:
        self.messages(
            ("acme", "the acme work moved"), ("other", "the other work moved")
        )
        _, text = self.run_session(["please look at the work"])
        rows = [row.strip() for row in text.splitlines()]
        # Each message is written under the project it belongs to, so the owner
        # tells the projects apart although none of them is the session's own.
        self.assertIn("[acme] the acme work moved", rows)
        self.assertIn("[other] the other work moved", rows)
        # They stay in the order the daemon reported them.
        self.assertLess(
            rows.index("[acme] the acme work moved"),
            rows.index("[other] the other work moved"),
        )

    def test_a_message_naming_its_project_as_an_object_is_written_under_it(self) -> None:
        state = json.loads(self.state_file.read_text(encoding="utf-8"))
        state["messages"] = [
            {
                "project": {"id": "acme-1", "name": "acme"},
                "text": "the acme work moved",
            }
        ]
        self.set_state(state)
        _, text = self.run_session(["please look at the work"])
        # The message is written under the key the engine names first, which is
        # how the session names a project everywhere else.
        self.assertIn("[acme-1] the acme work moved", text)

    def test_a_message_of_the_active_project_is_shown_without_a_project_name(
        self,
    ) -> None:
        self.attach(str(self.place), "acme")
        self.messages(("acme", "the acme work moved"))
        _, text = self.run_session(["please look at the work"])
        self.assertIn("the acme work moved", text)
        self.assertNotIn("[acme]", text)

    def test_a_message_that_names_no_project_shows_with_no_project_set(self) -> None:
        self.messages((None, "a message of no project"))
        _, text = self.run_session(["please look at the work"])
        self.assertIn("a message of no project", text)
        self.assertNotIn("] a message of no project", text)

    def test_clearing_the_project_shows_every_message_under_its_project(self) -> None:
        self.attach(str(self.place), "acme")
        self.messages(
            ("acme", "the acme work moved"), ("other", "the other work moved")
        )
        session, out = self.direct_session()
        session.clear_project()
        session.submit("please look at the work")
        self.assertTrue(session.wait_for_idle(20))
        text = out.getvalue()
        cleared = text.index("project: none (no project is set)")
        # The cleared session shows the messages of both projects again, each
        # under the name of the project that reported it.
        self.assertIn("[acme] the acme work moved", text[cleared:])
        self.assertIn("[other] the other work moved", text[cleared:])

    def test_a_message_naming_another_project_never_changes_the_mode(self) -> None:
        self.attach(str(self.place), "acme")
        self.messages(("other", "the other work moved"))
        _, text = self.run_session(["please look at the work", "status"])
        self.assertIn("project: acme (from the startup folder)", text)
        self.assertNotIn("project: other", text)
        self.assertNotIn("the other work moved", text)
        reads = [call for call in self.calls() if call and call[0] in ("tasks", "status")]
        self.assertTrue(reads)
        for call in reads:
            self.assertEqual(call[call.index("--project") + 1], "acme", call)


class MessageSurfaceTest(unittest.TestCase):
    """A message of another project never joins the message beside it."""

    LABELS = {
        "dialog": "dialog",
        "answer": "answer",
        "state": "state",
        "you": "you",
        "interrupted": "(interrupted)",
        "above": "… %d earlier lines",
        "failed": "(the answer failed)",
    }

    def rows(self, comp) -> list:
        lines, _cursor = comp.frame(60, 20, "", "forgel> ", 0)
        return [line.strip() for line in lines]

    def test_a_message_of_each_project_keeps_its_own_row_and_its_own_name(self) -> None:
        comp = screen.Composition(dict(self.LABELS))
        comp.add_answer()
        comp.append_text("the acme work moved", "acme")
        comp.append_text("the other work moved", "other")
        rows = self.rows(comp)
        self.assertIn("[acme] the acme work moved", rows)
        self.assertIn("[other] the other work moved", rows)

    def test_an_answer_arriving_in_pieces_carries_one_project_name(self) -> None:
        comp = screen.Composition(dict(self.LABELS))
        comp.add_answer()
        comp.append_text("the acme work ", "acme")
        comp.append_text("moved", "acme")
        rows = self.rows(comp)
        self.assertIn("[acme] the acme work moved", rows)
        self.assertEqual("\n".join(rows).count("[acme]"), 1)

    def test_the_terminal_draws_each_message_under_its_project(self) -> None:
        comp = screen.Composition(dict(self.LABELS))
        comp.add_answer()
        comp.append_text("the acme work moved", "acme")
        comp.append_text("the other work moved", "other")
        comp.finish(screen.DONE)
        display = Display(60, 20)
        painter = screen.ScreenPainter(display.write, 60)
        painter.paint(comp, 60, 20, "", "forgel> ", 0)
        rows = [row.strip() for row in display.text().splitlines()]
        self.assertIn("[acme] the acme work moved", rows)
        self.assertIn("[other] the other work moved", rows)

    def test_a_message_of_no_project_joins_no_name(self) -> None:
        comp = screen.Composition(dict(self.LABELS))
        comp.add_answer()
        comp.append_text("a message of no project")
        rows = self.rows(comp)
        self.assertIn("a message of no project", rows)


class EngineFailureTest(PlaceCase):
    """A source that fails is stated, never filled in with a guessed project."""

    def test_an_engine_that_cannot_be_asked_leaves_the_project_undetermined(self) -> None:
        self.attach_engine("other")
        os.environ.update(self.env)
        os.environ["PLACE_STUB_FAIL"] = "*"
        self.daemon.env["PLACE_STUB_FAIL"] = "*"
        try:
            resolution = project.resolve(self.channel(), str(self.place))
        finally:
            os.environ.pop("PLACE_STUB_FAIL", None)
            self.daemon.env.pop("PLACE_STUB_FAIL", None)
        self.assertIsNone(resolution.project)
        self.assertEqual(resolution.origin, project.UNKNOWN)
        self.assertIsNotNone(resolution.folder_failure)

    def test_the_resolution_reports_the_engine_error(self) -> None:
        os.environ.update(self.env)
        os.environ["PLACE_STUB_FAIL"] = "project-for"
        self.daemon.env["PLACE_STUB_FAIL"] = "project-for"
        try:
            with self.assertRaises(EngineError):
                self.channel().call("project-for", {"folder": str(self.place)})
        finally:
            os.environ.pop("PLACE_STUB_FAIL", None)
            self.daemon.env.pop("PLACE_STUB_FAIL", None)


if __name__ == "__main__":
    unittest.main()
