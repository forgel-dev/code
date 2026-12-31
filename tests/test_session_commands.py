"""The session's help and exit commands, and the listing the help command shows."""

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

from forgel_code import commands, config, interactive, screen, slash  # noqa: E402
from forgel_code.engine import Engine, EngineError  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from forgel_code.terminal import Terminal  # noqa: E402
from tests.display import Display  # noqa: E402
from tests.fake_daemon import start_daemon  # noqa: E402

STUB_ENGINE = textwrap.dedent(
    """\
    import json
    import os
    import sys

    argv = sys.argv[1:]
    log = os.environ.get("COMMAND_STUB_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv) + "\\n")

    if argv[:1] == ["version"]:
        value = "0.10.0"
        sys.stdout.write(json.dumps({"ok": True, "kind": "version",
                                     "text": value, "version": value}) + "\\n")
        sys.stdout.flush()
        raise SystemExit(0)
    sys.stdout.write(json.dumps({"ok": True}) + "\\n")
    """
)


def message(key: str, lang: str = "en") -> str:
    return interactive.MESSAGES[key][lang]


def wait_for(predicate, timeout: float = 20.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class Screen(io.StringIO):
    """Output that is a terminal: what is written is drawn on its display."""

    def __init__(self, columns: int = 200, lines: int = 50) -> None:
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
    """A daemon target that is not reachable and records every attempted call."""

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


class ListingTest(unittest.TestCase):
    """The listing names every offered command with its syntax and description."""

    def test_the_listing_names_every_command_and_no_other(self) -> None:
        for lang in ("en", "ru", "fr", "es"):
            with self.subTest(lang=lang):
                listing = interactive.help_text(lang)
                self.assertIn(message("help_title", lang), listing)
                self.assertIn(interactive._message("config_usage", lang), listing)
                self.assertIn("/help", listing)
                self.assertIn("/exit", listing)
                for name in commands.FORWARDED:
                    self.assertIn("/" + name, listing)
                    self.assertIn(message("help_command_" + name, lang), listing)
                for word in interactive.LEAVE_WORDS:
                    self.assertIn(word, listing)
                self.assertIn(message("help_leave_words", lang), listing)
                self.assertNotIn("/say", listing)
                self.assertNotIn("/accept", listing)
                self.assertNotIn("/rework", listing)

    def test_every_entry_carries_a_syntax_and_a_description(self) -> None:
        lines = interactive.help_lines("en")
        self.assertEqual(lines[0], message("help_title", "en"))
        entries = lines[1:]
        self.assertEqual(len(entries), 3 + len(commands.FORWARDED) + 1)
        for line in entries:
            with self.subTest(line=line):
                syntax, separator, description = line.strip().partition(" — ")
                self.assertTrue(syntax, line)
                self.assertEqual(separator, " — ", line)
                self.assertTrue(description.strip(), line)

    def test_every_listed_command_is_one_the_session_carries_out(self) -> None:
        self.assertTrue(config.is_command("/config"))
        self.assertEqual(config.parse_command("/config")["action"], "panel")
        self.assertEqual(config.parse_command("/config list")["action"], "list")
        self.assertTrue(config.is_command("/config set models.default gpt-4o"))
        self.assertTrue(interactive.is_help_command("/help"))
        self.assertTrue(interactive.is_exit_command("/exit"))
        for name in commands.FORWARDED:
            with self.subTest(command=name):
                self.assertEqual(commands.forward(name)[0], name)
        for word in interactive.LEAVE_WORDS:
            with self.subTest(word=word):
                self.assertEqual(interactive.resolve(word)["kind"], "leave")

    def test_the_listed_syntax_matches_how_each_command_is_invoked(self) -> None:
        entries = [
            line.strip().partition(" — ")[0]
            for line in interactive.help_lines("en")[1:]
        ]
        self.assertEqual(entries[0], interactive._message("config_usage", "en"))
        self.assertEqual(entries[1], "/help")
        self.assertEqual(entries[2], "/exit")
        self.assertEqual(
            entries[3 : 3 + len(commands.FORWARDED)],
            ["/" + name for name in commands.FORWARDED],
        )
        self.assertEqual(
            entries[3 + len(commands.FORWARDED) :],
            [", ".join(sorted(interactive.LEAVE_WORDS))],
        )
        self.assertEqual(list(commands.FORWARDED), list(slash.COMMANDS))

    def test_the_listing_follows_the_session_language(self) -> None:
        english = interactive.help_text("en")
        for lang in ("ru", "fr", "es"):
            with self.subTest(lang=lang):
                listing = interactive.help_text(lang)
                self.assertNotEqual(listing, english)
                self.assertIn(message("help_title", lang), listing)
                self.assertNotIn(message("help_title", "en"), listing)


class SessionCommandCase(unittest.TestCase):
    size = (200, 50)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.engine_path = self._write_engine()
        self.engine_log = self.home / "argv.log"
        self.refuse = False
        self.unconfigured = False
        self.say_entered = threading.Event()
        self.say_release = threading.Event()
        saved = dict(os.environ)
        self.addCleanup(self._restore, saved)
        os.environ.clear()
        self.daemon = start_daemon(
            self, self.home / "engine-home", handler=self.handle
        )
        os.environ.update(
            {
                "NO_COLOR": "1",
                "FORGEL_HOME": str(self.daemon.home),
                "FORGEL_CODE_HOME": str(self.home / "config"),
                "FORGEL_CODE_NO_DAEMON": "1",
                "FORGEL_ENGINE": str(self.engine_path),
                "COMMAND_STUB_LOG": str(self.engine_log),
            }
        )
        self.daemon.env = dict(os.environ)

    def _write_engine(self) -> Path:
        script = self.home / "engine_stub.py"
        script.write_text(STUB_ENGINE, encoding="utf-8")
        launcher = self.home / "bin" / "forgel"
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

    def _restore(self, saved) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def handle(self, request):
        if self.refuse:
            request.error("operation_failed", "the engine refused the request")
            return True
        if request.name == "say":
            self.say_entered.set()
            self.say_release.wait(5)
            request.result({"ok": True, "reply": "the answer"})
            return True
        if request.name == "command":
            request.send_frame(
                {
                    "type": "output",
                    "stream": "stdout",
                    "data": json.dumps(
                        {"ok": True, "text": "the status answer"}
                    ),
                }
            )
            request.result({"exit_code": 0})
            return True
        if request.name == "project-for":
            request.result({"ok": True, "project": None})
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
        if request.name == "settings-list":
            entries = []
            if not self.unconfigured:
                entries.append(
                    {
                        "key": "models.api_key",
                        "value": "********",
                        "source": "stored",
                        "type": "string",
                        "scope": "secret",
                        "secret": True,
                        "restart_required": False,
                        "description": "the model key",
                    }
                )
            request.result({"ok": True, "settings": entries})
            return True
        request.result({"ok": True})
        return True

    def open(self, daemon=None) -> interactive.InteractiveSession:
        self.screen = Screen(*self.size)
        self.session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            Session(self.home / "config" / "session.json"),
            self.screen,
            self.screen,
            terminal=Terminal(self.screen, self.screen, size=self.size),
            daemon=daemon,
        )
        session = self.session
        self.addCleanup(lambda: self.end(session))
        self.session.paint()
        return session

    def end(self, session=None) -> None:
        session = session if session is not None else self.session
        self.say_release.set()
        session.join_state_reader()
        session.end_requests(timeout=5.0)
        session.stopped = True

    def type(self, text: str) -> None:
        for character in text:
            self.session.dispatch(Key("char", character))

    def press(self, name: str) -> None:
        self.session.dispatch(Key(name))

    def wait_idle(self) -> None:
        self.assertTrue(self.session.wait_for_idle(20), self.drawn())

    def send(self, text: str) -> None:
        self.type(text)
        self.press("enter")
        self.wait_idle()

    def drawn(self) -> str:
        lines, _cursor = self.session.composition.frame(
            self.size[0],
            self.size[1],
            self.session.composer.text(),
            interactive.PROMPT,
            self.session.composer.caret(),
        )
        return "\n".join(lines)

    def notices(self) -> str:
        texts = [
            str(item.data.get("text") or "")
            for block in self.session.composition.blocks
            for item in block.items
            if item.kind == screen.NOTICE
        ]
        return "\n".join(texts)

    def engine_calls(self):
        if not self.engine_log.exists():
            return []
        return [
            json.loads(line)
            for line in self.engine_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]


