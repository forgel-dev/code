"""The client's configuration surface over the engine's runtime settings operations.

The interactive session and the one-shot command line both read and change the
engine's settings only through the engine's runtime settings operations. They
show the engine's decision — the effective value and its origin when accepted,
the engine's reason when refused — group the settings by the scope the engine
reports, mask secrets, ask for a secret value without echo, report an
environment override and a required restart, and keep every secret out of the
answers, the kept conversation and the input history.
"""

from __future__ import annotations

import contextlib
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
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import config, interactive, remote, screen  # noqa: E402
from forgel_code.cli import main  # noqa: E402
from forgel_code.daemon import Daemon  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from forgel_code.terminal import Terminal  # noqa: E402
from tests.display import Display  # noqa: E402
from tests.fake_daemon import response_handler, start_daemon  # noqa: E402
from tests.settings_engine import SettingsState, settings_handler  # noqa: E402

STUB_ENGINE = textwrap.dedent(
    """\
    import json
    import sys

    argv = sys.argv[1:]
    if argv[:1] == ["version"]:
        value = "0.10.0"
        sys.stdout.write(json.dumps({"ok": True, "kind": "version",
                                     "text": value, "version": value}) + "\\n")
        sys.stdout.flush()
        raise SystemExit(0)
    sys.stdout.write(json.dumps({"ok": True}) + "\\n")
    """
)


def wait_for(predicate, timeout: float = 20.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class Screen(io.StringIO):
    """Output that is a terminal: what is written is drawn on its display."""

    def __init__(self, columns: int = 80, lines: int = 30) -> None:
        super().__init__()
        self.display = Display(columns, lines)

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.display.write(text)
        return len(text)

    def text(self) -> str:
        return self.display.text()


def write_engine(directory: Path) -> Path:
    script = directory / "engine_stub.py"
    script.write_text(STUB_ENGINE, encoding="utf-8")
    launcher = directory / "bin" / "forgel"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text(
        '#!/bin/sh\nexec %s %s "$@"\n'
        % (shlex.quote(sys.executable), shlex.quote(str(script))),
        encoding="utf-8",
    )
    launcher.chmod(
        launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
    )
    return launcher


class SessionCase(unittest.TestCase):
    """An interactive session against a daemon serving the settings contract."""

    size = (80, 30)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.engine_path = write_engine(self.home)
        self.state = SettingsState()
        self.daemon = start_daemon(
            self, self.home / "engine-home", handler=self.handle
        )
        saved = dict(os.environ)
        self.addCleanup(self._restore, saved)
        os.environ.clear()
        os.environ.update(
            {
                "NO_COLOR": "1",
                "FORGEL_HOME": str(self.daemon.home),
                "FORGEL_CODE_HOME": str(self.home / "config"),
                "FORGEL_CODE_NO_DAEMON": "1",
                "FORGEL_ENGINE": str(self.engine_path),
            }
        )
        self.daemon.env = dict(os.environ)

    def handle(self, request):
        return self.state.handle(request)

    def _restore(self, saved) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def open(self) -> interactive.InteractiveSession:
        self.screen = Screen(*self.size)
        self.session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            Session(self.home / "config" / "session.json"),
            self.screen,
            self.screen,
            terminal=Terminal(self.screen, self.screen, size=self.size),
        )
        self.addCleanup(self.end)
        self.session.paint()
        return self.session

    def end(self) -> None:
        self.session.join_state_reader()
        self.session.end_requests()
        self.session.stopped = True

    def type(self, text: str) -> None:
        for character in text:
            self.session.dispatch(Key("char", character))

    def press(self, name: str) -> None:
        self.session.dispatch(Key(name))

    def wait_idle(self) -> None:
        self.assertTrue(self.session.wait_for_idle(20), self.drawn())

    def drawn(self) -> str:
        lines, _cursor = self.session.composition.frame(
            self.size[0],
            self.size[1],
            self.session.composer.text(),
            interactive.PROMPT,
            self.session.composer.caret(),
        )
        return "\n".join(lines)

    def send(self, text: str) -> None:
        self.type(text)
        self.press("enter")
        self.wait_idle()

    def operations(self):
        return [request["operation"] for request in self.daemon.requests]

    def transcript_text(self) -> str:
        path = self.session.transcript.path
        if not path.exists():
            return ""
        return path.read_text(encoding="utf-8")

    def panel_entries(self):
        surface = self.session.composition.task_view
        return list((surface or {}).get("entries") or [])

    def select_panel(self, key: str) -> None:
        entries = self.panel_entries()
        wanted = next(index for index, entry in enumerate(entries) if entry["key"] == key)
        current = int(self.session.composition.task_view["index"])
        while current < wanted:
            self.press("down")
            current += 1
        while current > wanted:
            self.press("up")
            current -= 1

    def open_panel(self) -> None:
        self.type("/config")
        self.press("enter")
        self.assertTrue(
            wait_for(
                lambda: (
                    self.session.composition.task_view is not None
                    and self.session.composition.task_view.get("mode") == "config"
                    and not self.session.active
                )
            ),
            self.drawn(),
        )
        self.wait_idle()


