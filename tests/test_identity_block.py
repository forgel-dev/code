"""The startup identity block: an ASCII logo with both product versions.

An interactive session opens with one identity block — the logo, the Forgel
Code version the client is running and the engine version the running engine
reported for itself. The block is written once into the journal, so typing,
scrolling, selecting, resizing the window or a refresh of another region never
writes it again, and a captured stream keeps the plain output it always had.
An engine that reported no readable version is stated as unavailable.
"""

from __future__ import annotations

import io
import os
import shlex
import stat
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import __version__, interactive, screen  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from forgel_code.terminal import Terminal  # noqa: E402
from tests.display import Display  # noqa: E402

PROMPT = interactive.PROMPT
STUB = Path(__file__).resolve().parent / "stub_engine.py"

LABELS = {
    "dialog": "dialog",
    "answer": "answer",
    "state": "state",
    "you": "you",
    "interrupted": "(interrupted)",
    "above": "… %d earlier lines",
    "failed": "(the answer failed)",
}

MARKDOWN = "\n".join(
    [
        "# Release notes",
        "",
        "- the heading is a heading",
        "- the list is a list",
    ]
)

CHANGE = "\n".join(
    [
        "diff --git a/src/app.py b/src/app.py",
        "--- a/src/app.py",
        "+++ b/src/app.py",
        "@@ -1,3 +1,3 @@",
        " import os",
        "-print('goodbye')",
        "+print('hello')",
    ]
)


class Screen(io.StringIO):
    """Output that is a terminal: what is written is drawn on its display."""

    def __init__(self, columns: int = 80, lines: int = 24) -> None:
        super().__init__()
        self.display = Display(columns, lines)

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.display.write(text)
        return len(text)

    def text(self) -> str:
        return self.display.text()


