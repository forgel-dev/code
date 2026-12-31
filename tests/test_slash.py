"""The engine's commands offered after a slash, and what the keys do with them.

A slash that opens a message shows the engine's commands the client forwards,
every further character narrows the list, the arrows walk it and Enter runs the
highlighted command in the engine. Typing the whole command by hand does the
same, the arrows and Enter keep their ordinary meaning wherever no list is open,
and the free-text entry point is never offered.
"""

from __future__ import annotations

import io
import json
import os
import shlex
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import commands, interactive, screen, slash  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from forgel_code.terminal import Terminal  # noqa: E402
from tests.display import Display  # noqa: E402
from tests.fake_daemon import start_daemon  # noqa: E402

STUB = Path(__file__).resolve().parent / "stub_engine.py"

# A command set the list offers, read from the one forwarding table so the test
# never states a set of its own.
OFFERED = list(slash.COMMANDS)


def message(key: str, lang: str = "en") -> str:
    """One of the session's own sentences, as it writes it."""
    return interactive.MESSAGES[key][lang]


def wait_for(predicate, timeout: float = 20.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class OfferedCommandsTest(unittest.TestCase):
    """Work package 1: which commands the list offers, and how it narrows."""

    def test_every_offered_command_is_one_the_client_forwards(self) -> None:
        self.assertTrue(OFFERED)
        for name in OFFERED:
            with self.subTest(command=name):
                self.assertIn(name, commands.FORWARDED)
                self.assertEqual(commands.forward(name)[0], name)

    def test_the_free_text_entry_point_is_not_offered(self) -> None:
        self.assertNotIn("say", OFFERED)

    def test_no_acceptance_command_is_offered(self) -> None:
        self.assertNotIn("accept", OFFERED)
        state = slash.Suggestions()

        state.follow("/")
        self.assertNotIn("accept", state.entries())

        state.follow("/accept")
        self.assertTrue(state.opened())
        self.assertEqual(state.entries(), [])
        self.assertIsNone(state.highlighted())

    def test_the_order_is_stable_and_alphabetical(self) -> None:
        self.assertEqual(OFFERED, sorted(OFFERED))
        self.assertEqual(OFFERED, list(slash.COMMANDS))

    def test_a_slash_opens_the_whole_list_and_narrows_by_name(self) -> None:
        state = slash.Suggestions()

        state.follow("/")
        self.assertTrue(state.opened())
        self.assertEqual(state.entries(), OFFERED)

        state.follow("/ta")
        self.assertEqual(state.entries(), ["task", "tasks"])
        self.assertEqual(state.highlighted(), "task")

        state.follow("/task")
        self.assertEqual(state.entries(), ["task", "tasks"])
        state.follow("/tasks")
        self.assertEqual(state.entries(), ["tasks"])
        self.assertEqual(state.highlighted(), "tasks")

    def test_a_text_matching_no_command_leaves_the_list_without_entries(self) -> None:
        state = slash.Suggestions()
        state.follow("/zzz")

        self.assertTrue(state.opened())
        self.assertEqual(state.entries(), [])
        self.assertIsNone(state.highlighted())

    def test_a_slash_that_does_not_open_the_message_opens_nothing(self) -> None:
        state = slash.Suggestions()
        state.follow("see /etc/hosts")

        self.assertFalse(state.opened())
        self.assertEqual(state.entries(), [])
        self.assertIsNone(slash.typed("see /etc/hosts"))

    def test_the_highlight_stops_at_the_first_and_the_last_entry(self) -> None:
        state = slash.Suggestions()
        state.follow("/")

        state.move(-1)
        self.assertEqual(state.highlighted(), OFFERED[0])
        for _step in range(len(OFFERED) + 3):
            state.move(1)
        self.assertEqual(state.highlighted(), OFFERED[-1])

    def test_a_narrower_list_highlights_its_first_entry_again(self) -> None:
        state = slash.Suggestions()
        state.follow("/")
        state.move(2)

        state.follow("/re")
        self.assertEqual(state.highlighted(), "resume")

    def test_the_rest_typed_after_a_command_name_is_kept_apart(self) -> None:
        self.assertEqual(slash.remainder("/status now", "status"), " now")
        self.assertEqual(slash.remainder("/sta", "status"), "")
        self.assertEqual(slash.remainder("/status", "status"), "")
        self.assertEqual(slash.typed("/status now"), "status")
        self.assertIsNone(slash.typed("status"))


class DrawnListTest(unittest.TestCase):
    """Work package 1: the list as it stands beside the input window."""

    def composition(self, lang: str = "en") -> screen.Composition:
        return screen.Composition(interactive._screen_labels(lang))

    def test_one_row_per_entry_with_the_one_to_run_marked(self) -> None:
        comp = self.composition()
        comp.set_suggestions({"entries": ["status", "tasks"], "index": 1})

        rows = comp.suggestion_lines(80)
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0].startswith(screen.SUGGEST_WAIT + "status"), rows)
        self.assertTrue(rows[1].startswith(screen.SUGGEST_PICK + "tasks"), rows)

    def test_an_empty_list_names_no_command_and_says_why(self) -> None:
        comp = self.composition()
        comp.set_suggestions({"entries": [], "index": 0})

        rows = comp.suggestion_lines(80)
        self.assertEqual(len(rows), 1)
        self.assertIn(message("suggest_none"), rows[0])
        for name in OFFERED:
            self.assertNotIn(name, rows[0])

    def test_the_empty_list_speaks_the_owner_language(self) -> None:
        comp = self.composition("ru")
        comp.set_suggestions({"entries": [], "index": 0})

        self.assertIn(message("suggest_none", "ru"), comp.suggestion_lines(80)[0])

    def test_a_closed_list_draws_no_row_at_all(self) -> None:
        comp = self.composition()
        self.assertEqual(comp.suggestion_lines(80), [])
        comp.set_suggestions({"entries": ["status"], "index": 0})
        self.assertNotEqual(comp.suggestion_lines(80), [])
        self.assertTrue(comp.set_suggestions(None))
        self.assertEqual(comp.suggestion_lines(80), [])

    def test_a_surface_that_says_what_it_says_is_not_set_again(self) -> None:
        comp = self.composition()
        self.assertTrue(comp.set_suggestions({"entries": ["status"], "index": 0}))
        self.assertFalse(comp.set_suggestions({"entries": ["status"], "index": 0}))

    def test_the_list_never_draws_more_than_it_may(self) -> None:
        comp = self.composition()
        many = ["command-%d" % number for number in range(screen.MAX_SUGGESTION_ROWS * 2)]
        comp.set_suggestions({"entries": many, "index": 0})

        rows = comp.suggestion_lines(80)
        self.assertLessEqual(len(rows), screen.MAX_SUGGESTION_ROWS)