class InteractiveOperationsTest(SessionCase):
    """Listing, reading, setting and removing through the engine."""

    def test_list_reaches_the_engine_and_shows_every_setting(self) -> None:
        self.state.stored["models.default"] = "gpt-4o"
        self.open()
        self.send("/config list")
        shown = self.drawn()
        self.assertIn("settings-list", self.operations())
        self.assertNotIn("say", self.operations())
        self.assertNotIn("command", self.operations())
        for entry in self.state.catalog:
            with self.subTest(key=entry["key"]):
                self.assertIn(entry["key"], shown)
                self.assertIn(entry["description"], shown)
        self.assertIn("gpt-4o", shown)
        self.assertIn("stored", shown)
        self.assertIn("engine", shown)
        self.assertIn("project", shown)
        self.assertIn("secret", shown)
        # The engine decides: the client sent no value of its own.
        self.assertIn(
            {"operation": "settings-list", "params": {}},
            [
                {"operation": request["operation"], "params": request["params"]}
                for request in self.daemon.requests
            ],
        )

    def test_get_reads_one_setting(self) -> None:
        self.state.stored["models.default"] = "gpt-4o"
        self.open()
        self.send("/config get models.default")
        shown = self.drawn()
        self.assertIn("settings-get", self.operations())
        self.assertIn("models.default = gpt-4o", shown)
        self.assertIn("source: stored", shown)
        self.assertIn("The model the engine uses for its requests.", shown)
        self.assertNotIn("models.base_url =", shown)
        self.assertNotIn("say", self.operations())

    def test_set_takes_effect_through_the_engine(self) -> None:
        self.open()
        self.send("/config set models.default gpt-4o")
        self.assertEqual(self.state.stored["models.default"], "gpt-4o")
        shown = self.drawn()
        self.assertIn("settings-set", self.operations())
        self.assertIn("models.default = gpt-4o", shown)
        self.assertIn("source: stored", shown)
        self.assertNotIn("say", self.operations())
        self.assertNotIn("command", self.operations())

    def test_unset_restores_the_default_and_reports_it(self) -> None:
        self.state.stored["models.default"] = "gpt-4o"
        self.open()
        self.send("/config unset models.default")
        self.assertNotIn("models.default", self.state.stored)
        shown = self.drawn()
        self.assertIn("settings-unset", self.operations())
        self.assertIn("models.default = gpt-4o-mini", shown)
        self.assertIn("source: default", shown)
        self.assertNotIn("say", self.operations())

    def test_unknown_and_invalid_answers_explain_and_keep_the_session(self) -> None:
        self.open()
        self.send("/config get no.such.setting")
        refused = self.drawn()
        self.assertIn("not in the engine's catalog", refused)
        self.assertIn("/config list", refused)
        self.assertNotIn("say", self.operations())

        self.send("/config set engine.log_level loud")
        invalid = self.drawn()
        self.assertIn("must be one of", invalid)
        self.assertIn("/config list", invalid)
        self.assertNotIn("say", self.operations())
        self.assertNotIn("engine.log_level", self.state.stored)

        # The session is usable afterwards: the next command is carried out.
        self.send("/config get models.default")
        self.assertIn("models.default = gpt-4o-mini", self.drawn())

    def test_incomplete_and_malformed_use_never_reaches_the_model(self) -> None:
        self.open()
        cases = [
            "/config get",
            "/config set models.default",
            "/config unset",
            "/config bogus",
            "/config get a b",
        ]
        for text in cases:
            with self.subTest(text=text):
                before = len(self.operations())
                self.send(text)
                shown = self.drawn()
                self.assertIn("/config [list", shown)
                self.assertNotIn("say", self.operations())
                # Nothing beyond the metadata read of set can reach the engine.
                recent = self.operations()[before:]
                self.assertNotIn("settings-set", recent)
                self.assertNotIn("settings-unset", recent)
        self.send("/config list")
        self.assertIn("models.default", self.drawn())


