"""The live session, against a stand-in engine that answers while it works."""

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

from forgel_code import interactive, screen  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from tests.fake_daemon import close_session, start_daemon  # noqa: E402

STUB = Path(__file__).resolve().parent / "stream_engine.py"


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


def wait_for(predicate, timeout: float = 20.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class StreamCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin_dir = self.home / "bin"
        self.bin_dir.mkdir()
        self.engine_path = self._launcher()
        self.say_log = self.home / "say.log"
        self.script_path = self.home / "script.json"
        self.daemon = start_daemon(self, self.home / "engine-home")
        self.env = dict(os.environ)
        self.env.update(
            {
                "STREAM_SCRIPT": str(self.script_path),
                "STREAM_SAY_LOG": str(self.say_log),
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

    def use_environment(self) -> None:
        if self.previous is None:
            self.previous = dict(os.environ)
            os.environ.clear()
            os.environ.update(self.env)

    def script(self, steps) -> None:
        self.script_path.write_text(json.dumps(steps), encoding="utf-8")

    def session(self, inp: str = "", size=(80, 24)):
        self.use_environment()
        self.out = RecordingOutput()
        session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            Session(self.home / "config" / "session.json"),
            self.out,
            io.StringIO(inp),
            size=size,
        )
        self.addCleanup(close_session, session)
        return session

    def output(self) -> str:
        return self.out.getvalue()

    def said(self):
        if not self.say_log.exists():
            return []
        return [
            json.loads(line)["text"]
            for line in self.say_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]


class LiveAnswerTest(StreamCase):
    def test_the_answer_is_visible_before_it_is_complete(self) -> None:
        self.script(
            [
                {"text": "the first part "},
                {"sleep": 1.0},
                {"text": "and the second part"},
                {"sleep": 1.0},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("please answer")

        self.assertTrue(
            wait_for(lambda: "the first part" in self.output()),
            "the answer never appeared while it was arriving: %r" % self.output(),
        )
        self.assertNotIn("and the second part", self.output())

        self.assertTrue(session.wait_for_idle(20))
        self.assertIn("the first part and the second part", self.output())

    def test_the_answer_is_shown_as_it_was_written(self) -> None:
        wrote = "plain words\n\n  an indented line\n# not a heading\n- not a list"
        self.script(
            [
                {"text": "plain words\n\n"},
                {"sleep": 0.5},
                {"text": "  an indented line\n# not a heading\n- not a list"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("show it")
        self.assertTrue(session.wait_for_idle(20))
        text = self.output()
        for piece in ("plain words", "an indented line", "# not a heading", "- not a list"):
            self.assertIn(piece, text)
        self.assertEqual(
            session.composition.blocks[-1].items[0].data["text"], wrote
        )


class NonSerialTest(StreamCase):
    def test_the_next_message_is_accepted_while_an_answer_runs(self) -> None:
        self.script(
            [
                {"text": "working on the first "},
                {"sleep": 1.5},
                {"text": "answer"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("the first request")
        self.assertTrue(wait_for(lambda: "working on the first" in self.output()))

        session.submit("the second request")
        self.assertTrue(
            any(
                "accepted: the second request" in line
                for line in session.composition.work
            ),
            session.composition.work,
        )
        self.assertTrue(
            any(
                "state: the agent is working" in line
                for line in session.composition.work
            ),
            session.composition.work,
        )
        self.assertIn("the second request", session.composer.history)

        self.assertTrue(session.wait_for_idle(30))
        first, second = self.said()
        # The owner's second message reaches the engine unaltered, followed by
        # the exchange the session already had.
        self.assertEqual(first, "the first request")
        self.assertTrue(second.startswith("the second request\n\n"))
        self.assertIn("you: the first request", second)
        self.assertIn("agent: working on the first answer", second)
        self.assertIn("working on the first answer", self.output())
        self.assertTrue(
            any(
                "state: ready for the next message" in line
                for line in session.composition.work
            ),
            session.composition.work,
        )

    def test_the_input_line_stays_usable_while_the_agent_works(self) -> None:
        self.script([{"text": "the answer "}, {"sleep": 1.5}, {"text": "ends"}])
        session = self.session()
        session.submit("go")
        self.assertTrue(wait_for(lambda: "the answer" in self.output()))

        for character in "next":
            session.dispatch(Key("char", character))
        self.assertEqual(session.composer.text(), "next")

        lines, cursor = session.composition.frame(
            60, 20, session.composer.text(), interactive.PROMPT, session.composer.caret()
        )
        self.assertIn("forgel> next", lines[cursor[0]])
        self.assertIn("the answer", "\n".join(lines))

        session.dispatch(Key("left"))
        session.dispatch(Key("char", "e"))
        self.assertEqual(session.composer.text(), "nexet")

        self.assertTrue(session.wait_for_idle(20))
        self.assertIn("the answer ends", self.output())


class InterruptTest(StreamCase):
    def test_an_answer_is_interrupted_and_the_session_continues(self) -> None:
        self.script(
            [
                {"text": "the shown part "},
                {"sleep": 5.0},
                {"text": "the rest"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("write it")
        self.assertTrue(wait_for(lambda: "the shown part" in self.output()))

        session.interrupt()
        self.assertTrue(session.wait_for_idle(20))
        text = self.output()
        self.assertIn("the shown part", text)
        self.assertIn("(interrupted", text)
        self.assertNotIn("the rest", text)

        self.script([{"text": "the next answer"}, {"final": {"ok": True}}])
        session.submit("again")
        self.assertTrue(session.wait_for_idle(20))
        self.assertIn("the next answer", self.output())
        first, second = self.said()
        self.assertEqual(first, "write it")
        self.assertTrue(second.startswith("again\n\n"))
        # The reply that was cut short stays part of what the agent receives.
        self.assertIn("agent: the shown part", second)
        self.assertIn("(interrupted", second)

    def test_the_keyboard_interrupts_and_the_prompt_takes_the_next_message(self) -> None:
        self.script(
            [
                {"text": "the shown part "},
                {"sleep": 5.0},
                {"text": "the rest"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("write it")
        self.assertTrue(wait_for(lambda: "the shown part" in self.output()))

        session.dispatch(Key("interrupt"))
        self.assertTrue(session.wait_for_idle(20))
        self.assertIn("the shown part", self.output())
        self.assertNotIn("the rest", self.output())

        self.script([{"text": "the next answer"}, {"final": {"ok": True}}])
        for character in "again":
            session.dispatch(Key("char", character))
        session.dispatch(Key("enter"))
        self.assertTrue(session.wait_for_idle(20))
        self.assertIn("the next answer", self.output())
        first, second = self.said()
        self.assertEqual(first, "write it")
        self.assertTrue(second.startswith("again\n\n"))
        self.assertIn("agent: the shown part", second)
        self.assertIn("(interrupted", second)


class LargeRequestTest(StreamCase):
    def test_a_request_of_several_thousand_characters_arrives_whole(self) -> None:
        request = ("a long sentence, %d. " % 0) * 400
        self.assertGreater(len(request), 5000)
        self.script([{"text": "received"}, {"final": {"ok": True}}])
        session = self.session()
        session.submit(request)
        self.assertTrue(session.wait_for_idle(20))
        self.assertEqual(self.said(), [request])

    def test_a_multiline_message_is_one_request(self) -> None:
        self.script([{"text": "received"}, {"final": {"ok": True}}])
        session = self.session()
        session.dispatch(Key("paste", "first line\nsecond line"))
        self.assertEqual(session.composer.text(), "first line\nsecond line")
        session.dispatch(Key("enter"))
        self.assertTrue(session.wait_for_idle(20))
        self.assertEqual(self.said(), ["first line\nsecond line"])

    def test_a_multiline_message_is_edited_line_by_line(self) -> None:
        session = self.session()
        session.dispatch(Key("paste", "one\ntwo\nthree"))
        self.assertEqual(session.composer.text(), "one\ntwo\nthree")
        session.dispatch(Key("up"))
        session.dispatch(Key("end"))
        session.dispatch(Key("char", "!"))
        self.assertEqual(session.composer.text(), "one\ntwo!\nthree")


class FailureTest(StreamCase):
    def test_a_structured_refusal_names_its_own_code(self) -> None:
        self.script(
            [
                {
                    "exit": 1,
                    "error": {"code": "unknown_project", "message": "no such project"},
                    "stderr": "no such project",
                }
            ]
        )
        session = self.session()
        session.submit("do it")
        self.assertTrue(session.wait_for_idle(20))
        self.assertIn("unknown_project", self.output())

    def test_a_long_refusal_keeps_its_code_when_the_line_wraps(self) -> None:
        self.script(
            [
                {
                    "exit": 1,
                    "error": {
                        "code": "unknown_project",
                        "message": (
                            "no such project, and the session cannot switch to it "
                            "because the engine does not know that project at all"
                        ),
                    },
                    "stderr": "no such project",
                }
            ]
        )
        session = self.session()
        session.submit("do it")
        self.assertTrue(session.wait_for_idle(20))
        held = "\n".join(
            str(item.data.get("text") or "")
            for item in session.composition.blocks[-1].items
        )
        self.assertIn("unknown_project", held)
        line = [piece for piece in held.split("\n") if "unknown" in piece][0]
        self.assertIn("unknown_project", line)
        self.assertEqual(interactive.redact(line), line)
        drawn = "\n".join(screen.plain_lines(held, 80))
        self.assertIn("unknown_project", drawn)
        self.assertIn("unknown_project", self.output())

    def test_a_refused_request_leaves_the_session_open_and_usable(self) -> None:
        self.script([{"exit": 3, "stderr": "the engine is down"}])
        session = self.session()
        session.submit("do it")
        self.assertTrue(session.wait_for_idle(20))
        text = self.output()
        self.assertIn("failed:", text)
        self.assertIn("the engine is down", " ".join(text.split()))
        self.assertIn("next step:", text)
        self.assertFalse(session.leave_requested)

        self.script([{"text": "the next answer"}, {"final": {"ok": True}}])
        session.submit("try again")
        self.assertTrue(session.wait_for_idle(20))
        self.assertIn("the next answer", self.output())


class RedactionTest(StreamCase):
    def test_key_material_never_reaches_the_screen(self) -> None:
        self.script([{"text": "your token is hunter2"}, {"final": {"ok": True}}])
        session = self.session()
        session.submit("my password is hunter2")
        self.assertTrue(session.wait_for_idle(20))
        self.assertNotIn("hunter2", self.output())


class LanguageTest(StreamCase):
    def test_the_session_speaks_the_owner_language(self) -> None:
        self.script([{"text": "готово"}, {"final": {"ok": True}}])
        session = self.session()
        session.submit("привет, помоги с релизом")
        self.assertTrue(session.wait_for_idle(20))
        text = self.output()
        self.assertIn("готово", text)
        self.assertIn("состояние:", text)
        self.assertIn("диалог", text)

    def test_the_request_reaches_the_engine_unaltered(self) -> None:
        self.script([{"text": "ok"}, {"final": {"ok": True}}])
        session = self.session()
        request = "Please  keep  this exactly as written, включительно."
        session.submit(request)
        self.assertTrue(session.wait_for_idle(20))
        self.assertEqual(self.said(), [request])


if __name__ == "__main__":
    unittest.main()