class Watched(Display):
    """A display that keeps the row each erase of the screen starts on."""

    def __init__(self, columns: int = 80, lines: int = 24) -> None:
        super().__init__(columns, lines)
        self.erased: list = []

    def _control(self, parameters: str, final: str) -> None:
        if final == "J":
            self.erased.append(self.row)
        super()._control(parameters, final)


class Screen(io.StringIO):
    """Output that is a terminal: what is written is drawn on its display."""

    def __init__(self, columns: int = 80, lines: int = 24) -> None:
        super().__init__()
        self.display = Watched(columns, lines)

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.display.write(text)
        return len(text)

    def text(self) -> str:
        return self.display.text()


class SessionCase(unittest.TestCase):
    """A terminal session against the recorded stand-in engine."""

    size = (80, 24)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.engine_path = self._launcher()
        self.log = self.home / "argv.log"
        saved = dict(os.environ)
        self.addCleanup(self._restore, saved)
        os.environ.clear()
        self.daemon = start_daemon(self, self.home / "engine-home")
        os.environ.update(
            {
                "NO_COLOR": "1",
                "FORGEL_HOME": str(self.daemon.home),
                "FORGEL_CODE_HOME": str(self.home / "config"),
                "FORGEL_CODE_NO_DAEMON": "1",
                "FORGEL_ENGINE": str(self.engine_path),
                "FORGEL_STUB_LOG": str(self.log),
            }
        )
        self.daemon.env = dict(os.environ)

    def _restore(self, saved) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def _launcher(self) -> Path:
        launcher = self.home / "bin" / "forgel"
        launcher.parent.mkdir(parents=True, exist_ok=True)
        launcher.write_text(
            '#!/bin/sh\nexec %s %s "$@"\n'
            % (shlex.quote(sys.executable), shlex.quote(str(STUB))),
            encoding="utf-8",
        )
        launcher.chmod(
            launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        )
        return launcher

    def open(self) -> interactive.InteractiveSession:
        self.screen = Screen(*self.size)
        self.session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            Session(self.home / "config" / "session.json"),
            self.screen,
            self.screen,
            terminal=Terminal(self.screen, self.screen, size=self.size),
        )
        # The session is ended before the home it writes in is removed, exactly
        # as leaving ends it: a request still arriving when the test returns
        # would otherwise keep writing into a directory the test cleaned up.
        self.addCleanup(self.end)
        self.session.paint()
        return self.session

    def end(self) -> None:
        """End the session the way the client does when its owner leaves."""
        self.session.join_state_reader()
        self.session.end_requests()
        self.session.stopped = True

    def type(self, text: str) -> None:
        for character in text:
            self.session.dispatch(Key("char", character))

    def press(self, name: str) -> None:
        self.session.dispatch(Key(name))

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

    def argv(self):
        """Every argv the stand-in engine was started with, in order."""
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def forwarded(self):
        """The argvs of the forwarded commands, not the session's own reads."""
        return [
            entry
            for entry in self.argv()
            if entry[:1]
            not in (["version"], ["settings-list"], ["settings-state"])
        ]

    def wait_idle(self) -> None:
        self.assertTrue(self.session.wait_for_idle(20), self.drawn())