class HelpCommandTest(SessionCommandCase):
    """Work package 1: the help command and its listing."""

    def test_help_writes_the_listing_into_the_session_output(self) -> None:
        self.open()
        self.send("/help")

        expected = interactive.help_text("en")
        self.assertIn(expected, self.notices())
        shown = self.drawn()
        self.assertIn(message("help_title"), shown)
        self.assertIn("/config", shown)
        self.assertIn("/help", shown)
        self.assertIn("/exit", shown)
        for name in commands.FORWARDED:
            self.assertIn("/" + name, shown)
        self.assertEqual(self.session.composer.text(), "")
        self.assertEqual(self.daemon.requests, [])
        self.assertEqual(self.engine_calls(), [])

    def test_help_ignores_surrounding_whitespace(self) -> None:
        self.open()
        self.send("  /help  ")

        self.assertIn(interactive.help_text("en"), self.notices())
        self.assertEqual(self.daemon.requests, [])
        self.assertEqual(self.engine_calls(), [])

    def test_help_asks_nothing_of_the_engine_in_every_state(self) -> None:
        expected = interactive.help_text("en")
        for state in ("configured", "unconfigured", "refusing", "unreachable"):
            with self.subTest(state=state):
                self.refuse = state == "refusing"
                self.unconfigured = state == "unconfigured"
                self.say_release.clear()
                self.say_entered.clear()
                self.engine_log.unlink(missing_ok=True)
                broken = None
                if state == "unreachable":
                    broken = UnreachableDaemon()
                    session = self.open(daemon=broken)
                    session.engine_ready = False
                else:
                    self.open()
                requests_before = len(self.daemon.requests)
                self.send("/help")

                self.assertIn(expected, self.notices())
                self.assertEqual(len(self.daemon.requests), requests_before)
                if broken is not None:
                    self.assertEqual(broken.calls, [])
                self.assertEqual(self.engine_calls(), [])

    def test_the_listing_speaks_the_language_of_the_session(self) -> None:
        self.open()
        self.session.lang = "ru"
        self.session.next_lang = "ru"
        self.session._set_language()
        self.send("/help")

        self.assertIn(interactive.help_text("ru"), self.notices())
        self.assertNotIn(interactive.help_text("en"), self.notices())
        self.assertEqual(self.session.lang, "ru")