class PanelTest(SessionCase):
    """The grouped settings panel, its changes and its reset."""

    def test_panel_groups_settings_with_value_origin_description_and_kind(self) -> None:
        self.state.stored["models.default"] = "gpt-4o"
        self.state.stored["models.base_url"] = "https://stored.example/v1"
        self.state.outside["models.base_url"] = "https://env.example/v1"
        self.open()
        self.open_panel()
        shown = self.drawn()
        self.assertIn("settings", shown)
        for group in ("engine", "project", "secret"):
            self.assertIn(group, shown)
        for entry in self.state.catalog:
            with self.subTest(key=entry["key"]):
                self.assertIn(entry["key"], shown)
                self.assertIn(entry["description"], shown)
                self.assertIn(entry["scope"], shown)
        self.assertIn("models.default = gpt-4o", shown)
        self.assertIn("source: stored", shown)
        self.assertIn("https://env.example/v1", shown)
        self.assertIn("overridden from the environment", shown)
        self.assertIn("stored value: https://stored.example/v1", shown)
        self.assertIn("secret: yes", shown)
        self.assertIn("secret: no", shown)
        self.assertIn(screen.CONFIG_PICK + "models.default", shown)

    def test_change_and_reset_from_the_panel_take_effect_in_the_engine(self) -> None:
        self.open()
        self.open_panel()
        self.select_panel("models.default")
        self.press("enter")
        self.assertIn("models.default", self.session.composition.task_view["edit"])
        self.type("gpt-4o")
        self.press("enter")
        self.assertEqual(self.state.stored["models.default"], "gpt-4o")
        shown = self.drawn()
        self.assertIn("models.default = gpt-4o", shown)
        self.assertIn("settings-set", self.operations())
        self.assertNotIn("say", self.operations())
        self.assertEqual(self.session.composition.task_view["mode"], "config")

        self.select_panel("models.default")
        self.session.dispatch(Key("char", "r"))
        self.assertNotIn("models.default", self.state.stored)
        after = self.drawn()
        self.assertIn("models.default = gpt-4o-mini", after)
        self.assertIn("settings-unset", self.operations())
        self.assertNotIn("say", self.operations())

    def test_closing_the_panel_returns_to_a_usable_input(self) -> None:
        self.state.stored["models.api_key"] = "sk-configured-key"
        self.open()
        self.open_panel()
        self.assertIsNotNone(self.session.composition.task_view)
        self.press("escape")
        self.assertIsNone(self.session.composition.task_view)
        before = len([op for op in self.operations() if op == "say"])
        self.type("a normal message")
        self.press("enter")
        self.assertTrue(
            wait_for(lambda: "say" in self.operations()), self.drawn()
        )
        self.wait_idle()
        self.assertGreaterEqual(
            len([op for op in self.operations() if op == "say"]), before + 1
        )
        # A configuration command works again after the message.
        self.send("/config list")
        self.assertIn("models.default", self.drawn())

    def test_panel_shows_the_retained_state_after_a_change_and_a_reset(self) -> None:
        self.open()
        self.send("/config set models.default gpt-4o")
        self.open_panel()
        shown = self.drawn()
        self.assertIn("models.default = gpt-4o", shown)
        self.assertIn("source: stored", shown)
        self.select_panel("models.default")
        self.session.dispatch(Key("char", "r"))
        self.assertIn("models.default = gpt-4o-mini", self.drawn())
        self.assertIn("source: default", self.drawn())


