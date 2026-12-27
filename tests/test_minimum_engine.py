"""A session on an engine exactly at the declared minimum supported version.

The floor the client declares is inclusive: an engine reporting exactly that
version starts the session with no compatibility notice and no refusal, and the
whole interactive session is available on it — actions shown as they begin and
settled in place, a proposed file change shown as a diff and decided inside the
session. One version step below the floor the session still refuses the engine
and says what to do next.
"""

from __future__ import annotations

import io
import json
import os
import shlex
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import (  # noqa: E402
    MIN_ENGINE_VERSION,
    compat,
    interactive,
    screen,
)
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from tests.fake_daemon import close_session, start_daemon  # noqa: E402

STUB = Path(__file__).resolve().parent / "stream_engine.py"

# The wording that would name the engine's version instead of starting the
# session: none of it belongs to a session on a supported engine.
COMPATIBILITY_WORDING = (
    "requires the `forgel` engine",
    "requires engine version",
    "minimum supported engine version",
    "could not confirm",
    "install.sh",
)


def message(key: str, lang: str = "en") -> str:
    """One of the session's own sentences, as it writes it."""
    return interactive.MESSAGES[key][lang]


def one_step_below(version: str) -> str:
    """The version one step below ``version`` in the project's own ordering."""
    components = list(compat.numeric_version(version) or ())
    for index in range(len(components) - 1, -1, -1):
        if components[index] > 0:
            components[index] -= 1
            for later in range(index + 1, len(components)):
                components[later] = 0
            break
    return ".".join(str(part) for part in components)