class ExitCommandTest(SessionCommandCase):
    """Work package 2: the exit command and the session-ending words."""

    def test_exit_ends_the_session_and_sends_nothing(self) -> None:
        session = self.open()
        self.type("/exit")
        self.press("enter")

        self.assertTrue(session.leave_requested)
        self.assertEqual(session.composer.text(), "")
        self.assertEqual(self.daemon.requests, [])
        self.assertEqual(self.engine_calls(), [])

    def test_exit_ignores_surrounding_whitespace(self) -> None:
        session = self.open()
        self.type("  /exit  ")
        self.press("enter")

        self.assertTrue(session.leave_requested)
        self.assertEqual(self.daemon.requests, [])
        self.assertEqual(self.engine_calls(), [])

    def test_exit_ends_the_session_while_a_request_is_in_flight(self) -> None:
        session = self.open()
        self.type("hello")
        self.press("enter")
        self.assertTrue(self.say_entered.wait(10), self.drawn())
        before = [dict(request) for request in self.daemon.requests]

        self.type("/exit")
        self.press("enter")

        self.assertTrue(session.leave_requested)
        self.assertEqual(self.daemon.requests, before)
        self.assertNotIn(
            "command", [request["operation"] for request in self.daemon.requests]
        )
        self.say_release.set()
        self.assertTrue(wait_for(lambda: not session.active or session.stopped))

    def test_exit_asks_nothing_of_the_engine_in_every_state(self) -> None:
        for state in ("configured", "unconfigured", "refusing", "unreachable"):
            with self.subTest(state=state):
                self.refuse = state == "refusing"
                self.unconfigured = state == "unconfigured"
                self.engine_log.unlink(missing_ok=True)
                broken = None
                if state == "unreachable":
                    broken = UnreachableDaemon()
                    session = self.open(daemon=broken)
                    session.engine_ready = False
                else:
                    session = self.open()
                requests_before = len(self.daemon.requests)
                self.type("/exit")
                self.press("enter")

                self.assertTrue(session.leave_requested)
                self.assertEqual(len(self.daemon.requests), requests_before)
                if broken is not None:
                    self.assertEqual(broken.calls, [])
                self.assertEqual(self.engine_calls(), [])

    def test_every_session_ending_word_still_ends_the_session(self) -> None:
        session = self.open()
        for word in sorted(interactive.LEAVE_WORDS):
            with self.subTest(word=word):
                session.leave_requested = False
                session.queued.clear()
                self.assertEqual(session.accept(word), "leave")
                self.assertTrue(session.leave_requested)
                self.assertEqual(session.queued, [])
        self.assertEqual(self.daemon.requests, [])
        self.assertEqual(self.engine_calls(), [])


class CommandEntryTest(SessionCommandCase):
    """Work package 4: the suggestions and command entry keep working."""

    def test_the_suggestions_and_a_forwarded_command_are_unchanged(self) -> None:
        session = self.open()
        self.type("/")
        self.assertEqual(session.suggest.entries(), list(slash.COMMANDS))
        self.type("st")
        self.assertEqual(session.suggest.entries(), ["status"])
        self.press("enter")

        self.assertTrue(
            wait_for(
                lambda: any(
                    request["operation"] == "command"
                    for request in self.daemon.requests
                )
            ),
            self.drawn(),
        )
        self.wait_idle()
        forwarded = [
            request
            for request in self.daemon.requests
            if request["operation"] == "command"
        ]
        self.assertEqual(forwarded[-1]["params"]["argv"], commands.forward("status"))
        self.assertIn("the status answer", self.drawn())

    def test_help_and_exit_leave_the_offered_command_list_alone(self) -> None:
        session = self.open()
        self.type("/")
        entries = session.suggest.entries()
        self.assertEqual(entries, list(slash.COMMANDS))
        self.assertNotIn("help", entries)
        self.assertNotIn("exit", entries)
        self.assertNotIn("say", entries)