class OpeningTest(SessionCase):
    """Work package 1: opening, narrowing and closing the list."""

    def test_a_slash_at_the_start_opens_the_list_at_once(self) -> None:
        self.open()
        self.assertNotIn("status", self.drawn())

        self.type("/")

        shown = self.drawn()
        for name in OFFERED:
            self.assertIn(name, shown)
        self.assertNotIn("say", shown)
        self.assertEqual(self.forwarded(), [])

    def test_every_character_narrows_the_list_and_the_first_entry_leads(self) -> None:
        self.open()
        self.type("/ta")

        shown = self.drawn()
        self.assertIn("task", shown)
        self.assertIn("tasks", shown)
        for name in ("pause", "plan", "resume", "status", "use"):
            self.assertNotIn(name, shown)
        self.assertTrue(
            [row for row in shown.split("\n") if row.startswith(screen.SUGGEST_PICK)][
                0
            ].endswith("task"),
            shown,
        )

        self.type("sks")
        shown = self.drawn()
        self.assertIn("tasks", shown)
        self.assertNotIn(screen.SUGGEST_WAIT + "task", shown)

    def test_the_list_stands_beside_the_input_window_and_leaves_nothing_behind(self) -> None:
        self.open()
        self.session.composition.add_owner("an earlier message")
        self.session.composition.add_answer()
        self.session.composition.append_text("an earlier answer")
        self.session.composition.finish(screen.DONE)
        self.session.paint()
        before = self.drawn().split("\n")
        kept = before[
            : max(
                index
                for index, row in enumerate(before)
                if row.startswith(screen.INPUT_TOP_LEFT)
            )
        ]

        self.type("/st")
        rows = self.drawn().split("\n")
        top = max(
            index
            for index, row in enumerate(rows)
            if row.startswith(screen.INPUT_TOP_LEFT)
        )
        # The list stands directly above the framed input window it belongs to,
        # and every row that was already on the screen keeps its content.
        self.assertEqual(rows[top - 1], screen.SUGGEST_PICK + "status")
        for row in kept:
            self.assertIn(row, rows)

        self.press("backspace")
        self.press("backspace")
        self.press("backspace")
        self.assertEqual(self.session.composer.text(), "")
        shown = self.drawn()
        rows = shown.split("\n")
        for name in OFFERED:
            self.assertNotIn(screen.SUGGEST_PICK + name, rows)
            self.assertNotIn(screen.SUGGEST_WAIT + name, rows)
        self.assertNotIn(screen.SUGGEST_PICK, shown)
        self.assertNotIn(message("suggest_none"), shown)
        self.assertEqual(self.drawn().split("\n"), before)
        self.assertNotIn("status", self.screen.text())


