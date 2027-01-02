"""The unconfigured engine state and the broken key/endpoint explanation.

An engine that reports no model key opens the session in a clear unconfigured
state, works only with configuration, help and exit, explains free text and
other commands without sending them, and returns to normal operation in the
same session once a model key is present. A failing key and endpoint pair is
shown with the engine's own explanation, never as the unconfigured state.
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

from forgel_code import config, interactive, screen, slash  # noqa: E402
from forgel_code.cli import main as cli_main  # noqa: E402
from forgel_code.daemon import Daemon  # noqa: E402
from forgel_code.engine import Engine, EngineError  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from forgel_code.terminal import Terminal  # noqa: E402
from tests.display import Display  # noqa: E402
from tests.fake_daemon import response_handler, start_daemon  # noqa: E402
from tests.settings_engine import REQUIRED_SETTINGS, SettingsState  # noqa: E402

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

BROKEN_PAIR = (
    "the model key and endpoint pair does not work: one of the two "
    "(model.api_key or models.base_url) is specified incorrectly"
)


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


def wait_for(predicate, timeout: float = 20.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class Screen(io.StringIO):
    """Output that is a terminal: what is written is drawn on its display."""

    def __init__(self, columns: int = 120, lines: int = 40) -> None:
        super().__init__()
        self.display = Display(columns, lines)

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.display.write(text)
        return len(text)

    def text(self) -> str:
        return self.display.text()


class UnreachableDaemon:
    """A target that is not reachable and records every attempted call."""

    is_remote = False
    remote_error = None

    def __init__(self) -> None:
        self.calls = []

    def call(self, operation, params=None):
        self.calls.append(("call", operation))
        raise EngineError("the daemon is unavailable")

    def command(self, argv):
        self.calls.append(("command", list(argv)))
        raise EngineError("the daemon is unavailable")


class WordingTest(unittest.TestCase):
    """The unconfigured wording exists in every session language."""

    def test_the_wording_follows_the_four_languages(self) -> None:
        english = interactive.unconfigured_notice_text("en")
        for lang in ("en", "ru", "fr", "es"):
            with self.subTest(lang=lang):
                notice = interactive.unconfigured_notice_text(lang)
                free = interactive.unconfigured_free_text_text(lang)
                command = interactive.unconfigured_command_text(lang)
                for text in (notice, free, command):
                    self.assertIn(config.MODEL_KEY, text)
                    self.assertIn("/config", text)
                self.assertIn("/help", notice)
                self.assertIn("/exit", notice)
                if lang != "en":
                    self.assertNotEqual(notice, english)

    def test_the_report_keeps_the_missing_settings_and_engine_explanation(
        self,
    ) -> None:
        report = config.configuration_report(
            {
                "ok": True,
                "configured": False,
                "missing": ["models.base_url"],
                "requirements": ["the engine requires an endpoint address"],
                "text": "complete the engine configuration",
            }
        )
        self.assertIsNotNone(report)
        self.assertFalse(report.configured)
        self.assertEqual(report.missing, ("models.base_url",))
        self.assertIn("the engine requires an endpoint address", report.requirements)
        self.assertIn("complete the engine configuration", report.requirements)

        structured = config.configuration_report(
            {
                "configured": False,
                "missing": [],
                "requirements": [
                    {"key": "models.default", "text": "the model name is empty"}
                ],
            }
        )
        self.assertEqual(structured.missing, ("models.default",))
        self.assertEqual(structured.requirements, ("the model name is empty",))

        bare = config.configuration_report(
            {"configured": False, "missing": [], "requirements": []}
        )
        self.assertEqual(bare.missing, ())
        self.assertEqual(bare.requirements, ())

    def test_wording_without_a_reported_missing_setting_names_none(self) -> None:
        for lang in ("en", "ru", "fr", "es"):
            with self.subTest(lang=lang):
                notice = interactive.unconfigured_notice_text(lang, [], [])
                free = interactive.unconfigured_free_text_text(lang, [], [])
                command = interactive.unconfigured_command_text(lang, [], [])
                for text in (notice, free, command):
                    self.assertNotIn(config.MODEL_KEY, text)
                    self.assertIn("/config", text)
                self.assertIn("/help", notice)
                self.assertIn("/exit", notice)

    def test_the_wording_names_any_setting_the_engine_reports_missing(self) -> None:
        missing = ["models.base_url"]
        requirements = ["the engine needs models.base_url"]
        for lang in ("en", "ru", "fr", "es"):
            with self.subTest(lang=lang):
                notice = interactive.unconfigured_notice_text(lang, missing, requirements)
                free = interactive.unconfigured_free_text_text(
                    lang, missing, requirements
                )
                command = interactive.unconfigured_command_text(
                    lang, missing, requirements
                )
                for text in (notice, free, command):
                    self.assertIn("models.base_url", text)
                    self.assertIn("/config", text)
                    self.assertIn("the engine needs models.base_url", text)
                    self.assertNotIn("model.api_key", text)
                self.assertIn("/help", notice)
                self.assertIn("/exit", notice)

    def test_a_satisfied_requirement_is_never_read_as_missing(self) -> None:
        mixed = config.configuration_report(
            {
                "ok": True,
                "configured": False,
                "missing": [config.MODEL_KEY],
                "requirements": [
                    {
                        "key": config.MODEL_KEY,
                        "satisfied": False,
                        "text": "the engine needs the model key",
                    },
                    {"key": "models.base_url", "satisfied": True},
                    {"key": "models.default", "satisfied": True},
                ],
            }
        )
        self.assertIsNotNone(mixed)
        self.assertEqual(mixed.missing, (config.MODEL_KEY,))
        self.assertEqual(mixed.requirements, ("the engine needs the model key",))

        all_satisfied = config.configuration_report(
            {
                "configured": False,
                "missing": [],
                "requirements": [
                    {"key": key, "satisfied": True} for key in REQUIRED_SETTINGS
                ],
            }
        )
        self.assertEqual(all_satisfied.missing, ())
        self.assertEqual(all_satisfied.requirements, ())

    def test_the_stand_in_reports_every_required_setting_with_its_state(
        self,
    ) -> None:
        report = SettingsState().state_report()
        self.assertFalse(report["configured"])
        self.assertEqual(report["missing"], [config.MODEL_KEY])
        entries = {entry["key"]: entry for entry in report["requirements"]}
        self.assertEqual(set(entries), set(REQUIRED_SETTINGS))
        self.assertIs(entries[config.MODEL_KEY]["satisfied"], False)
        self.assertIs(entries["models.base_url"]["satisfied"], True)
        self.assertIs(entries["models.default"]["satisfied"], True)

    def test_the_wording_never_claims_defaults_for_a_reported_missing_setting(
        self,
    ) -> None:
        claims = {
            "en": ("defaults or stored values", "have defaults"),
            "ru": ("значения по умолчанию", "сохранённые значения"),
            "fr": ("valeurs par défaut", "enregistrées"),
            "es": ("valores predeterminados", "guardados"),
        }
        for lang, phrases in claims.items():
            for missing in (
                ["models.base_url"],
                ["models.default"],
                ["models.base_url", "models.default"],
            ):
                with self.subTest(lang=lang, missing=missing):
                    texts = (
                        interactive.unconfigured_notice_text(lang, missing, []),
                        interactive.unconfigured_free_text_text(lang, missing, []),
                        interactive.unconfigured_command_text(lang, missing, []),
                    )
                    for text in texts:
                        for name in missing:
                            self.assertIn(name, text)
                        self.assertNotIn(config.MODEL_KEY, text)
                        for phrase in phrases:
                            self.assertNotIn(phrase, text)

    def test_the_engine_configuration_state_comes_from_its_report(self) -> None:
        state = SettingsState()
        self.assertIs(config.configuration_state({"ok": True}), None)
        self.assertIs(config.configuration_state({"settings": "broken"}), None)
        # The engine's own configuration report answers the question directly.
        self.assertIs(
            config.configuration_state(state.state_report()), False
        )
        self.assertIs(config.configuration_state({"configured": True}), True)
        # The engine's report of the canonical model key answers it as well.
        self.assertIs(
            config.configuration_state({"settings": state.listing()}), False
        )
        state.stored[config.MODEL_KEY] = "sk-secret-value"
        listing = state.listing()
        self.assertIs(config.configuration_state({"settings": listing}), True)
        report = next(
            entry for entry in listing if entry["key"] == config.MODEL_KEY
        )
        self.assertIs(
            config.configuration_state_from_setting({"setting": report}), True
        )


class SessionCase(unittest.TestCase):
    """An interactive session against a settings-speaking stand-in engine."""

    size = (120, 40)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.engine_path = write_engine(self.home)
        self.state = SettingsState()
        self.say_error: str | None = None
        self.say_reply = "the agent answered"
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

    def _restore(self, saved) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def handle(self, request):
        if request.name == "project-for":
            request.result({"ok": True, "project": None})
            return True
        if self.state.handle(request):
            return True
        if request.name == "say":
            if (
                self.say_error is not None
                and self.state.stored.get("models.base_url")
                != "https://right.example/v1"
            ):
                request.error(
                    "model_config_error",
                    self.say_error,
                    setting="model.api_key",
                    endpoint="models.base_url",
                )
                return True
            request.result({"ok": True, "reply": self.say_reply})
            return True
        if request.name == "command":
            request.send_frame(
                {
                    "type": "output",
                    "stream": "stdout",
                    "data": json.dumps({"ok": True, "text": "the status answer"}),
                }
            )
            request.result({"exit_code": 0})
            return True
        if request.name == "tasks":
            request.result({"ok": True, "tasks": []})
            return True
        if request.name == "status":
            request.result({"ok": True, "release": {}})
            return True
        if request.name == "projects":
            request.result({"ok": True, "projects": []})
            return True
        request.result({"ok": True})
        return True

    def open(self) -> interactive.InteractiveSession:
        screen = Screen(*self.size)
        self.screen = screen
        session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            Session(self.home / "config" / "session.json"),
            screen,
            screen,
            terminal=Terminal(screen, screen, size=self.size),
            daemon=None,
        )
        session.paint()
        self.addCleanup(self.end, session)
        self.session = session
        return session

    def end(self, session=None) -> None:
        session = session if session is not None else self.session
        session.cancel_secret_prompt()
        try:
            session.join_state_reader()
        except Exception:
            pass
        try:
            session.end_requests(timeout=5.0)
        except Exception:
            pass
        session.stopped = True

    def type(self, text: str, session=None) -> None:
        session = session if session is not None else self.session
        for character in text:
            session.dispatch(Key("char", character))

    def press(self, name: str, session=None) -> None:
        session = session if session is not None else self.session
        session.dispatch(Key(name))

    def wait_idle(self, session=None) -> None:
        session = session if session is not None else self.session
        self.assertTrue(session.wait_for_idle(20), self.drawn(session))

    def send(self, text: str, session=None) -> None:
        self.type(text, session=session)
        self.press("enter", session=session)
        self.wait_idle(session=session)

    def drawn(self, session=None) -> str:
        session = session if session is not None else self.session
        lines, _cursor = session.composition.frame(
            self.size[0],
            self.size[1],
            session.composer.text(),
            interactive.PROMPT,
            session.composer.caret(),
        )
        return "\n".join(lines)

    def operations(self):
        return [request["operation"] for request in self.daemon.requests]

    def notices(self, session=None) -> str:
        session = session if session is not None else self.session
        return "\n".join(
            str(item.data.get("text") or "")
            for block in session.composition.blocks
            for item in block.items
            if item.kind == screen.NOTICE
        )


class UnconfiguredStartupTest(SessionCase):
    """Work package 1: the state shown when the session opens."""

    def test_opening_against_an_unconfigured_engine_states_it_clearly(self) -> None:
        out = io.StringIO()
        with mock.patch.dict(os.environ, dict(os.environ), clear=False):
            code = interactive.run(
                engine=Engine(str(self.engine_path)),
                store=Session(self.home / "config" / "session.json"),
                out=out,
                inp=io.StringIO(""),
            )
        text = out.getvalue()
        self.assertEqual(code, 0, text)
        self.assertIn(interactive.unconfigured_notice_text("en"), text)
        for expected in (
            "not configured",
            config.MODEL_KEY,
            "model endpoint",
            "model name",
            "optional",
            "/config",
            "/help",
            "/exit",
        ):
            self.assertIn(expected, text)
        self.assertNotIn("say", self.operations())
        self.assertNotIn("command", self.operations())

    def test_a_failing_engine_is_reported_and_never_called_unconfigured(self) -> None:
        handler = response_handler(
            {
                "project-for": {"ok": True, "project": None},
                "settings-list": {
                    "__error__": (
                        "operation_failed",
                        "the engine refused the settings report",
                    )
                },
                "tasks": {"ok": True, "tasks": []},
                "status": {"ok": True, "release": {}},
            }
        )
        self.daemon.handler = handler
        out = io.StringIO()
        code = interactive.run(
            engine=Engine(str(self.engine_path)),
            store=Session(self.home / "config" / "session.json"),
            out=out,
            inp=io.StringIO(""),
        )
        text = out.getvalue()
        self.assertEqual(code, 0, text)
        self.assertIn("the engine refused the settings report", text)
        self.assertIn("failed:", text)
        self.assertNotIn("the engine is not configured", text)

    def test_an_unreachable_engine_is_reported_and_never_unconfigured(self) -> None:
        screen = Screen(*self.size)
        session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            Session(self.home / "config" / "session.json"),
            screen,
            screen,
            terminal=Terminal(screen, screen, size=self.size),
            daemon=UnreachableDaemon(),
        )
        self.addCleanup(self.end, session)
        self.session = session
        self.assertIsNone(session.refresh_configuration())
        shown = self.drawn(session)
        self.assertIn("the daemon is unavailable", shown)
        self.assertIn("failed:", shown)
        self.assertNotIn("the engine is not configured", shown)
        self.assertIsNone(session.configured)

    def test_environment_values_never_decide_the_configuration_state(self) -> None:
        self.open()
        with mock.patch.dict(
            os.environ, {"FORGEL_API_KEY": "sk-from-the-client-environment"}
        ):
            self.send("hello")
        shown = self.drawn()
        self.assertIn(interactive.unconfigured_free_text_text("en"), shown)
        self.assertNotIn("say", self.operations())

    def test_the_engine_configuration_report_decides_the_state(self) -> None:
        reports = iter((True, False))
        listing = SettingsState()
        listing.stored[config.MODEL_KEY] = "sk-in-the-listing"
        self.daemon.handler = response_handler(
            {
                "project-for": {"ok": True, "project": None},
                "settings-state": lambda request: request.result(
                    {
                        "ok": True,
                        "configured": next(reports),
                        "missing": [],
                        "requirements": [],
                    }
                ),
                "settings-list": {"ok": True, "settings": listing.listing()},
                "say": {"ok": True, "reply": self.say_reply},
            }
        )
        session = self.open()
        self.assertIs(session.refresh_configuration(quiet=True), True)
        self.assertNotIn(
            interactive.unconfigured_notice_text("en"), self.notices(session)
        )
        self.assertIs(session.refresh_configuration(quiet=True), False)
        self.assertIn(
            interactive.unconfigured_notice_text("en", [], []),
            self.notices(session),
        )
        self.assertNotIn("no model key is set", self.notices(session))
        self.assertNotIn(config.MODEL_KEY, self.notices(session))

    def test_an_answer_without_configuration_state_is_never_unconfigured(
        self,
    ) -> None:
        self.daemon.handler = response_handler(
            {
                "project-for": {"ok": True, "project": None},
                "settings-state": {"ok": True},
                "settings-list": {"ok": True, "settings": []},
                "say": {"ok": True, "reply": self.say_reply},
            }
        )
        session = self.open()
        self.assertIsNone(session.refresh_configuration(quiet=True))
        self.assertIsNone(session.configured)
        self.assertNotIn(
            interactive.unconfigured_notice_text("en"), self.notices(session)
        )
        self.assertNotIn(config.MODEL_KEY, self.notices(session))
        self.send("hello without a state report")
        self.assertIn("say", self.operations())
        self.assertIn("the agent answered", self.drawn())

    def test_a_listing_without_a_key_report_is_not_unconfigured(self) -> None:
        entries = [
            {"key": "models.default", "value": "gpt-4o-mini", "present": True}
        ]
        self.daemon.handler = response_handler(
            {
                "project-for": {"ok": True, "project": None},
                "settings-state": {"ok": True},
                "settings-list": {"ok": True, "settings": entries},
                "say": {"ok": True, "reply": self.say_reply},
            }
        )
        session = self.open()
        self.assertIsNone(session.refresh_configuration(quiet=True))
        self.assertIsNone(session.configured)
        self.assertNotIn("the engine is not configured", self.notices(session))
        self.assertNotIn(config.MODEL_KEY, self.notices(session))
        self.send("free text still reaches the engine")
        self.assertIn("say", self.operations())

    def test_a_key_entry_without_presence_is_not_read_as_missing(self) -> None:
        entries = [{"key": config.MODEL_KEY, "description": "the model key"}]
        self.daemon.handler = response_handler(
            {
                "project-for": {"ok": True, "project": None},
                "settings-state": {"ok": True},
                "settings-list": {"ok": True, "settings": entries},
                "say": {"ok": True, "reply": self.say_reply},
            }
        )
        session = self.open()
        self.assertIsNone(session.refresh_configuration(quiet=True))
        self.assertIsNone(session.configured)
        self.assertNotIn("the engine is not configured", self.notices(session))
        self.assertNotIn(config.MODEL_KEY, self.notices(session))

    def test_a_failed_refresh_after_configured_keeps_messages_flowing(self) -> None:
        self.state.stored[config.MODEL_KEY] = "sk-present"
        responses = {"fail": False}

        def handler(request):
            if request.name == "project-for":
                request.result({"ok": True, "project": None})
                return True
            if request.name in ("settings-state", "settings-list"):
                if responses["fail"]:
                    request.error(
                        "operation_failed", "the engine refused the settings report"
                    )
                    return True
                if request.name == "settings-state":
                    request.result(self.state.state_report())
                    return True
                request.result({"ok": True, "settings": self.state.listing()})
                return True
            if request.name == "say":
                request.result({"ok": True, "reply": self.say_reply})
                return True
            request.result({"ok": True})
            return True

        self.daemon.handler = handler
        session = self.open()
        self.assertIs(session.refresh_configuration(), True)
        responses["fail"] = True
        self.send("still reaches the engine after a failed refresh")
        self.assertEqual(len([op for op in self.operations() if op == "say"]), 1)
        self.assertIn("the agent answered", self.drawn())
        self.assertIsNone(session.configured)
        self.assertNotIn(
            interactive.unconfigured_notice_text("en"), self.notices(session)
        )
        self.assertNotIn(config.MODEL_KEY, self.notices(session))

    def test_a_failed_state_report_without_a_listing_shows_the_failure(self) -> None:
        self.daemon.handler = response_handler(
            {
                "project-for": {"ok": True, "project": None},
                "settings-state": {
                    "__error__": (
                        "operation_failed",
                        "the engine refused the state report",
                    )
                },
                "settings-list": {"ok": True},
                "say": {"ok": True, "reply": self.say_reply},
            }
        )
        session = self.open()
        self.assertIsNone(session.refresh_configuration())
        shown = self.drawn(session)
        self.assertIn("the engine refused the state report", shown)
        self.assertNotIn("the engine is not configured", shown)
        self.assertNotIn(config.MODEL_KEY, shown)
        self.assertIsNone(session.configured)

    def test_a_listing_answers_when_the_engine_has_no_separate_report(self) -> None:
        listing = SettingsState()
        self.daemon.handler = response_handler(
            {
                "project-for": {"ok": True, "project": None},
                "settings-state": {"ok": True},
                "settings-list": lambda request: request.result(
                    {"ok": True, "settings": listing.listing()}
                ),
            }
        )
        session = self.open()
        self.assertIs(session.refresh_configuration(quiet=True), False)
        self.assertIn(
            interactive.unconfigured_notice_text("en"), self.notices(session)
        )
        listing.stored[config.MODEL_KEY] = "sk-set-now"
        self.assertIs(session.refresh_configuration(quiet=True), True)
        self.assertNotIn(
            interactive.unconfigured_notice_text("en"), self.notices(session)
        )


class UnconfiguredInteractionTest(SessionCase):
    """Work packages 2-4: what works, what is explained, and the transition."""

    def test_only_configuration_help_and_exit_work_on_an_unconfigured_engine(
        self,
    ) -> None:
        self.open()
        self.session.refresh_configuration()
        self.session.paint()
        self.assertIn(
            interactive.unconfigured_notice_text("en"), self.notices()
        )

        self.send("/config list")
        self.assertIn("models.default", self.drawn())
        self.assertIn("settings-list", self.operations())

        self.send("/help")
        self.assertIn(interactive.help_text("en"), self.notices())

        self.send("/status")
        blocked = self.drawn()
        self.assertIn(interactive.unconfigured_command_text("en"), blocked)
        self.assertIn("/config", blocked)
        self.assertNotIn("the status answer", blocked)
        self.assertNotIn("command", self.operations())
        self.assertFalse(self.session.leave_requested)

    def test_configuration_opens_the_panel_on_an_unconfigured_engine(self) -> None:
        self.open()
        self.type("/config")
        self.press("enter")
        self.assertTrue(
            wait_for(
                lambda: self.session.composition.task_view is not None
                and self.session.composition.task_view.get("mode") == "config"
            ),
            self.drawn(),
        )
        self.wait_idle()
        self.assertIn("model.api_key", self.drawn())
        self.assertNotIn("say", self.operations())

    def test_suggestions_stay_full_on_an_unconfigured_engine(self) -> None:
        self.open()
        self.session.refresh_configuration()
        self.type("/")
        self.assertEqual(self.session.suggest.entries(), list(slash.COMMANDS))
        self.press("down")
        self.press("up")
        self.press("escape")
        self.assertIsNone(self.session.suggest.surface())

    def test_free_text_is_explained_not_sent_and_discarded(self) -> None:
        self.open()
        self.send("please do the thing")
        shown = self.drawn()
        self.assertIn(
            interactive.unconfigured_free_text_text("en"), self.notices()
        )
        self.assertIn("not sent to the model", shown)
        self.assertIn(config.MODEL_KEY, shown)
        self.assertIn("/config", shown)
        self.assertNotIn("say", self.operations())

        self.send("another sentence")
        self.assertIn(
            interactive.unconfigured_free_text_text("en"), self.notices()
        )
        self.assertNotIn("say", self.operations())

        # Once configured, earlier discarded messages are never delivered.
        self.state.stored["model.api_key"] = "sk-external-key"
        self.send("fresh message")
        said = [
            request
            for request in self.daemon.requests
            if request["operation"] == "say"
        ]
        self.assertEqual(len(said), 1)
        message = said[0]["params"]["text"]
        self.assertEqual(message, "fresh message")
        self.assertNotIn("please do the thing", message)
        self.assertNotIn("another sentence", message)
        self.assertIn("the agent answered", self.drawn())

    def test_a_discarded_message_is_not_delivered_after_a_restart(self) -> None:
        session = self.open()
        self.send("discarded words")
        self.assertIn(
            interactive.unconfigured_free_text_text("en"), self.notices()
        )
        self.assertEqual(self.state.stored, {})
        self.end(session)
        session.stopped = True

        self.state.stored["model.api_key"] = "sk-configured-key"
        second = self.open()
        self.send("new message", session=second)
        said = [
            request
            for request in self.daemon.requests
            if request["operation"] == "say"
        ]
        self.assertEqual(len(said), 1)
        self.assertEqual(said[0]["params"]["text"], "new message")

    def test_explanations_follow_every_message_and_the_session_stays_usable(
        self,
    ) -> None:
        session = self.open()
        session.refresh_configuration()
        session.paint()
        for index in range(3):
            with self.subTest(index=index):
                self.send(f"message number {index}")
                self.assertIn(
                    interactive.unconfigured_free_text_text("en"),
                    self.notices(),
                )
        shown = self.drawn()
        self.assertEqual(self.session.composer.text(), "")
        self.assertFalse(self.session.leave_requested)
        self.assertNotIn("say", self.operations())

        # Typing, cursor movement, suggestion navigation and Enter keep working.
        self.type("abc")
        self.press("left")
        self.press("right")
        self.press("backspace")
        self.assertEqual(self.session.composer.text(), "ab")
        with self.session.input_lock:
            self.session.composer.clear()
        self.type("/st")
        self.assertEqual(self.session.suggest.entries(), ["status"])
        self.press("escape")
        with self.session.input_lock:
            self.session.composer.clear()
        self.type("after moving")
        self.press("enter")
        self.wait_idle()
        self.assertIn(
            interactive.unconfigured_free_text_text("en"), self.notices()
        )

    def test_session_ending_words_and_end_of_input_leave_without_asking(self) -> None:
        self.open()
        self.session.refresh_configuration()
        before = len(self.daemon.requests)
        self.type("quit")
        self.press("enter")
        self.assertTrue(self.session.leave_requested)
        self.assertEqual(len(self.daemon.requests), before)
        self.assertEqual(self.session.queued, [])

        out = io.StringIO()
        self.daemon.requests.clear()
        code = interactive.run(
            engine=Engine(str(self.engine_path)),
            store=Session(self.home / "config" / "session.json"),
            out=out,
            inp=io.StringIO(""),
        )
        self.assertEqual(code, 0, out.getvalue())
        self.assertNotIn("say", self.operations())
        self.assertNotIn("command", self.operations())

    def test_setting_a_valid_key_ends_the_state_in_the_same_session(self) -> None:
        session = self.open()
        session.refresh_configuration()
        session.paint()
        self.assertIn(
            interactive.unconfigured_notice_text("en"), self.notices()
        )
        self.send("before configuring")

        secret = "sk-very-secret-new-key"
        self.type("/config set model.api_key")
        self.press("enter")
        self.assertTrue(
            wait_for(lambda: session.secret_prompt is not None),
            self.drawn(),
        )
        for character in secret:
            session.dispatch(Key("char", character))
        self.press("enter")
        self.wait_idle()
        self.assertEqual(self.state.stored["model.api_key"], secret)
        shown = self.drawn()
        self.assertNotIn(
            interactive.unconfigured_notice_text("en"), self.notices()
        )
        self.assertNotIn(
            "Available commands: /config, /help, /exit.", self.notices()
        )
        self.assertNotIn(secret, shown)
        self.assertNotIn(secret, "\n".join(session.composer.history))

        self.send("hello configured engine")
        self.assertIn("the agent answered", self.drawn())
        self.send("/status")
        self.assertIn("the status answer", self.drawn())
        self.assertIn("command", self.operations())

    def test_a_key_set_elsewhere_is_noticed_on_the_next_input(self) -> None:
        session = self.open()
        session.refresh_configuration()
        session.paint()
        self.send("unconfigured message")
        self.assertNotIn("say", self.operations())

        self.state.stored["model.api_key"] = "sk-set-elsewhere"
        self.send("hello now")
        said = [
            request
            for request in self.daemon.requests
            if request["operation"] == "say"
        ]
        self.assertEqual(len(said), 1)
        self.assertIn("the agent answered", self.drawn())
        self.assertNotIn(
            interactive.unconfigured_notice_text("en"), self.notices()
        )

    def test_removing_the_key_brings_the_unconfigured_state_back(self) -> None:
        self.state.stored["model.api_key"] = "sk-present"
        session = self.open()
        self.send("first message")
        self.assertEqual(
            len([op for op in self.operations() if op == "say"]), 1
        )

        del self.state.stored["model.api_key"]
        self.send("second message")
        self.assertEqual(
            len([op for op in self.operations() if op == "say"]), 1
        )
        notices = self.notices()
        self.assertIn(interactive.unconfigured_notice_text("en"), notices)
        self.assertIn(interactive.unconfigured_free_text_text("en"), notices)

        self.state.stored["model.api_key"] = "sk-present-again"
        self.send("third message")
        self.assertEqual(
            len([op for op in self.operations() if op == "say"]), 2
        )
        self.assertIn("the agent answered", self.drawn())

    def test_unconfigured_explanations_follow_the_session_language(self) -> None:
        session = self.open()
        self.send("bonjour, pouvez-vous m'aider ?")
        shown = self.drawn()
        self.assertIn("le moteur n'est pas configuré", shown)
        self.assertIn("pas été envoyé au modèle", shown)
        self.assertNotIn("the engine is not configured", shown)
        self.assertNotIn("was not sent to the model", shown)
        self.assertNotIn("say", self.operations())


class ReportedMissingSettingTest(SessionCase):
    """A key present with a missing or unusable endpoint or model name."""

    def test_an_unusable_endpoint_is_shown_as_the_engine_reported_it(self) -> None:
        self.state.stored[config.MODEL_KEY] = "sk-present"
        self.state.stored["models.base_url"] = ""
        report = self.state.state_report()
        self.assertFalse(report["configured"])
        self.assertEqual(report["missing"], ["models.base_url"])
        self.assertTrue(report["requirements"])
        explanation = next(
            entry["text"]
            for entry in report["requirements"]
            if entry["key"] == "models.base_url"
        )

        session = self.open()
        session.refresh_configuration()
        session.paint()
        shown = self.drawn()
        self.assertIn("models.base_url", shown)
        self.assertIn(explanation, self.notices())
        self.assertNotIn("no model key is set", shown)
        self.assertIn(
            interactive.unconfigured_notice_text(
                "en", report["missing"], [explanation]
            ),
            self.notices(),
        )

        self.send("please answer")
        self.assertNotIn("say", self.operations())
        self.assertIn(
            interactive.unconfigured_free_text_text(
                "en", report["missing"], [explanation]
            ),
            self.notices(),
        )
        self.send("/status")
        self.assertNotIn("command", self.operations())
        self.assertIn(
            interactive.unconfigured_command_text(
                "en", report["missing"], [explanation]
            ),
            self.notices(),
        )
        self.assertNotIn("no model key is set", self.notices())

        # Correcting the reported setting through /config ends the state.
        self.send("/config set models.base_url https://right.example/v1")
        self.assertNotIn(
            interactive.unconfigured_notice_text("en"), self.notices()
        )
        self.assertFalse(session.unconfigured_active)
        self.send("now it reaches the model")
        self.assertEqual(len([op for op in self.operations() if op == "say"]), 1)
        self.assertIn("the agent answered", self.drawn())

    def test_an_unusable_model_name_keeps_its_report(self) -> None:
        self.state.stored[config.MODEL_KEY] = "sk-present"
        self.state.stored["models.default"] = "   "
        report = self.state.state_report()
        self.assertFalse(report["configured"])
        self.assertEqual(report["missing"], ["models.default"])
        explanation = next(
            entry["text"]
            for entry in report["requirements"]
            if entry["key"] == "models.default"
        )
        session = self.open()
        session.refresh_configuration()
        session.paint()
        self.assertIn("models.default", self.notices())
        self.assertIn(explanation, self.notices())
        self.assertNotIn("no model key is set", self.drawn())
        self.send("hello")
        self.assertNotIn("say", self.operations())

    def test_the_engine_report_decides_which_settings_are_named(self) -> None:
        self.daemon.handler = response_handler(
            {
                "project-for": {"ok": True, "project": None},
                "settings-state": {
                    "ok": True,
                    "configured": False,
                    "missing": ["models.base_url", "models.default"],
                    "requirements": [
                        "the engine needs a model endpoint and a model name"
                    ],
                },
                "settings-list": {"ok": True, "settings": []},
            }
        )
        session = self.open()
        session.refresh_configuration()
        session.paint()
        notices = self.notices()
        self.assertIn("models.base_url", notices)
        self.assertIn("models.default", notices)
        self.assertIn("the engine needs a model endpoint and a model name", notices)
        self.assertNotIn("model.api_key", notices)
        self.assertIn(
            interactive.unconfigured_notice_text(
                "en",
                ["models.base_url", "models.default"],
                ["the engine needs a model endpoint and a model name"],
            ),
            notices,
        )

    def test_fresh_report_names_only_the_model_key_in_every_message(self) -> None:
        session = self.open()
        session.refresh_configuration()
        session.paint()
        self.assertEqual(session.configuration_missing, (config.MODEL_KEY,))
        for check in ("notice", "free", "command"):
            if check != "notice":
                self.send("please answer" if check == "free" else "/status")
            notices = self.notices()
            with self.subTest(message=check):
                self.assertIn(config.MODEL_KEY, notices)
                self.assertNotIn("models.base_url", notices)
                self.assertNotIn("models.default", notices)
        self.assertNotIn("say", self.operations())
        self.assertNotIn("command", self.operations())

    def test_a_mixed_report_names_only_the_unsatisfied_settings(self) -> None:
        self.daemon.handler = response_handler(
            {
                "project-for": {"ok": True, "project": None},
                "settings-state": {
                    "ok": True,
                    "configured": False,
                    "missing": [config.MODEL_KEY],
                    "requirements": [
                        {
                            "key": config.MODEL_KEY,
                            "satisfied": False,
                            "text": "the engine needs the model key",
                        },
                        {"key": "models.base_url", "satisfied": True},
                        {"key": "models.default", "satisfied": True},
                    ],
                },
                "settings-list": {"ok": True, "settings": []},
            }
        )
        session = self.open()
        session.refresh_configuration()
        session.paint()
        expected = interactive.unconfigured_notice_text(
            "en", [config.MODEL_KEY], ["the engine needs the model key"]
        )
        self.assertIn(expected, self.notices())
        self.assertNotIn("models.base_url", self.notices())
        self.assertNotIn("models.default", self.notices())

        self.send("please answer")
        self.assertNotIn("say", self.operations())
        self.assertIn(
            interactive.unconfigured_free_text_text(
                "en", [config.MODEL_KEY], ["the engine needs the model key"]
            ),
            self.notices(),
        )
        self.assertNotIn("models.base_url", self.notices())
        self.assertNotIn("models.default", self.notices())

        self.send("/status")
        self.assertNotIn("command", self.operations())
        self.assertIn(
            interactive.unconfigured_command_text(
                "en", [config.MODEL_KEY], ["the engine needs the model key"]
            ),
            self.notices(),
        )
        self.assertNotIn("models.base_url", self.notices())
        self.assertNotIn("models.default", self.notices())

    def test_a_report_with_no_missing_setting_names_no_setting(self) -> None:
        self.daemon.handler = response_handler(
            {
                "project-for": {"ok": True, "project": None},
                "settings-state": {
                    "ok": True,
                    "configured": False,
                    "missing": [],
                    "requirements": [
                        {"key": key, "satisfied": True}
                        for key in REQUIRED_SETTINGS
                    ],
                },
                "settings-list": {"ok": True, "settings": []},
            }
        )
        session = self.open()
        session.refresh_configuration()
        session.paint()
        for message in ("notice", "free", "command"):
            if message != "notice":
                self.send("please answer" if message == "free" else "/status")
            notices = self.notices()
            with self.subTest(message=message):
                for name in REQUIRED_SETTINGS:
                    self.assertNotIn(name, notices)
        self.assertNotIn("say", self.operations())
        self.assertNotIn("command", self.operations())


class BrokenPairTest(SessionCase):
    """Work package 5: the engine's key and endpoint explanation."""

    def test_a_broken_key_and_endpoint_pair_is_shown_as_the_engine_said(self) -> None:
        self.state.stored["model.api_key"] = "sk-present"
        self.state.stored["models.base_url"] = "https://wrong.example/v1"
        self.say_error = BROKEN_PAIR
        session = self.open()
        self.send("please answer")
        shown = self.drawn()
        self.assertIn("key and endpoint pair does not work", shown)
        self.assertIn("specified incorrectly", shown)
        self.assertIn(BROKEN_PAIR, self.notices())
        self.assertNotIn("the engine is not configured", shown)
        self.assertTrue(
            any(op == "say" for op in self.operations()), self.operations()
        )

        # The normal command surface stays in place.
        self.send("/status")
        self.assertIn("command", self.operations())
        self.assertIn("the status answer", self.drawn())

        # After the pair is corrected the next message reaches the model.
        self.send("/config set models.base_url https://right.example/v1")
        self.assertEqual(
            self.state.stored["models.base_url"], "https://right.example/v1"
        )
        self.send("send it again")
        self.assertIn("the agent answered", self.drawn())

        # The explanation was never presented as the unconfigured state.
        self.assertNotIn(
            interactive.unconfigured_notice_text("en"), self.notices()
        )

    def test_the_explanation_with_the_address_in_use_survives_display(self) -> None:
        explanation = (
            "the model key and endpoint pair does not work: one of the two "
            "(model.api_key or models.base_url) is specified incorrectly; "
            "the address in use is http://127.0.0.1:4567/v1"
        )
        self.state.stored[config.MODEL_KEY] = "sk-present"
        self.state.stored["models.base_url"] = "http://127.0.0.1:4567/v1"
        self.say_error = explanation
        session = self.open()
        self.send("please answer")
        shown = self.drawn()
        joined = "".join(shown.splitlines())
        self.assertIn(explanation, self.notices())
        self.assertIn(config.MODEL_KEY, joined)
        self.assertIn("models.base_url", joined)
        self.assertIn("http://127.0.0.1:4567/v1", joined)
        self.assertNotIn("the engine is not configured", shown)

    def test_no_part_of_the_key_appears_after_the_explanation(self) -> None:
        secret = "sk-broken-pair-secret-42"
        self.state.stored["models.base_url"] = "https://wrong.example/v1"
        self.say_error = BROKEN_PAIR
        session = self.open()
        self.type("/config set model.api_key")
        self.press("enter")
        self.assertTrue(
            wait_for(lambda: session.secret_prompt is not None), self.drawn()
        )
        for character in secret:
            session.dispatch(Key("char", character))
        self.press("enter")
        self.wait_idle()
        self.assertEqual(self.state.stored[config.MODEL_KEY], secret)
        self.send("please answer")
        self.assertIn(BROKEN_PAIR, self.notices())
        self.assertIn(
            "models.base_url", "".join(self.drawn().splitlines())
        )
        path = session.transcript.path
        kept = path.read_text(encoding="utf-8") if path.exists() else ""
        history = "\n".join(session.composer.history)
        for text in (self.drawn(), self.notices(), kept, history):
            self.assertNotIn(secret, text)
        # The session stays usable after the explanation.
        self.send("/status")
        self.assertIn("the status answer", self.drawn())

    def test_setting_names_and_address_stay_visible_in_any_wording(self) -> None:
        explanation = (
            "the model key and endpoint pair does not work: one of the two is "
            "specified incorrectly; model key: model.api_key; model address: "
            "models.base_url; address in use: http://127.0.0.1:4567/v1"
        )
        self.state.stored[config.MODEL_KEY] = "sk-present"
        self.state.stored["models.base_url"] = "http://127.0.0.1:4567/v1"
        self.say_error = explanation
        session = self.open()
        self.send("please answer")
        shown = "".join(self.drawn().splitlines())
        self.assertIn(explanation, self.notices())
        self.assertIn(config.MODEL_KEY, shown)
        self.assertIn("models.base_url", shown)
        self.assertIn("http://127.0.0.1:4567/v1", shown)
        self.assertNotIn("the engine is not configured", shown)

        # A value that names a secret is still masked while the places stay.
        self.say_error = (
            "the model call failed: password: hunter2 is not accepted by "
            "models.base_url at http://127.0.0.1:4567/v1"
        )
        self.send("please answer again")
        notices = self.notices()
        self.assertNotIn("hunter2", notices)
        self.assertIn(interactive.REDACTED, notices)
        self.assertIn("models.base_url", notices)
        self.assertIn("http://127.0.0.1:4567/v1", notices)

    def test_any_other_model_failure_keeps_the_engine_wording(self) -> None:
        failure = "the model call failed: the provider returned an unexpected answer"
        self.state.stored[config.MODEL_KEY] = "sk-present"
        self.state.stored["models.base_url"] = "https://wrong.example/v1"
        self.say_error = failure
        session = self.open()
        self.send("please answer")
        self.assertIn(failure, self.notices())
        self.assertNotIn("the engine is not configured", self.drawn())
        self.send("/status")
        self.assertIn("the status answer", self.drawn())

        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            with mock.patch("sys.stdin", io.StringIO("")):
                code = cli_main(["say", "hello", "--json"])
        self.assertNotEqual(code, 0)
        self.assertIn(failure, stderr.getvalue())
        self.assertNotIn("the engine is not configured", stderr.getvalue())

    def test_the_non_interactive_surface_carries_the_same_explanation(self) -> None:
        self.state.stored["model.api_key"] = "sk-present"
        self.state.stored["models.base_url"] = "https://wrong.example/v1"
        self.say_error = BROKEN_PAIR
        stdout, stderr = io.StringIO(), io.StringIO()
        env = dict(os.environ)
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            with mock.patch("sys.stdin", io.StringIO("")):
                code = cli_main(["say", "hello", "--json"])
        self.assertNotEqual(code, 0)
        self.assertIn("key and endpoint pair does not work", stderr.getvalue())
        self.assertIn("specified incorrectly", stderr.getvalue())
        self.assertIn("model.api_key", stderr.getvalue())
        self.assertIn("models.base_url", stderr.getvalue())
        self.assertNotIn("the engine is not configured", stderr.getvalue())
        self.assertEqual(dict(os.environ), env)