def launcher(directory: Path) -> Path:
    """A launcher running the project's stub engine as a real child process."""
    path = directory / "forgel"
    path.write_text(
        '#!/bin/sh\nexec %s %s "$@"\n'
        % (shlex.quote(sys.executable), shlex.quote(str(STUB))),
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class IdentityTextTest(unittest.TestCase):
    """The block itself: a text logo, the client version and the engine version."""

    def test_the_block_is_an_ascii_logo_with_both_versions(self) -> None:
        rows = interactive.identity_lines(80, "0.6.0-alpha.1", "0.5.0")

        self.assertEqual(rows[: len(interactive.LOGO)], list(interactive.LOGO))
        self.assertIn("Forgel Code 0.6.0-alpha.1", rows)
        self.assertIn("Engine 0.5.0", rows)
        for row in rows:
            self.assertTrue(row.isascii(), row)
            self.assertNotIn("\x1b", row, "the block must not depend on colour")

    def test_the_engine_version_is_the_one_reported_and_nothing_else(self) -> None:
        rows = interactive.identity_lines(60, "1.0.0", "v0.7.1-rc.2")

        self.assertIn("Engine v0.7.1-rc.2", rows)
        self.assertNotIn(interactive.ENGINE_VERSION_UNAVAILABLE, rows)

    def test_an_unreported_engine_version_is_stated_plainly(self) -> None:
        for missing in (None, "", "   "):
            rows = interactive.identity_lines(60, "1.0.0", missing)

            self.assertIn(interactive.ENGINE_VERSION_UNAVAILABLE, rows)
            self.assertNotIn("None", " ".join(rows))
            self.assertFalse(
                any(row.startswith("Engine  ") for row in rows), rows
            )

    def test_the_block_fits_every_display_it_is_drawn_on(self) -> None:
        for width in (12, 20, 30, 40, 80):
            rows = interactive.identity_lines(width, "0.6.0-alpha.1", "0.5.0")

            for row in rows:
                self.assertLessEqual(screen.cell_width(row), width, row)
            self.assertIn("Forgel Code", " ".join(rows))
            self.assertIn("Engine", " ".join(rows))


class PainterOnceTest(unittest.TestCase):
    """The painter writes the block once, above everything the session says."""

    def setUp(self) -> None:
        self.display = Display(60, 24)
        self.composition = screen.Composition(dict(LABELS))
        self.painter = screen.ScreenPainter(
            self.display.write,
            identity=interactive.identity_lines(60, "1.0.0", "0.5.0"),
        )

    def paint(self, width: int = 60, text: str = "") -> str:
        self.painter.paint(
            self.composition, width, 24, text, PROMPT, len(text)
        )
        return self.display.text()

    def test_typing_and_journal_growth_never_write_the_block_twice(self) -> None:
        self.composition.set_work(["state: idle"])
        shown = self.paint()
        self.assertIn("Forgel Code 1.0.0", shown)
        self.assertIn("Engine 0.5.0", shown)

        for text in ("a", "ab", "abc"):
            shown = self.paint(text=text)
            self.assertEqual(shown.count("Forgel Code 1.0.0"), 1, shown)
            self.assertEqual(shown.count("Engine 0.5.0"), 1, shown)

        self.composition.add_owner("hello")
        self.composition.add_answer()
        self.composition.append_text("the answer")
        self.composition.finish(screen.DONE)
        shown = self.paint()
        self.assertEqual(shown.count("Forgel Code 1.0.0"), 1, shown)
        self.assertLess(
            shown.index("Engine 0.5.0"), shown.index("the answer"), shown
        )

    def test_a_window_resize_does_not_write_the_block_again(self) -> None:
        self.composition.set_work(["state: idle"])
        self.paint()
        shown = self.paint(width=40)
        self.assertEqual(shown.count("Forgel Code 1.0.0"), 1, shown)
        self.assertEqual(shown.count("Engine 0.5.0"), 1, shown)


class SessionIdentityTest(unittest.TestCase):
    """A terminal session opens with the block above its working areas."""

    size = (80, 24)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        saved = dict(os.environ)
        self.addCleanup(self.restore, saved)
        os.environ.clear()
        os.environ.update({"NO_COLOR": "1", "TERM": "dumb"})

    def restore(self, saved: dict) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def open(self, engine_version="0.5.0") -> interactive.InteractiveSession:
        self.screen = Screen(*self.size)
        self.session = interactive.InteractiveSession(
            Engine(str(self.home / "forgel")),
            Session(self.home / "session" / "session.json"),
            self.screen,
            self.screen,
            terminal=Terminal(self.screen, self.screen, size=self.size),
        )
        self.session.engine_version = engine_version
        self.session.paint()
        return self.session

    def shown(self) -> str:
        return self.screen.text()

    def test_the_first_screen_shows_the_logo_and_both_versions_above_the_input(
        self,
    ) -> None:
        self.open()
        shown = self.shown()

        for row in interactive.LOGO:
            self.assertIn(row, shown)
        self.assertIn("Forgel Code %s" % __version__, shown)
        self.assertIn("Engine 0.5.0", shown)
        self.assertLess(shown.index(interactive.LOGO[-1]), shown.index(PROMPT))

    def test_typing_scrolling_and_redrawing_write_the_block_once(self) -> None:
        session = self.open()
        for character in "hello":
            session.dispatch(Key("char", character))
        for key in ("page-up", "page-down", "redraw"):
            session.dispatch(Key(key))
        session.paint()

        shown = self.shown()
        self.assertIn(PROMPT + "hello", shown)
        self.assertEqual(shown.count("Forgel Code %s" % __version__), 1, shown)
        self.assertEqual(shown.count("Engine 0.5.0"), 1, shown)

    def test_resizing_the_window_and_refreshing_another_region_write_it_once(
        self,
    ) -> None:
        session = self.open()
        session.terminal.size_override = (70, 18)
        session.paint()
        session.composition.set_work(["state: something else"])
        session.paint()

        shown = self.shown()
        self.assertEqual(shown.count("Forgel Code %s" % __version__), 1, shown)
        self.assertEqual(shown.count("Engine 0.5.0"), 1, shown)

    def test_an_engine_without_a_version_states_it_unavailable(self) -> None:
        self.open(engine_version=None)
        shown = self.shown()

        self.assertIn(interactive.ENGINE_VERSION_UNAVAILABLE, shown)
        self.assertNotIn("None", shown)

    def test_markdown_and_a_diff_are_still_drawn_with_the_block_present(
        self,
    ) -> None:
        session = self.open()
        session.composition.add_owner("show me the change")
        session.composition.add_answer()
        session.composition.append_text(MARKDOWN + "\n\n" + CHANGE)
        session.composition.finish(screen.DONE)
        session.paint()
        shown = self.shown()

        self.assertIn("▌ Release notes", shown)
        self.assertIn("• the heading is a heading", shown)
        self.assertIn("┌", shown)
        self.assertIn("▸ src/app.py", shown)
        self.assertIn("+ print('hello')", shown)
        self.assertIn("Forgel Code %s" % __version__, shown)

    def test_a_captured_stream_keeps_its_plain_output(self) -> None:
        out = io.StringIO()
        stream = io.StringIO("")
        session = interactive.InteractiveSession(
            Engine(str(self.home / "forgel")),
            Session(self.home / "session" / "session.json"),
            out,
            stream,
            terminal=Terminal(out, stream),
        )
        session.engine_version = "0.5.0"
        session.paint()
        text = out.getvalue()

        self.assertNotIn(interactive.LOGO[-1], text)
        self.assertNotIn("Forgel Code", text)
        self.assertNotIn(interactive.ENGINE_VERSION_UNAVAILABLE, text)


class ConfirmedEngineTest(unittest.TestCase):
    """The version the session shows is the one the running engine reported."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        saved = dict(os.environ)
        self.addCleanup(self.restore, saved)
        os.environ.pop("FORGEL_STUB_STDOUT", None)
        os.environ.pop("FORGEL_STUB_EXIT", None)
        os.environ["FORGEL_STUB_VERSION"] = "0.5.0"
        os.environ["FORGEL_CODE_NO_DAEMON"] = "1"

    def restore(self, saved: dict) -> None:
        os.environ.clear()
        os.environ.update(saved)

    def engine(self) -> Engine:
        return Engine(str(launcher(self.home)))

    def test_a_supported_engine_names_the_version_it_reported(self) -> None:
        version, failure = interactive.confirmed_engine(self.engine())

        self.assertEqual(version, "0.5.0")
        self.assertIsNone(failure)

    def test_an_outdated_engine_still_names_the_version_it_reported(self) -> None:
        os.environ["FORGEL_STUB_VERSION"] = "0.0.1"
        version, failure = interactive.confirmed_engine(self.engine())

        self.assertEqual(version, "0.0.1")
        self.assertIn("requires engine version", failure)

    def test_an_engine_that_reports_no_version_names_none(self) -> None:
        os.environ["FORGEL_STUB_VERSION"] = ""
        version, failure = interactive.confirmed_engine(self.engine())

        self.assertIsNone(version)
        self.assertIn("could not confirm", failure)

    def test_a_missing_engine_names_no_version(self) -> None:
        version, failure = interactive.confirmed_engine(
            Engine(str(self.home / "no-such-forgel"))
        )

        self.assertIsNone(version)
        self.assertIn("could not be started", failure)


if __name__ == "__main__":
    unittest.main()