class HighlightTest(SessionCase):
    """Work package 2: moving through the list."""

    def marked(self) -> list:
        return [
            row[len(screen.SUGGEST_PICK):].strip()
            for row in self.drawn().split("\n")
            if row.startswith(screen.SUGGEST_PICK)
        ]

    def test_the_arrows_move_the_highlight_and_nothing_else(self) -> None:
        self.open()
        self.session.composer.remember("an earlier message")
        self.type("/ta")
        self.press("left")
        self.assertEqual(self.session.composer.caret(), 2)
        self.assertEqual(self.marked(), ["task"])

        self.press("down")
        self.assertEqual(self.marked(), ["tasks"])
        self.assertEqual(self.session.composer.text(), "/ta")
        self.assertEqual(self.session.composer.caret(), 2)

        self.press("up")
        self.assertEqual(self.marked(), ["task"])
        self.assertEqual(self.session.composer.text(), "/ta")
        self.assertEqual(self.session.composer.caret(), 2)

    def test_the_highlight_never_wraps_from_the_first_to_the_last(self) -> None:
        self.open()
        self.type("/")

        while len(self.marked()) and self.marked() != [OFFERED[-1]]:
            self.press("down")
        self.assertEqual(self.marked(), [OFFERED[-1]])
        self.press("down")
        self.assertEqual(self.marked(), [OFFERED[-1]])

        while self.marked() != [OFFERED[0]]:
            self.press("up")
        self.press("up")
        self.assertEqual(self.marked(), [OFFERED[0]])
        self.assertEqual(self.session.composer.text(), "/")

    def test_the_arrows_never_recall_a_message_while_the_list_is_open(self) -> None:
        self.open()
        self.session.composer.remember("an earlier message")
        self.type("/")

        self.press("up")

        self.assertEqual(self.session.composer.text(), "/")


class AcceptTest(SessionCase):
    """Work package 2 and 4: accepting an entry and what reaches the engine."""

    def test_enter_runs_the_highlighted_command_in_the_engine(self) -> None:
        os.environ["FORGEL_STUB_STDOUT"] = json.dumps(
            {"ok": True, "kind": "status", "text": "the release is being audited"}
        )
        self.daemon.env["FORGEL_STUB_STDOUT"] = os.environ["FORGEL_STUB_STDOUT"]
        self.open()
        self.type("/")
        self.press("down")
        self.press("enter")

        self.assertTrue(wait_for(lambda: self.forwarded() != []), self.drawn())
        self.assertEqual(self.forwarded()[0], ["plan", "--json"])
        self.wait_idle()
        self.assertIn("the release is being audited", self.drawn())

    def test_the_rest_typed_after_the_name_stays_in_the_input_window(self) -> None:
        self.open()
        self.type("/status now")
        self.press("enter")

        self.assertTrue(wait_for(lambda: self.forwarded() != []), self.drawn())
        self.assertEqual(self.forwarded()[0], ["status", "--json"])
        self.assertEqual(self.session.composer.text(), " now")
        self.assertNotIn("now", json.dumps(self.forwarded()))
        self.wait_idle()

    def test_dismissing_keeps_the_text_and_sends_nothing(self) -> None:
        self.open()
        self.type("/st")

        self.press("escape")

        shown = self.drawn()
        self.assertEqual(self.session.composer.text(), "/st")
        rows = shown.split("\n")
        for name in OFFERED:
            self.assertNotIn(screen.SUGGEST_PICK + name, rows)
            self.assertNotIn(screen.SUGGEST_WAIT + name, rows)
        self.assertEqual(self.forwarded(), [])

        # The list does not come back while the owner keeps typing.
        self.type("a")
        self.assertEqual(self.session.composer.text(), "/sta")
        self.assertNotIn("status", self.drawn())

        # A new slash at the start of a message opens it again.
        self.press("kill-to-start")
        self.type("/")
        self.assertIn("status", self.drawn())

    def test_a_text_matching_nothing_sends_nothing_and_stays(self) -> None:
        self.open()
        self.type("/zzz")
        self.assertIn(message("suggest_none"), self.drawn())

        self.press("enter")

        self.assertEqual(self.session.composer.text(), "/zzz")
        self.assertEqual(self.forwarded(), [])

    def test_the_accept_command_shows_no_entry_and_sends_nothing(self) -> None:
        self.open()
        self.type("/accept t-1")

        shown = self.drawn()
        self.assertIn(message("suggest_none"), shown)
        rows = shown.split("\n")
        for name in OFFERED:
            self.assertNotIn(screen.SUGGEST_PICK + name, rows)
            self.assertNotIn(screen.SUGGEST_WAIT + name, rows)

        self.press("enter")

        self.assertEqual(self.session.composer.text(), "/accept t-1")
        self.assertEqual(self.session.suggest.entries(), [])
        self.assertEqual(self.forwarded(), [])

    def test_every_offered_command_reaches_the_engine_as_its_own_command(self) -> None:
        os.environ.pop("FORGEL_STUB_STDOUT", None)
        self.daemon.env.pop("FORGEL_STUB_STDOUT", None)
        self.open()
        for name in OFFERED:
            with self.subTest(command=name):
                self.type("/" + name)
                self.press("enter")
                self.assertTrue(
                    wait_for(
                        lambda: [name, "--json"] in self.forwarded(), timeout=10.0
                    ),
                    self.forwarded(),
                )
                self.wait_idle()

    def test_accepting_and_typing_the_command_by_hand_agree(self) -> None:
        self.open()
        self.type("/status")
        self.press("enter")
        self.assertTrue(wait_for(lambda: self.forwarded() != []), self.drawn())
        typed = self.forwarded()[0]
        self.wait_idle()

        # The same command reached by walking the list instead of typing it.
        self.log.unlink(missing_ok=True)
        self.type("/")
        while self.marked() != ["status"]:
            self.press("down")
        self.press("enter")
        self.assertTrue(wait_for(lambda: self.forwarded() != []), self.drawn())
        accepted = self.forwarded()[0]

        # Both reach the engine as the engine's own command, so both give the
        # same engine result.
        self.assertEqual(typed, commands.forward("status") + ["--json"])
        self.assertEqual(accepted, typed)

    def marked(self) -> list:
        return [
            row[len(screen.SUGGEST_PICK):].strip()
            for row in self.drawn().split("\n")
            if row.startswith(screen.SUGGEST_PICK)
        ]