class RemoteUnconfiguredTest(unittest.TestCase):
    """Work package 6: the same behaviour against a remote engine."""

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
        self.say_error: str | None = None

        def handler(request):
            if request.name == "project-for":
                request.result({"ok": True, "project": None})
                return True
            if self.state.handle(request):
                return True
            if request.name == "say":
                if self.say_error is not None:
                    request.error(
                        "model_config_error",
                        self.say_error,
                        setting="model.api_key",
                        endpoint="models.base_url",
                    )
                    return True
                request.result({"ok": True, "reply": "remote answer"})
                return True
            if request.name == "tasks":
                request.result({"ok": True, "tasks": []})
                return True
            if request.name == "status":
                request.result({"ok": True, "release": {}})
                return True
            if request.name == "projects":
                request.result({"ok": True, "projects": []})
                return True
            request.result({"ok": True})
            return True

        self.server = self.helpers.start_remote(
            self, self.home / "remote", handler=handler
        )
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

    def _restore(self, saved) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def open(self) -> interactive.InteractiveSession:
        saved = dict(os.environ)
        self.addCleanup(self._restore, saved)
        os.environ.clear()
        os.environ.update(self.env)
        screen = Screen()
        session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            Session(self.home / "client" / "session.json"),
            screen,
            screen,
            terminal=Terminal(screen, screen, size=(120, 40)),
            daemon=Daemon(
                Engine(str(self.engine_path)), self.address, self.token
            ),
        )
        session.paint()
        self.addCleanup(self.helpers.close_session, session)
        self.session = session
        self.screen = screen
        return session

    def type(self, text: str) -> None:
        for character in text:
            self.session.dispatch(Key("char", character))

    def press(self, name: str) -> None:
        self.session.dispatch(Key(name))

    def send(self, text: str) -> None:
        self.type(text)
        self.press("enter")
        self.assertTrue(self.session.wait_for_idle(20), self.drawn())

    def drawn(self) -> str:
        lines, _cursor = self.session.composition.frame(
            120, 40, self.session.composer.text(), interactive.PROMPT, 0
        )
        return "\n".join(lines)

    def notices(self) -> str:
        return "\n".join(
            str(item.data.get("text") or "")
            for block in self.session.composition.blocks
            for item in block.items
            if item.kind == screen.NOTICE
        )

    def test_remote_engine_shows_the_same_unconfigured_behaviour(self) -> None:
        session = self.open()
        self.send("remote free text")
        notices = self.notices()
        self.assertIn(interactive.unconfigured_notice_text("en"), notices)
        self.assertIn(interactive.unconfigured_free_text_text("en"), notices)
        operations = [request["operation"] for request in self.server.requests]
        self.assertNotIn("say", operations)

        self.state.stored["model.api_key"] = "sk-remote-key"
        self.send("now configured")
        self.assertIn("remote answer", self.drawn())
        operations = [request["operation"] for request in self.server.requests]
        self.assertIn("say", operations)
        self.assertIn("settings-state", operations)

    def test_remote_engine_shows_the_same_broken_pair_explanation(self) -> None:
        self.state.stored["model.api_key"] = "sk-remote-key"
        self.state.stored["models.base_url"] = "https://wrong.example/v1"
        self.say_error = BROKEN_PAIR
        session = self.open()
        self.send("please answer")
        shown = self.drawn()
        self.assertIn("key and endpoint pair does not work", shown)
        self.assertIn("specified incorrectly", shown)
        self.assertIn(BROKEN_PAIR, self.notices())
        self.assertNotIn("the engine is not configured", shown)

    def test_remote_non_interactive_say_carries_the_same_explanation(self) -> None:
        self.state.stored["model.api_key"] = "sk-remote-key"
        self.state.stored["models.base_url"] = "https://wrong.example/v1"
        self.say_error = BROKEN_PAIR
        saved = dict(os.environ)
        self.addCleanup(self._restore, saved)
        os.environ.clear()
        os.environ.update(self.env)
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            with mock.patch("sys.stdin", io.StringIO("")):
                code = cli_main(
                    [
                        "say",
                        "hello",
                        "--json",
                        "--remote",
                        self.address,
                        "--token",
                        self.token,
                    ]
                )
        self.assertNotEqual(code, 0)
        self.assertIn("key and endpoint pair does not work", stderr.getvalue())
        self.assertIn("specified incorrectly", stderr.getvalue())
        self.assertIn(BROKEN_PAIR, stderr.getvalue())
        self.assertNotIn("the engine is not configured", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