class SecretTest(SessionCase):
    """Secrets entered without echo and never shown or kept."""

    SECRET = "sk-very-secret-value-42"

    def test_setting_a_secret_asks_without_echo_and_keeps_no_copy(self) -> None:
        self.open()
        self.type("/config set models.api_key")
        self.press("enter")
        self.assertTrue(
            wait_for(lambda: self.session.secret_prompt is not None),
            self.drawn(),
        )
        self.assertIn("models.api_key", self.drawn())
        for character in self.SECRET:
            self.session.dispatch(Key("char", character))
        self.assertEqual(self.session.composer.text(), "")
        self.assertNotIn(self.SECRET, self.drawn())
        self.assertNotIn(self.SECRET[:4], self.screen.text())
        self.press("enter")
        self.wait_idle()
        self.assertIsNone(self.session.secret_prompt)
        self.assertEqual(self.state.stored["models.api_key"], self.SECRET)
        self.assertNotIn(self.SECRET, self.drawn())
        self.assertNotIn(self.SECRET, self.transcript_text())
        self.assertNotIn(self.SECRET, "\n".join(self.session.composer.history))
        self.assertIn("settings-set", self.operations())

        # The listing and a read show only the engine's mask.
        self.send("/config list")
        listed = self.drawn()
        self.assertIn("models.api_key = %s (source: stored)" % config.MASK, listed)
        self.assertNotIn(self.SECRET, listed)
        self.send("/config get models.api_key")
        read = self.drawn()
        self.assertIn(config.MASK, read)
        self.assertNotIn(self.SECRET, read)

    def test_inline_secret_value_is_not_used_kept_or_drawn(self) -> None:
        inline = "inline-secret-999"
        self.open()
        self.type("/config set models.api_key " + inline)
        self.press("enter")
        self.assertTrue(
            wait_for(lambda: self.session.secret_prompt is not None),
            self.drawn(),
        )
        self.assertNotIn(inline, self.drawn())
        self.assertNotIn(inline, self.transcript_text())
        self.assertNotIn(inline, "\n".join(self.session.composer.history))
        for character in self.SECRET:
            self.session.dispatch(Key("char", character))
        self.press("enter")
        self.wait_idle()
        self.assertEqual(self.state.stored["models.api_key"], self.SECRET)
        self.assertNotEqual(self.state.stored["models.api_key"], inline)
        self.assertNotIn(inline, self.drawn())
        self.assertNotIn(self.SECRET, self.drawn())
        self.assertNotIn(inline, self.transcript_text())
        self.assertNotIn(self.SECRET, self.transcript_text())
        self.assertNotIn(inline, "\n".join(self.session.composer.history))

    def test_refused_secret_is_reported_with_the_reason_and_not_the_value(self) -> None:
        self.open()
        self.type("/config set models.api_key")
        self.press("enter")
        self.assertTrue(
            wait_for(lambda: self.session.secret_prompt is not None),
            self.drawn(),
        )
        refused = "invalid-secret"
        for character in refused:
            self.session.dispatch(Key("char", character))
        self.press("enter")
        self.wait_idle()
        shown = self.drawn()
        self.assertIn("the provider refused the key", shown)
        self.assertNotIn(refused, shown)
        self.assertNotIn(refused, self.transcript_text())
        self.assertNotIn(refused, "\n".join(self.session.composer.history))
        self.assertNotIn("models.api_key", self.state.stored)
        self.assertIsNone(self.session.secret_prompt)

    def test_cancelling_a_secret_keeps_the_session_and_changes_nothing(self) -> None:
        self.open()
        self.type("/config set models.api_key")
        self.press("enter")
        self.assertTrue(
            wait_for(lambda: self.session.secret_prompt is not None),
            self.drawn(),
        )
        self.press("escape")
        self.wait_idle()
        self.assertIsNone(self.session.secret_prompt)
        self.assertNotIn("models.api_key", self.state.stored)
        self.assertIn("no value was entered", self.drawn())

    def test_panel_secret_entry_is_hidden_and_masked(self) -> None:
        self.open()
        self.open_panel()
        self.select_panel("models.api_key")
        self.press("enter")
        self.assertTrue(
            wait_for(lambda: self.session.secret_prompt is not None),
            self.drawn(),
        )
        for character in self.SECRET:
            self.session.dispatch(Key("char", character))
        self.assertNotIn(self.SECRET, self.drawn())
        self.assertEqual(self.session.composer.text(), "")
        self.press("enter")
        self.assertEqual(self.state.stored["models.api_key"], self.SECRET)
        shown = self.drawn()
        self.assertIn("models.api_key = %s" % config.MASK, shown)
        self.assertNotIn(self.SECRET, shown)
        self.assertNotIn(self.SECRET, self.transcript_text())
        self.assertNotIn(self.SECRET, "\n".join(self.session.composer.history))
        self.assertEqual(self.session.composition.task_view["mode"], "config")