class OrdinaryInputTest(SessionCase):
    """Work package 3: what the keys keep doing wherever no list is open."""

    def test_the_arrows_move_the_caret_over_the_rows_of_a_long_message(self) -> None:
        self.open()
        room = screen.input_room(self.size[0], interactive.PROMPT)
        self.type("x" * (room + 20))
        end = self.session.composer.caret()
        self.assertGreater(end, room)

        self.press("up")
        self.assertLess(self.session.composer.caret(), end)
        self.press("up")
        self.assertEqual(self.session.composer.caret(), 0)
        self.press("down")
        self.press("down")
        self.assertEqual(self.session.composer.caret(), end)

    def test_the_arrows_still_recall_an_earlier_message(self) -> None:
        self.open()
        self.session.composer.remember("an earlier message")

        self.press("up")
        self.assertEqual(self.session.composer.text(), "an earlier message")
        self.press("down")
        self.assertEqual(self.session.composer.text(), "")

    def test_enter_still_sends_ordinary_and_multi_line_text(self) -> None:
        self.open()
        self.type("a plain message")
        self.press("enter")
        self.assertTrue(wait_for(lambda: self.forwarded() != []), self.drawn())
        self.assertEqual(
            [entry for entry in self.forwarded() if entry[:1] == ["say"]],
            [["say", "--text", "a plain message", "--json"]],
        )
        self.wait_idle()

        self.session.dispatch(Key("paste", "first line\nsecond line"))
        self.press("enter")
        self.assertTrue(
            wait_for(
                lambda: any(
                    entry[:2] == ["say", "--text"]
                    and entry[2].startswith("first line\nsecond line")
                    for entry in self.forwarded()
                )
            ),
            self.forwarded(),
        )

    def test_a_slash_inside_a_sentence_opens_nothing(self) -> None:
        self.open()
        self.type("read /etc/hosts for me")

        self.assertNotIn("status", self.drawn())
        self.press("enter")
        self.assertTrue(wait_for(lambda: self.forwarded() != []), self.drawn())
        self.assertEqual(
            [entry for entry in self.forwarded() if entry[:1] == ["say"]],
            [["say", "--text", "read /etc/hosts for me", "--json"]],
        )


if __name__ == "__main__":
    unittest.main()
