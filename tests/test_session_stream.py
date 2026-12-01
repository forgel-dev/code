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

from forgel_code import interactive, markup  # noqa: E402
from forgel_code.dialog import Dialog  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402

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
        self.dialog_path = self.home / "dialog.jsonl"
        self.say_log = self.home / "say.log"
        self.decisions = self.home / "decisions.log"
        self.applied = self.home / "answer.txt"
        self.script_path = self.home / "script.json"
        self.env = dict(os.environ)
        self.env.update(
            {
                "STREAM_SCRIPT": str(self.script_path),
                "STREAM_SAY_LOG": str(self.say_log),
                "STREAM_DECISIONS": str(self.decisions),
                "STREAM_APPLY": str(self.applied),
                "FORGEL_CODE_HOME": str(self.home / "config"),
                "FORGEL_ENGINE": str(self.engine_path),
            }
        )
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
            Engine(str(self.engine_path), 30),
            Session(self.home / "config" / "session.json"),
            self.out,
            io.StringIO(inp),
            dialog=Dialog(str(self.home / "workspace"), path=self.dialog_path),
            size=size,
        )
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

    def given_decisions(self):
        if not self.decisions.exists():
            return []
        return [
            json.loads(line)
            for line in self.decisions.read_text(encoding="utf-8").splitlines()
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

    def test_the_answer_is_marked_up_while_it_arrives(self) -> None:
        self.script(
            [
                {"text": "# Title\n\n- one\n- two\n"},
                {"sleep": 0.8},
                {"text": "\n```python\nprint(1)\n```\n"},
                {"sleep": 0.8},
                {"text": "\n| a | b |\n|---|---|\n| 1 | 2 |\n\n> quoted\n"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("show the forms")
        self.assertTrue(wait_for(lambda: "Title" in self.output()))
        self.assertTrue(session.wait_for_idle(20))
        text = self.output()
        self.assertIn("# Title", text)
        self.assertIn("• one", text)
        self.assertIn("┌─ python", text)
        self.assertIn("print(1)", text)
        self.assertIn("└─", text)
        self.assertIn("quoted", text)
        self.assertIn("┌", text)
        self.assertIn("│ 1", text)
        # Nothing of the reply is dropped on the way to the screen.
        for word in ("Title", "one", "two", "python", "print(1)", "quoted", "1", "2"):
            self.assertIn(word, text)

    def test_a_partial_markup_never_loses_text(self) -> None:
        partial = ["# Head", "ing\n", "\n**bol", "d** and `co", "de`\n"]
        rendered = []
        text = ""
        for piece in partial:
            text += piece
            rendered.extend(markup.render(text, 60, False))
        joined = "\n".join(markup.render(text, 60, False))
        self.assertIn("Heading", joined)
        self.assertIn("bold", joined)
        self.assertIn("code", joined)
        self.assertTrue(rendered)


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
        self.assertEqual(self.said(), ["the first request", "the second request"])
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
            60, 20, False, session.composer.text(), interactive.PROMPT, session.composer.caret()
        )
        self.assertIn("forgel> next", lines[cursor[0]])
        self.assertIn("the answer", "\n".join(markup.visible(line) for line in lines))

        session.dispatch(Key("left"))
        session.dispatch(Key("char", "e"))
        self.assertEqual(session.composer.text(), "nexet")

        session.dispatch(Key("page-up"))
        self.assertGreaterEqual(session.composition.scroll, 0)
        session.dispatch(Key("dialog-bottom"))
        self.assertEqual(session.composition.scroll, 0)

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
        self.assertEqual(self.said(), ["write it", "again"])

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
        self.assertEqual(self.said(), ["write it", "again"])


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


class ActionTrailTest(StreamCase):
    def test_actions_and_changes_appear_in_order_with_their_targets(self) -> None:
        self.script(
            [
                {"action": {"action": "read", "target": "src/app.py", "result": "ok"}},
                {
                    "change": {
                        "path": "src/app.py",
                        "diff": "--- a/src/app.py\n+++ b/src/app.py\n-old line\n+new line\n context",
                    }
                },
                {"action": {"action": "run", "target": "tests", "result": "3 passed"}},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("change the app")
        self.assertTrue(session.wait_for_idle(20))
        text = self.output()
        self.assertIn("read", text)
        self.assertIn("src/app.py", text)
        self.assertIn("result: ok", text)
        self.assertIn("-old line", text)
        self.assertIn("+new line", text)
        self.assertIn(" context", text)
        self.assertIn("3 passed", text)
        self.assertLess(text.index("read"), text.index("-old line"))
        self.assertLess(text.index("+new line"), text.index("3 passed"))

    def test_a_change_is_made_as_a_diff_with_added_and_removed_text(self) -> None:
        self.script(
            [
                {
                    "change": {
                        "path": "notes.txt",
                        "before": "one\ntwo\n",
                        "after": "one\ntwo changed\n",
                    }
                },
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("change the notes")
        self.assertTrue(session.wait_for_idle(20))
        text = self.output()
        self.assertIn("notes.txt", text)
        self.assertIn("-two", text)
        self.assertIn("+two changed", text)


class DecisionTest(StreamCase):
    DECISION = [
        {"text": "writing the change"},
        {
            "change": {
                "path": "answer.txt",
                "diff": "--- a/answer.txt\n+++ b/answer.txt\n-old\n+new\n",
            }
        },
        {
            "decision": {
                "id": "d-1",
                "prompt": "apply the change to answer.txt?",
                "path": "answer.txt",
                "content": "new\n",
            }
        },
        {"text": "finished"},
    ]

    def test_a_confirmed_change_is_applied_and_stays_visible(self) -> None:
        self.script(self.DECISION)
        session = self.session()
        session.submit("change the file")
        self.assertTrue(
            wait_for(lambda: "apply the change to answer.txt?" in self.output())
        )
        self.assertFalse(self.applied.exists())
        self.assertIn("-old", self.output())
        self.assertIn("+new", self.output())

        # The engine withholds the change; the session asks once, inside itself.
        self.assertEqual(self.output().count("apply the change to answer.txt?"), 1)

        session.dispatch(Key("char", "y"))
        session.dispatch(Key("enter"))
        self.assertTrue(session.wait_for_idle(20))

        self.assertTrue(self.applied.exists())
        self.assertEqual(self.applied.read_text(encoding="utf-8"), "new\n")
        self.assertEqual(self.given_decisions(), [{"decision": "accept", "id": "d-1"}])
        text = self.output()
        self.assertIn("applied", text)
        self.assertIn("decision: accepted", text)
        self.assertIn("finished", text)

    def test_a_rejected_change_is_not_applied_and_stays_visible(self) -> None:
        self.script(self.DECISION)
        session = self.session()
        session.submit("change the file")
        self.assertTrue(wait_for(lambda: "apply the change" in self.output()))
        session.dispatch(Key("char", "n"))
        session.dispatch(Key("enter"))
        self.assertTrue(session.wait_for_idle(20))
        self.assertFalse(self.applied.exists())
        self.assertEqual(self.given_decisions(), [{"decision": "reject", "id": "d-1"}])
        text = self.output()
        self.assertIn("rejected", text)
        self.assertIn("decision: rejected", text)
        # The decision, its outcome and the change stay in the saved dialog.
        saved = self.dialog_path.read_text(encoding="utf-8")
        self.assertIn("apply the change to answer.txt?", saved)
        self.assertIn("decision: rejected", saved)

    def test_a_message_that_is_no_answer_keeps_the_decision_open(self) -> None:
        self.script(self.DECISION)
        session = self.session()
        session.submit("change the file")
        self.assertTrue(wait_for(lambda: "apply the change" in self.output()))
        session.dispatch(Key("char", "x"))
        session.dispatch(Key("enter"))
        self.assertTrue(wait_for(lambda: session.worker is not None and session.worker.running()))
        self.assertIsNotNone(session.decision)
        self.assertFalse(self.applied.exists())


class ContinuityTest(StreamCase):
    def test_the_saved_dialog_is_shown_and_continued_after_a_restart(self) -> None:
        self.script([{"text": "the earlier answer"}, {"final": {"ok": True}}])
        first = self.session()
        first.submit("the earlier question")
        self.assertTrue(first.wait_for_idle(20))

        self.script([{"text": "the later answer"}, {"final": {"ok": True}}])
        second = self.session()
        second.restore_dialog()
        second.paint()
        self.assertIn("the earlier question", self.output())
        self.assertIn("the earlier answer", self.output())

        second.submit("the later question")
        self.assertTrue(second.wait_for_idle(20))
        self.assertIn("the later answer", self.output())
        self.assertEqual(
            self.said(), ["the earlier question", "the later question"]
        )
        self.assertEqual(second.composer.history[0], "the earlier question")

    def test_the_saved_dialog_carries_no_key_material(self) -> None:
        self.script([{"text": "your token is hunter2"}, {"final": {"ok": True}}])
        session = self.session()
        session.submit("my password is hunter2")
        self.assertTrue(session.wait_for_idle(20))
        saved = self.dialog_path.read_text(encoding="utf-8")
        self.assertNotIn("hunter2", saved)
        self.assertNotIn("hunter2", self.output())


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
        self.assertIn("_", "".join(text for text, _styles in markup.inline(line)))
        wrapped = markup.wrap(markup.inline(line), 80)
        self.assertIn(
            "_", "".join(text for piece in wrapped for text, _styles in piece)
        )
        drawn = "\n".join(markup.render(held, 80, False))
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