class OriginRestartTest(SessionCase):
    """Origin, environment override, restart and catalog information."""

    def test_environment_override_is_marked_and_distinct_from_stored(self) -> None:
        self.state.stored["models.default"] = "stored-model"
        self.state.outside["models.default"] = "env-model"
        self.open()
        self.send("/config get models.default")
        shown = self.drawn()
        self.assertIn("models.default = env-model", shown)
        self.assertIn("source: environment", shown)
        self.assertIn("overridden from the environment", shown)
        self.assertIn("stored value: stored-model", shown)

    def test_removing_a_stored_value_leaves_the_override_in_effect(self) -> None:
        self.state.stored["models.default"] = "stored-model"
        self.state.outside["models.default"] = "env-model"
        self.open()
        self.send("/config unset models.default")
        shown = self.drawn()
        self.assertNotIn("models.default", self.state.stored)
        self.assertIn("models.default = env-model", shown)
        self.assertIn("source: environment", shown)

    def test_restart_requirement_is_part_of_the_answer(self) -> None:
        self.open()
        self.send("/config set engine.log_level debug")
        shown = self.drawn()
        self.assertIn("engine.log_level = debug", shown)
        self.assertIn(
            "this change takes effect only after the engine restarts", shown
        )

    def test_every_displayed_setting_carries_catalog_information(self) -> None:
        self.open()
        self.send("/config list")
        shown = self.drawn()
        self.assertIn("scope: engine", shown)
        self.assertIn("scope: project", shown)
        self.assertIn("scope: secret", shown)
        self.assertIn("secret: yes", shown)
        self.assertIn("secret: no", shown)
        self.assertIn("restart: yes", shown)
        self.assertIn("The key that authenticates requests", shown)

    def test_engine_without_a_model_key_can_be_configured(self) -> None:
        self.assertNotIn("models.api_key", self.state.stored)
        self.open()
        self.send("/config list")
        self.assertIn("models.api_key", self.drawn())
        self.assertIn("(not set)", self.drawn())
        self.type("/config set models.api_key")
        self.press("enter")
        self.assertTrue(
            wait_for(lambda: self.session.secret_prompt is not None),
            self.drawn(),
        )
        for character in "sk-new-key":
            self.session.dispatch(Key("char", character))
        self.press("enter")
        self.wait_idle()
        self.assertEqual(self.state.stored["models.api_key"], "sk-new-key")


class ClientAsInterfaceTest(SessionCase):
    """No cache, no configuration file, no process environment, no connection setting."""

    def test_a_change_made_elsewhere_shows_on_the_next_read(self) -> None:
        self.open()
        self.send("/config get models.default")
        self.assertIn("models.default = gpt-4o-mini", self.drawn())
        self.state.stored["models.default"] = "changed-elsewhere"
        self.send("/config get models.default")
        shown = self.drawn()
        self.assertIn("models.default = changed-elsewhere", shown)
        self.assertIn("source: stored", shown)

        self.open_panel()
        self.assertIn("models.default = changed-elsewhere", self.drawn())
        self.state.stored["models.default"] = "changed-again"
        self.press("escape")
        self.open_panel()
        self.assertIn("models.default = changed-again", self.drawn())

    def test_no_configuration_file_and_no_process_environment_change(self) -> None:
        self.open()
        before = dict(os.environ)
        config_home = self.home / "config"
        before_files = set()
        if config_home.exists():
            before_files = {
                path
                for path in config_home.rglob("*")
                if path.is_file() and "conversations" not in path.parts
            }
        self.send("/config list")
        self.send("/config get models.default")
        self.send("/config set models.default gpt-4o")
        self.send("/config unset models.default")
        self.assertEqual(dict(os.environ), before)
        after_files = set()
        if config_home.exists():
            after_files = {
                path
                for path in config_home.rglob("*")
                if path.is_file() and "conversations" not in path.parts
            }
        self.assertEqual(after_files, before_files)

    def test_connection_settings_are_never_offered_or_settable(self) -> None:
        self.open()
        self.send("/config list")
        shown = self.drawn()
        for forbidden in (
            "FORGEL_ENGINE",
            "FORGEL_CODE_REMOTE",
            "FORGEL_CODE_TOKEN",
            "FORGEL_CODE_HOME",
            "engine.path",
            "remote.address",
        ):
            self.assertNotIn(forbidden, shown)
        self.send("/config set remote.address https://elsewhere.example")
        refused = self.drawn()
        self.assertIn("not in the engine's catalog", refused)
        self.assertNotIn("remote.address", self.state.stored)
        self.assertNotIn("FORGEL_CODE_REMOTE", os.environ)