def wait_for(predicate, timeout: float = 20.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class RecordingOutput(io.StringIO):
    """Output a test can read while the session keeps writing to it."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()

    def write(self, text: str) -> int:
        with self._lock:
            return super().write(text)

    def getvalue(self) -> str:
        with self._lock:
            return super().getvalue()


class MinimumCase(unittest.TestCase):
    """A session against a stand-in engine reporting the declared minimum."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin_dir = self.home / "bin"
        self.bin_dir.mkdir()
        self.engine_path = self._launcher()
        self.say_log = self.home / "say.log"
        self.answer_log = self.home / "answer.log"
        self.script_path = self.home / "script.json"
        self.daemon = start_daemon(self, self.home / "engine-home")
        self.env = dict(os.environ)
        self.env.update(
            {
                "STREAM_VERSION": MIN_ENGINE_VERSION,
                "STREAM_SCRIPT": str(self.script_path),
                "STREAM_SAY_LOG": str(self.say_log),
                "STREAM_ANSWER_LOG": str(self.answer_log),
                "FORGEL_CODE_HOME": str(self.home / "config"),
                "FORGEL_ENGINE": str(self.engine_path),
                "FORGEL_HOME": str(self.daemon.home),
            }
        )
        self.daemon.env = self.env
        self.previous = None

    def _launcher(self) -> Path:
        launcher = self.bin_dir / "forgel"
        launcher.write_text(
            '#!/bin/sh\nexec %s %s "$@"\n'
            % (shlex.quote(sys.executable), shlex.quote(str(STUB))),
            encoding="utf-8",
        )
        launcher.chmod(
            launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        )
        return launcher

    def tearDown(self) -> None:
        if self.previous is not None:
            os.environ.clear()
            os.environ.update(self.previous)

    def script(self, steps) -> None:
        self.script_path.write_text(json.dumps(steps), encoding="utf-8")

    def use_env(self) -> None:
        """Apply the environment of this case, keeping the one it replaces."""
        if self.previous is None:
            self.previous = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.env)

    def session(self):
        self.use_env()
        self.out = RecordingOutput()
        session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            Session(self.home / "config" / "session.json"),
            self.out,
            io.StringIO(""),
            size=(80, 24),
        )
        self.addCleanup(close_session, session)
        return session

    def output(self) -> str:
        return self.out.getvalue()

    def screen(self, session: interactive.InteractiveSession, width: int = 80) -> str:
        """What the session draws right now, as a terminal session shows it."""
        lines, _cursor = session.composition.frame(
            width, 24, session.composer.text(), interactive.PROMPT, session.composer.caret()
        )
        return "\n".join(lines)

    def said(self):
        if not self.say_log.exists():
            return []
        return [
            json.loads(line)["text"]
            for line in self.say_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def answers(self):
        if not self.answer_log.exists():
            return []
        return [
            json.loads(line)
            for line in self.answer_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def assert_no_compatibility_notice(self, shown: str) -> None:
        for wording in COMPATIBILITY_WORDING:
            self.assertNotIn(wording, self.output() + shown, wording)


class StartAtTheMinimumTest(MinimumCase):
    def test_the_stand_in_reports_exactly_the_declared_minimum(self) -> None:
        self.use_env()

        self.assertEqual(
            compat.confirm(Engine(str(self.engine_path))), MIN_ENGINE_VERSION
        )

    def test_the_session_starts_and_answers_with_no_compatibility_notice(self) -> None:
        self.script([{"text": "the engine answered"}, {"final": {"ok": True}}])
        session = self.session()

        session.submit("what is the state here")
        self.assertTrue(session.wait_for_idle(20))

        shown = self.screen(session)
        # An ordinary session start: the message reached the engine and its
        # answer came back in the same session.
        self.assertEqual(self.said(), ["what is the state here"])
        self.assertIn("the engine answered", shown)
        self.assertTrue(session.engine_ready)
        self.assertIsNone(session.startup_failure)
        self.assertFalse(session.leave_requested)
        self.assert_no_compatibility_notice(shown)


    def test_the_client_start_at_the_minimum_is_an_ordinary_start(self) -> None:
        self.script([{"text": "the engine answered"}, {"final": {"ok": True}}])
        self.use_env()
        out = RecordingOutput()

        code = interactive.run(
            store=Session(self.home / "config" / "session.json"),
            out=out,
            inp=io.StringIO("what is the state here\n"),
        )
        text = out.getvalue()

        self.assertEqual(code, 0, text)
        self.assertIn(interactive.PROMPT, text)
        self.assertIn("the engine answered", text)
        self.assertIn("session ended", text)
        for wording in COMPATIBILITY_WORDING:
            self.assertNotIn(wording, text)


class WholeSessionAtTheMinimumTest(MinimumCase):
    def test_an_action_and_a_decided_change_stay_whole_at_the_minimum(self) -> None:
        self.script(
            [
                {
                    "action": {
                        "kind": "tool",
                        "id": "c-1",
                        "tool": "read_file",
                        "target": "src/app.py",
                        "state": "started",
                    }
                },
                {"sleep": 1.0},
                {"action": {"kind": "tool_result", "id": "c-1", "state": "done"}},
                {"text": "I will change one file. "},
                {
                    "proposal": {
                        "kind": "proposal",
                        "id": "p-1",
                        "files": [
                            {
                                "file": "src/app.py",
                                "added": ["def main():"],
                                "removed": ["print('hello')"],
                            }
                        ],
                    }
                },
                {"await_answer": True},
                {"text": "the change is applied"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("change the entry point")

        # The action appears while the answer is still being produced.
        self.assertTrue(
            wait_for(lambda: "src/app.py" in self.screen(session)),
            self.screen(session),
        )
        running = self.screen(session)
        self.assertIn("read_file", running)
        self.assertIn("running", running)
        self.assertNotIn("the change is applied", running)

        # The proposed change arrives as a diff and waits for the decision.
        self.assertTrue(
            wait_for(lambda: message("decision_hint") in self.screen(session, 200)),
            self.screen(session, 200),
        )
        deciding = self.screen(session, 200)
        self.assertIn("+ def main():", deciding)
        self.assertIn("- print('hello')", deciding)
        self.assertNotIn("the change is applied", deciding)
        self.assertEqual(self.answers(), [])
        # The started action settled into its outcome on the same entry.
        entries = [
            line
            for line in deciding.split("\n")
            if line.startswith(screen.ACTION_MARKER) and "src/app.py" in line
        ]
        self.assertEqual(len(entries), 1, deciding)
        self.assertIn("read_file", entries[0])
        self.assertIn("done", entries[0])

        session.dispatch(Key("char", "a"))
        self.assertTrue(wait_for(lambda: self.answers() != []), self.output())
        self.assertEqual(self.answers(), [{"proposal": "p-1", "decision": "accept"}])
        self.assertTrue(session.wait_for_idle(20))

        shown = self.screen(session, 200)
        self.assertIn("the change is applied", shown)
        self.assertIn(message("decision_accepted") % 1, shown)
        self.assertIsNone(session.pending_proposal())
        self.assert_no_compatibility_notice(shown)


class BelowTheMinimumTest(unittest.TestCase):
    """One version step below the declared minimum is still refused."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.store = Session(self.home / "session" / "session.json")
        self.version = one_step_below(MIN_ENGINE_VERSION)
        self.engine_path = self._engine_reporting(self.version)
        self.say_log = self.home / "say.log"

    def _engine_reporting(self, version: str) -> Path:
        """An engine that reports ``version`` and answers anything else."""
        script = self.home / "versioned_engine.py"
        script.write_text(
            "import json\n"
            "import os\n"
            "import sys\n"
            "log = os.environ.get('SAY_LOG')\n"
            "if sys.argv[1:2] == ['version']:\n"
            "    print(json.dumps({'ok': True, 'version': %r}))\n"
            "else:\n"
            "    if log:\n"
            "        with open(log, 'a', encoding='utf-8') as handle:\n"
            "            handle.write(json.dumps(sys.argv[1:]) + chr(10))\n"
            "    print(json.dumps({'ok': True, 'reply': 'the agent answered'}))\n"
            % version,
            encoding="utf-8",
        )
        launcher = self.home / "versioned-forgel"
        launcher.write_text(
            "#!/bin/sh\nexec %s %s \"$@\"\n"
            % (shlex.quote(sys.executable), shlex.quote(str(script))),
            encoding="utf-8",
        )
        launcher.chmod(0o755)
        return launcher

    def test_the_engine_one_step_below_the_floor_is_refused(self) -> None:
        previous = dict(os.environ)
        os.environ["SAY_LOG"] = str(self.say_log)
        os.environ["FORGEL_CODE_HOME"] = str(self.home / "config")
        out = io.StringIO()
        try:
            code = interactive.run(
                engine=Engine(str(self.engine_path)),
                store=self.store,
                out=out,
                inp=io.StringIO("what is the state here\n"),
            )
        finally:
            os.environ.clear()
            os.environ.update(previous)
        text = out.getvalue()

        self.assertLess(
            compat.numeric_version(self.version),
            compat.numeric_version(MIN_ENGINE_VERSION),
        )
        self.assertEqual(code, 0, text)
        # The refusal names the declared minimum and the next action.
        self.assertIn(MIN_ENGINE_VERSION, text)
        self.assertIn("install.sh", text)
        self.assertIn("session ended", text)
        # The unsupported engine answered nothing.
        if self.say_log.exists():  # pragma: no cover - reported with its content
            self.fail(self.say_log.read_text(encoding="utf-8"))
        self.assertNotIn("the agent answered", text)

    def test_an_internal_alpha_compares_below_its_final_release(
        self,
    ) -> None:
        self.assertTrue(
            compat.supported("0.2.0", "0.2.0-alpha.1")
        )
        self.assertTrue(
            compat.supported("0.2.0-alpha.2", "0.2.0-alpha.1")
        )
        self.assertFalse(
            compat.supported("0.2.0-alpha.1", "0.2.0")
        )
        self.assertFalse(
            compat.supported("0.2.0-alpha.1", "0.2.0-alpha.2")
        )
        # A dependency that still names an internal alpha must not break
        # after the final release replaces the engine version.
        self.assertTrue(
            compat.supported("2.0.0", "2.0.0-alpha.1")
        )
        self.assertFalse(
            compat.supported("2.0.0-alpha.1", "2.0.0")
        )


if __name__ == "__main__":
    unittest.main()