class CliCase(unittest.TestCase):
    """The non-interactive configuration command over the same daemon channel."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.engine_path = write_engine(self.home)
        self.state = SettingsState()
        self.daemon = start_daemon(
            self, self.home / "engine-home", handler=self.handle
        )
        self.env = {
            "PATH": os.environ.get("PATH", ""),
            "NO_COLOR": "1",
            "FORGEL_HOME": str(self.daemon.home),
            "FORGEL_CODE_HOME": str(self.home / "config"),
            "FORGEL_CODE_NO_DAEMON": "1",
            "FORGEL_ENGINE": str(self.engine_path),
        }
        self.daemon.env = dict(self.env)

    def handle(self, request):
        return self.state.handle(request)

    def run_client(self, *args: str, stdin_text: str = ""):
        stdout, stderr = io.StringIO(), io.StringIO()
        saved = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.env)
        try:
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                stderr
            ):
                with mock.patch("sys.stdin", io.StringIO(stdin_text)):
                    code = main(list(args))
        finally:
            os.environ.clear()
            os.environ.update(saved)
        return code, stdout.getvalue(), stderr.getvalue()

    def operations(self):
        return [request["operation"] for request in self.daemon.requests]

    def test_four_operations_readable_text_and_structured_answer(self) -> None:
        self.state.stored["models.default"] = "gpt-4o"
        code, stdout, stderr = self.run_client("config", "list")
        self.assertEqual(code, 0, stderr)
        for entry in self.state.catalog:
            self.assertIn(entry["key"], stdout)
            self.assertIn(entry["description"], stdout)
        self.assertIn("gpt-4o", stdout)
        self.assertIn("source: stored", stdout)
        self.assertNotIn("{", stdout)

        code, stdout, stderr = self.run_client("config", "list", "--json")
        self.assertEqual(code, 0, stderr)
        parsed = json.loads(stdout)
        self.assertTrue(parsed["ok"])
        self.assertEqual(len(parsed["result"]["settings"]), len(self.state.catalog))

        code, stdout, stderr = self.run_client("config", "get", "models.default")
        self.assertEqual(code, 0, stderr)
        self.assertIn("models.default = gpt-4o", stdout)
        code, stdout, stderr = self.run_client(
            "config", "get", "models.default", "--json"
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(
            json.loads(stdout)["result"]["setting"]["value"], "gpt-4o"
        )

        code, stdout, stderr = self.run_client(
            "config", "set", "models.default", "gpt-4o-mini"
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.state.stored["models.default"], "gpt-4o-mini")
        self.assertIn("models.default = gpt-4o-mini", stdout)
        code, stdout, stderr = self.run_client(
            "config", "set", "models.default", "gpt-4o", "--json"
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(
            json.loads(stdout)["result"]["setting"]["value"], "gpt-4o"
        )
        self.assertEqual(self.state.stored["models.default"], "gpt-4o")

        code, stdout, stderr = self.run_client(
            "config", "unset", "models.default"
        )
        self.assertEqual(code, 0, stderr)
        self.assertNotIn("models.default", self.state.stored)
        self.assertIn("source: default", stdout)
        code, stdout, stderr = self.run_client(
            "config", "unset", "models.default", "--json"
        )
        self.assertNotEqual(code, 0)
        parsed = json.loads(stdout)
        self.assertFalse(parsed["ok"])

        operations = self.operations()
        for expected in (
            "settings-list",
            "settings-get",
            "settings-set",
            "settings-unset",
        ):
            self.assertIn(expected, operations)
        self.assertNotIn("say", operations)
        self.assertNotIn("command", operations)

    def test_failures_exit_non_zero_with_one_structured_report(self) -> None:
        cases = [
            (("config",), "action"),
            (("config", "bogus"), "invalid choice"),
            (("config", "get"), "key"),
            (("config", "set", "models.default"), "needs a value"),
            (("config", "get", "no.such.setting"), "not in the engine's catalog"),
            (("config", "set", "engine.log_level", "loud"), "must be one of"),
        ]
        for args, expected in cases:
            with self.subTest(args=args):
                code, stdout, stderr = self.run_client(*args, "--json")
                self.assertNotEqual(code, 0)
                self.assertIn(expected, stderr)
                self.assertEqual(stdout.count("\n"), 1, stdout)
                parsed = json.loads(stdout)
                self.assertFalse(parsed["ok"])
                self.assertIn(expected, parsed["error"])
        self.assertNotIn("say", self.operations())

    def test_secret_is_asked_without_echo_and_never_printed(self) -> None:
        secret = "sk-cli-secret-value-7"
        code, stdout, stderr = self.run_client(
            "config", "set", "models.api_key", stdin_text=secret + "\n"
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.state.stored["models.api_key"], secret)
        self.assertIn("value for models.api_key", stderr)
        self.assertNotIn(secret, stdout)
        self.assertNotIn(secret, stderr)

        secret_prompted = "sk-cli-prompted-json-8"
        code, stdout, stderr = self.run_client(
            "config",
            "set",
            "models.api_key",
            "--json",
            stdin_text=secret_prompted + "\n",
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.state.stored["models.api_key"], secret_prompted)
        self.assertIn("value for models.api_key", stderr)
        self.assertEqual(stdout.count("\n"), 1, stdout)
        self.assertNotIn(secret_prompted, stdout)
        self.assertNotIn(secret_prompted, stderr)
        parsed = json.loads(stdout)
        self.assertTrue(parsed["ok"])
        self.assertNotIn(secret_prompted, json.dumps(parsed))

        code, stdout, stderr = self.run_client(
            "config", "set", "models.api_key", secret, "--json"
        )
        self.assertEqual(code, 0, stderr)
        self.assertNotIn(secret, stdout)
        self.assertNotIn(secret, stderr)
        parsed = json.loads(stdout)
        self.assertTrue(parsed["ok"])
        self.assertNotIn(secret, json.dumps(parsed))
        self.assertIn(config.MASK, json.dumps(parsed))
        self.assertEqual(self.state.stored["models.api_key"], secret)

        code, stdout, stderr = self.run_client(
            "config", "set", "models.api_key", "invalid-secret", "--json"
        )
        self.assertNotEqual(code, 0)
        self.assertIn("the provider refused the key", stderr)
        self.assertNotIn("invalid-secret", stdout)
        self.assertNotIn("invalid-secret", stderr)
        self.assertNotIn("invalid-secret", json.dumps(json.loads(stdout)))

        code, stdout, stderr = self.run_client(
            "config", "get", "models.api_key", "--json"
        )
        self.assertEqual(code, 0, stderr)
        self.assertNotIn(secret, stdout)
        self.assertIn(config.MASK, stdout)

    def test_override_restart_and_setting_information_in_readable_text(self) -> None:
        self.state.stored["models.default"] = "stored-model"
        self.state.outside["models.default"] = "env-model"
        code, stdout, stderr = self.run_client("config", "get", "models.default")
        self.assertEqual(code, 0, stderr)
        self.assertIn("models.default = env-model", stdout)
        self.assertIn("source: environment", stdout)
        self.assertIn("overridden from the environment", stdout)
        self.assertIn("stored value: stored-model", stdout)

        code, stdout, stderr = self.run_client(
            "config", "set", "engine.log_level", "debug"
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn(
            "this change takes effect only after the engine restarts", stdout
        )
        self.assertIn("scope: engine", stdout)
        self.assertIn("secret: no", stdout)

    def test_no_configuration_file_and_no_process_environment_change(self) -> None:
        before_env = dict(self.env)
        for args in (
            ("config", "list"),
            ("config", "get", "models.default"),
            ("config", "set", "models.default", "gpt-4o"),
            ("config", "unset", "models.default"),
        ):
            code, _, stderr = self.run_client(*args)
            self.assertEqual(code, 0, stderr)
        home = self.home / "config"
        self.assertFalse(home.exists() and any(home.rglob("*")))
        self.assertEqual(dict(self.env), before_env)

    def test_connection_settings_are_not_offered_and_no_connection_option_added(
        self,
    ) -> None:
        from forgel_code.cli import build_parser

        help_text = build_parser().format_help()
        self.assertIn("--remote", help_text)
        self.assertIn("--token", help_text)
        self.assertIn("config", help_text)
        self.assertNotIn("--address", help_text)
        code, stdout, stderr = self.run_client(
            "config", "set", "remote.address", "https://elsewhere.example", "--json"
        )
        self.assertNotEqual(code, 0)
        self.assertIn("not in the engine's catalog", stderr)
        parsed = json.loads(stdout)
        self.assertFalse(parsed["ok"])
        self.assertNotIn("remote.address", self.state.stored)


class SecretPromptTest(unittest.TestCase):
    """The non-interactive secret prompt on a real terminal."""

    def test_a_secret_is_read_without_echo_on_a_terminal(self) -> None:
        import os
        import pty
        import select
        import threading

        master, slave = pty.openpty()

        def close(fd: int) -> None:
            try:
                os.close(fd)
            except OSError:
                pass

        self.addCleanup(close, master)
        source = os.fdopen(slave, "r", encoding="utf-8", newline="")
        self.addCleanup(source.close)
        out = io.StringIO()
        result = {}
        reader = threading.Thread(
            target=lambda: result.setdefault(
                "value",
                config.read_secret("value: ", inp=source, out=out),
            )
        )
        reader.start()
        self.assertTrue(wait_for(lambda: "value:" in out.getvalue(), 5.0))
        secret = "sk-pty-secret-13"
        os.write(master, (secret + "\n").encode("utf-8"))
        reader.join(5.0)
        self.assertFalse(reader.is_alive())
        self.assertEqual(result.get("value"), secret)
        self.assertNotIn(secret, out.getvalue())
        ready, _writable, _failed = select.select([master], [], [], 0.1)
        echoed = os.read(master, 4096) if ready else b""
        self.assertNotIn(secret.encode("utf-8"), echoed)


class RemoteConfigTest(unittest.TestCase):
    """The same configuration behaviour against a remote engine target."""

    @classmethod
    def setUpClass(cls) -> None:
        from tests import test_remote_target

        test_remote_target.setUpModule()
        cls.helpers = test_remote_target

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.engine_path = write_engine(self.home)
        self.state = SettingsState()
        base = response_handler(
            {
                "status": {"ok": True, "release": {"version": "0.9.0", "state": "open"}},
                "tasks": {"ok": True, "tasks": []},
                "projects": {"ok": True, "projects": []},
                "project-for": {"ok": True, "project": None},
                "session": {"ok": True, "project": None, "questions": []},
                "say": {"ok": True, "reply": "done"},
            }
        )

        def handler(request):
            if self.state.handle(request):
                return True
            return base(request)

        self.server = self.helpers.start_remote(self, self.home, handler=handler)
        self.address = "https://127.0.0.1:%d" % self.server.port
        self.token = self.helpers.TOKEN
        self.env = {
            "PATH": os.environ.get("PATH", ""),
            "NO_COLOR": "1",
            "FORGEL_HOME": str(self.home / "engine-home"),
            "FORGEL_CODE_HOME": str(self.home / "client"),
            "FORGEL_CODE_NO_DAEMON": "1",
            "FORGEL_ENGINE": str(self.engine_path),
            "SSL_CERT_FILE": str(self.helpers.TRUSTED_CERT),
        }

    def run_client(self, *args: str):
        stdout, stderr = io.StringIO(), io.StringIO()
        saved = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.env)
        try:
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                stderr
            ):
                code = main(list(args))
        finally:
            os.environ.clear()
            os.environ.update(saved)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cli_configuration_reaches_the_remote_engine(self) -> None:
        code, stdout, stderr = self.run_client(
            "config",
            "list",
            "--json",
            "--remote",
            self.address,
            "--token",
            self.token,
        )
        self.assertEqual(code, 0, stderr)
        parsed = json.loads(stdout)
        self.assertTrue(parsed["ok"])
        self.assertEqual(len(parsed["result"]["settings"]), len(self.state.catalog))

        code, stdout, stderr = self.run_client(
            "config",
            "set",
            "models.default",
            "gpt-4o",
            "--json",
            "--remote",
            self.address,
            "--token",
            self.token,
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.state.stored["models.default"], "gpt-4o")

        code, stdout, stderr = self.run_client(
            "config",
            "get",
            "no.such.setting",
            "--json",
            "--remote",
            self.address,
            "--token",
            self.token,
        )
        self.assertNotEqual(code, 0)
        self.assertIn("not in the engine's catalog", stderr)
        parsed = json.loads(stdout)
        self.assertFalse(parsed["ok"])

        operations = [request["operation"] for request in self.server.requests]
        for expected in ("settings-list", "settings-set", "settings-get"):
            self.assertIn(expected, operations)

    def test_interactive_configuration_reaches_the_remote_engine(self) -> None:
        from tests.settings_engine import settings_handler as handler_for

        self.state.stored["models.default"] = "gpt-4o"
        self.server.handler = handler_for(self.state)
        screen_out = Screen(80, 30)
        session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            Session(self.home / "client" / "session.json"),
            screen_out,
            screen_out,
            daemon=Daemon(
                Engine(str(self.engine_path)), self.address, self.token
            ),
        )
        self.addCleanup(session.end_requests)
        self.addCleanup(session.join_state_reader)
        saved = dict(os.environ)
        self.addCleanup(self._restore, saved)
        os.environ.clear()
        os.environ.update(self.env)
        try:
            session.paint()
            for character in "/config list":
                session.dispatch(Key("char", character))
            session.dispatch(Key("enter"))
            self.assertTrue(
                session.wait_for_idle(20),
                "\n".join(
                    session.composition.frame(
                        80, 30, session.composer.text(), interactive.PROMPT, 0
                    )[0]
                ),
            )
            text = "\n".join(
                session.composition.frame(
                    80, 30, session.composer.text(), interactive.PROMPT, 0
                )[0]
            )
            self.assertIn("models.default = gpt-4o", text)
            self.assertIn("source: stored", text)
            operations = [
                request["operation"] for request in self.server.requests
            ]
            self.assertIn("settings-list", operations)
            session.composition.set_task_view(None)
        finally:
            session.cancel_secret_prompt()
            session.stopped = True

    def _restore(self, saved) -> None:
        os.environ.clear()
        os.environ.update(saved)


if __name__ == "__main__":
    unittest.main()
