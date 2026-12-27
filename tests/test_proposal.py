"""A proposed file change, shown as diffs and confirmed inside the session.

The agent reports a proposal while the request runs and waits for the owner's
answer on the request's own input. The session shows one diff per affected
file with its counts before anything is applied, takes the decision from the
keyboard, delivers it as the answer to that proposal and carries on in the same
conversation.
"""

from __future__ import annotations

import io
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import interactive, screen, stream  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from tests.fake_daemon import close_session, start_daemon  # noqa: E402

STUB = Path(__file__).resolve().parent / "stream_engine.py"

# A proposal of two files, as the engine reports it: one file removes a line
# and adds two, the other only adds.
TWO_FILES = {
    "kind": "proposal",
    "id": "p-1",
    "files": [
        {
            "file": "src/app.py",
            "added": ["def main():", "    return 0"],
            "removed": ["print('hello')"],
        },
        {
            "file": "docs/readme.md",
            "diff": "@@ -1 +1,2 @@\n the title\n+the introduction\n",
        },
    ],
}


def labels(lang: str = "en"):
    """The session's own wording for the screen, as the session composes it."""
    return interactive._screen_labels(lang)


def message(key: str, lang: str = "en") -> str:
    """One of the session's own sentences, as it writes it."""
    return interactive.MESSAGES[key][lang]


def composition(lang: str = "en") -> screen.Composition:
    comp = screen.Composition(labels(lang))
    comp.set_work(["state: ready for the next message"])
    return comp


def wait_for(predicate, timeout: float = 20.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class ProposalEventTest(unittest.TestCase):
    """What one JSON object of the stream proposes."""

    def test_a_proposal_is_an_event_of_its_own(self) -> None:
        event = stream.classify(TWO_FILES)

        self.assertIsNotNone(event)
        self.assertEqual(event.kind, stream.PROPOSAL)
        self.assertEqual(event.data["id"], "p-1")
        self.assertEqual(
            [entry["name"] for entry in event.data["files"]],
            ["src/app.py", "docs/readme.md"],
        )

    def test_the_lines_of_a_file_keep_the_order_they_were_reported_in(self) -> None:
        event = stream.classify(TWO_FILES)
        rows = event.data["files"][0]["rows"]

        self.assertEqual(
            rows,
            [
                ["+", "def main():"],
                ["+", "    return 0"],
                ["-", "print('hello')"],
            ],
        )

    def test_a_unified_diff_is_read_as_its_added_and_removed_lines(self) -> None:
        event = stream.classify(
            {
                "kind": "diff",
                "files": [
                    {
                        "path": "src/b.py",
                        "diff": "--- a/src/b.py\n+++ b/src/b.py\n@@ -1 +1 @@\n"
                        "-old line\n+new line\n",
                    }
                ],
            }
        )

        self.assertEqual(
            event.data["files"][0]["rows"],
            [["-", "old line"], ["+", "new line"]],
        )

    def test_a_file_whose_lines_cannot_be_read_is_named_as_missing(self) -> None:
        event = stream.classify(
            {
                "kind": "proposal",
                "files": [
                    {"file": "src/c.py", "reason": "the change is binary"},
                    {"file": "src/d.py", "content": "a whole new file"},
                ],
            }
        )

        first, second = event.data["files"]
        self.assertEqual(first["missing"], "the change is binary")
        self.assertEqual(second["missing"], "")
        self.assertEqual(first["rows"], [])

    def test_a_proposal_without_file_changes_is_no_event(self) -> None:
        self.assertIsNone(stream.classify({"kind": "proposal", "files": []}))
        self.assertIsNone(stream.classify({"kind": "proposal"}))

    def test_an_action_is_still_an_action(self) -> None:
        event = stream.classify({"kind": "tool", "tool": "read_file", "target": "a.py"})

        self.assertEqual(event.kind, stream.ACTION)


class ProposalDrawingTest(unittest.TestCase):
    """The proposal as the owner reads it before deciding."""

    def proposal(self, files) -> screen.Item:
        return screen.Item(screen.PROPOSAL, {"id": "p-1", "files": files})

    def drawn(self, comp, files, width=80) -> str:
        return "\n".join(comp.item_lines(self.proposal(files), width))

    def test_each_file_is_one_named_diff(self) -> None:
        comp = composition()
        text = self.drawn(
            comp,
            [
                {"name": "src/app.py", "rows": [["+", "a"], ["-", "b"]]},
                {"name": "src/b.py", "rows": [["+", "c"]]},
            ],
        )

        self.assertIn("src/app.py", text)
        self.assertIn("src/b.py", text)
        self.assertLess(text.index("src/app.py"), text.index("src/b.py"))

    def test_added_and_removed_content_is_marked_without_colour(self) -> None:
        comp = composition()
        lines = comp.item_lines(
            self.proposal(
                [{"name": "src/app.py", "rows": [["+", "added line"], ["-", "gone line"]]}]
            ),
            80,
        )

        added = [line for line in lines if "added line" in line][0]
        removed = [line for line in lines if "gone line" in line][0]
        self.assertTrue(added.startswith(screen.DIFF_ADDED + " "), added)
        self.assertTrue(removed.startswith(screen.DIFF_REMOVED + " "), removed)
        self.assertNotIn("\x1b", "\n".join(lines))

    def test_the_counts_of_each_file_and_of_the_proposal_match_it(self) -> None:
        comp = composition()
        text = self.drawn(comp, stream.classify(TWO_FILES).data["files"], width=200)

        # The first file adds two lines and removes one, the second adds one.
        self.assertIn("src/app.py  +2 / -1", text)
        self.assertIn("docs/readme.md  +1 / -0", text)
        self.assertIn("2 file(s), +3 / -1 lines", text)
        self.assertIn("total: 2 file(s), +3 / -1 lines", text)

    def test_a_taller_diff_states_the_lines_it_does_not_show(self) -> None:
        comp = composition()
        rows = [["+", "line %d" % index] for index in range(40)]
        height = 24
        page = screen.diff_page_rows(height)
        compact = comp.item_lines(
            self.proposal([{"name": "big.py", "rows": rows}]), 80, height
        )

        self.assertNotIn("+ line 39", "\n".join(compact))
        shown = [line for line in compact if line.startswith("+ line")]
        hidden = [line for line in compact if "not shown" in line]
        self.assertEqual(len(hidden), 1, compact)
        self.assertIn("%d" % (40 - len(shown)), hidden[0])
        # The file's own diff — its header, its lines and its marker — fits
        # within one visible page of the main area.
        start = compact.index("big.py  +40 / -0")
        end = compact.index(hidden[0])
        self.assertLessEqual(end - start + 1, page, compact)
        self.assertLessEqual(len(shown), page, compact)

        whole = comp.proposal_file_lines(
            {"name": "big.py", "rows": rows}, 80, whole=True
        )
        self.assertIn("+ line 39", "\n".join(whole))
        self.assertNotIn("not shown", "\n".join(whole))

    def test_a_part_that_cannot_be_shown_is_named_instead_of_hidden(self) -> None:
        comp = composition()
        text = self.drawn(
            comp,
            [
                {"name": "src/app.py", "rows": [["+", "a"]]},
                {"name": "src/bin.dat", "rows": [], "missing": "the change is binary"},
            ],
            width=200,
        )

        self.assertIn("src/bin.dat", text)
        self.assertIn("the change is binary", text)

    def test_a_file_without_lines_this_session_can_read_says_so(self) -> None:
        comp = composition()
        text = self.drawn(
            comp, [{"name": "src/app.py", "rows": [], "missing": ""}], width=200
        )

        self.assertIn(message("proposal_missing_generic"), text)

    def test_the_session_wording_follows_the_owner_language(self) -> None:
        comp = composition("ru")
        text = self.drawn(
            comp, [{"name": "src/app.py", "rows": [["+", "added"], ["-", "removed"]]}]
        )

        self.assertIn(message("proposal_title", "ru"), text)
        self.assertIn(message("proposal_file_counts", "ru") % (1, 1), text)
        # The file name and the proposed lines stay exactly as they were given.
        for fragment in ("src/app.py", "+ added", "- removed"):
            self.assertIn(fragment, text)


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


class StreamCase(unittest.TestCase):
    """A session against a stand-in engine that proposes changes while it works."""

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

    def session(self, inp: str = ""):
        if self.previous is None:
            self.previous = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.env)
        self.out = RecordingOutput()
        session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            Session(self.home / "config" / "session.json"),
            self.out,
            io.StringIO(inp),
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

    def propose(self):
        """A request that proposes the two files and waits for the answer."""
        self.script(
            [
                {"text": "I will change two files. "},
                {"proposal": TWO_FILES},
                {"await_answer": True},
                {"text": "the change is applied"},
                {"final": {"ok": True}},
            ]
        )


class LiveProposalTest(StreamCase):
    def test_the_answer_and_the_named_diffs_stay_on_screen(self) -> None:
        self.propose()
        session = self.session()
        session.submit("change those two files")

        self.assertTrue(wait_for(lambda: "src/app.py" in self.screen(session)))
        shown = self.screen(session)
        # The answer that was produced before the proposal stays on screen.
        self.assertIn("I will change two files.", shown)
        self.assertIn("docs/readme.md", shown)
        self.assertIn("+ the introduction", shown)
        self.assertIn("- print('hello')", shown)
        self.assertIn("decide:", shown)
        # Nothing is applied while the proposal waits.
        self.assertEqual(self.answers(), [])
        self.assertEqual(session.pending_proposal()["id"], "p-1")

    def test_the_decision_is_taken_with_one_key_and_the_session_continues(self) -> None:
        self.propose()
        session = self.session()
        session.submit("change those two files")
        self.assertTrue(wait_for(lambda: "src/app.py" in self.screen(session)))

        session.dispatch(Key("char", "a"))
        self.assertTrue(wait_for(lambda: self.answers() != []), self.output())
        self.assertEqual(self.answers(), [{"proposal": "p-1", "decision": "accept"}])

        self.assertTrue(session.wait_for_idle(20))
        shown = self.screen(session)
        self.assertIn(message("decision_accepted") % 2, self.screen(session, 200))
        # The same conversation carries on with the agent's next activity.
        self.assertIn("the change is applied", shown)
        self.assertIsNone(session.pending_proposal())
        self.assertNotIn("decide:", shown)

    def test_the_conversation_continues_after_the_whole_diff_is_asked_for(self) -> None:
        self.propose()
        session = self.session()
        session.submit("change those two files")
        self.assertTrue(wait_for(lambda: "src/app.py" in self.screen(session)))
        session.dispatch(Key("char", "a"))
        self.assertTrue(session.wait_for_idle(20))

        # The whole diff, asked for after the turn ended, is written below what
        # was already shown, and the next message is shown after it.
        session.dispatch(Key("action-details"))
        self.script([{"text": "the next answer"}, {"final": {"ok": True}}])
        session.submit("what next")
        self.assertTrue(session.wait_for_idle(20))
        self.assertIn("the next answer", self.output())

    def test_a_rejection_is_delivered_and_reads_differently(self) -> None:
        self.propose()
        session = self.session()
        session.submit("change those two files")
        self.assertTrue(wait_for(lambda: "src/app.py" in self.screen(session)))

        session.dispatch(Key("char", "r"))
        self.assertTrue(wait_for(lambda: self.answers() != []), self.output())
        self.assertEqual(self.answers(), [{"proposal": "p-1", "decision": "reject"}])

        self.assertTrue(session.wait_for_idle(20))
        shown = self.screen(session)
        self.assertIn(message("decision_rejected") % 2, self.screen(session, 200))
        self.assertIn("nothing was applied", shown)
        self.assertNotIn(
            message("decision_accepted") % 2, self.screen(session, 200)
        )

    def test_the_decision_stays_with_its_proposal_after_a_restart(self) -> None:
        self.propose()
        session = self.session()
        session.submit("change those two files")
        self.assertTrue(wait_for(lambda: "src/app.py" in self.screen(session)))

        session.dispatch(Key("char", "a"))
        self.assertTrue(session.wait_for_idle(20))
        kept = [
            item
            for block in session.transcript.load()
            for item in block.items
            if item.kind == screen.PROPOSAL
        ]
        self.assertEqual([item.data.get("decision") for item in kept], ["accept"])

        # The restored conversation continues with the change and the decision
        # it was given, not with the proposal alone.
        self.script([{"text": "the next answer"}, {"final": {"ok": True}}])
        restored = self.session()
        restored.submit("what next")
        self.assertTrue(restored.wait_for_idle(20))
        request = self.said()[-1]
        self.assertIn("proposes changes to: src/app.py, docs/readme.md", request)
        self.assertIn("[accept]", request)

    def test_typed_text_never_reaches_the_agent_while_the_decision_waits(self) -> None:
        self.propose()
        session = self.session()
        session.submit("change those two files")
        self.assertTrue(wait_for(lambda: "src/app.py" in self.screen(session)))

        for character in "next thought":
            session.dispatch(Key("char", character))
        session.dispatch(Key("enter"))
        self.assertEqual(session.composer.text(), "")
        self.assertEqual(self.said(), ["change those two files"])
        self.assertIsNotNone(session.pending_proposal())

        # A detached screen key changes nothing while the decision waits.
        session.dispatch(Key("page-up"))
        session.dispatch(Key("dialog-bottom"))
        self.assertEqual(self.said(), ["change those two files"])
        self.assertIsNotNone(session.pending_proposal())

        session.dispatch(Key("char", "a"))
        self.assertTrue(session.wait_for_idle(20))
        self.assertEqual(len(self.answers()), 1)

    def test_the_whole_diff_of_a_tall_proposal_is_one_key_away(self) -> None:
        tall = {
            "kind": "proposal",
            "id": "p-2",
            "files": [
                {
                    "file": "src/huge.py",
                    "added": ["added %d" % index for index in range(40)],
                    "removed": ["removed %d" % index for index in range(10)],
                }
            ],
        }
        self.script(
            [
                {"proposal": tall},
                {"await_answer": True},
                {"text": "done"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("change the big file")
        self.assertTrue(wait_for(lambda: "src/huge.py" in self.screen(session)))

        compact = self.screen(session)
        self.assertNotIn("added 39", compact)
        self.assertIn("not shown", compact)

        session.dispatch(Key("action-details"))
        self.assertIn("added 39", self.screen(session))
        self.assertIsNotNone(session.pending_proposal())

        # The whole diff is written once; asking again does not write it twice.
        once = self.output().count("added 39")
        session.dispatch(Key("action-details"))
        self.assertEqual(self.output().count("added 39"), once)

        session.dispatch(Key("char", "a"))
        self.assertTrue(session.wait_for_idle(20))


class UndecidedProposalTest(StreamCase):
    def test_cancelling_the_prompt_applies_nothing_and_keeps_the_session(self) -> None:
        self.propose()
        session = self.session()
        session.submit("change those two files")
        self.assertTrue(wait_for(lambda: "src/app.py" in self.screen(session)))

        session.dispatch(Key("escape"))
        self.assertTrue(session.wait_for_idle(20))
        self.assertEqual(self.answers(), [])
        shown = self.screen(session)
        self.assertIn(message("decision_cancelled"), self.screen(session, 200))
        self.assertFalse(session.leave_requested)

        self.script([{"text": "the next answer"}, {"final": {"ok": True}}])
        session.submit("try something else")
        self.assertTrue(session.wait_for_idle(20))
        self.assertIn("the next answer", self.screen(session))
        first, second = self.said()
        self.assertEqual(first, "change those two files")
        self.assertTrue(second.startswith("try something else\n\n"))
        self.assertIn("you: change those two files", second)

    def test_interrupting_the_prompt_applies_nothing(self) -> None:
        self.propose()
        session = self.session()
        session.submit("change those two files")
        self.assertTrue(wait_for(lambda: "src/app.py" in self.screen(session)))

        session.interrupt()
        self.assertTrue(session.wait_for_idle(20))
        self.assertEqual(self.answers(), [])
        self.assertIn(message("decision_cancelled"), self.screen(session, 200))
        self.assertIsNone(session.pending_proposal())

    def test_a_decision_that_cannot_be_delivered_is_not_an_acceptance(self) -> None:
        session = self.session()
        session.composition.add_answer()
        session.offer_proposal(
            {"id": "p-9", "files": [{"name": "a.py", "rows": [["+", "a"]]}]}
        )
        session.decide(True)

        shown = self.screen(session)
        self.assertIn("could not be delivered", shown)
        self.assertNotIn(
            message("decision_accepted") % 1, self.screen(session, 200)
        )
        self.assertIsNone(session.pending_proposal())
        self.assertFalse(session.leave_requested)

    def test_an_error_answer_does_not_mark_the_proposal_accepted(self) -> None:
        self.script(
            [
                {"proposal": TWO_FILES},
                {"await_answer": True},
                {"exit": 3, "stderr": "the engine is down"},
            ]
        )
        session = self.session()
        session.submit("change those two files")
        self.assertTrue(wait_for(lambda: "src/app.py" in self.screen(session)))

        session.dispatch(Key("char", "a"))
        self.assertTrue(session.wait_for_idle(20))
        shown = self.screen(session)
        self.assertIn("the engine is down", " ".join(shown.split()))
        self.assertIn(message("decision_error_after"), self.screen(session, 200))
        self.assertIn("nothing was applied", shown)
        self.assertFalse(session.leave_requested)
        self.assertIsNone(session.pending_proposal())

        self.script([{"text": "the next answer"}, {"final": {"ok": True}}])
        session.submit("try again")
        self.assertTrue(session.wait_for_idle(20))
        self.assertIn("the next answer", self.screen(session))

    def test_an_error_before_the_decision_is_stated_as_undecided(self) -> None:
        self.script(
            [
                {"proposal": TWO_FILES},
                {"exit": 3, "stderr": "the engine is down"},
            ]
        )
        session = self.session()
        session.submit("change those two files")
        self.assertTrue(session.wait_for_idle(20))
        shown = self.screen(session)
        self.assertIn(message("decision_error_undecided"), self.screen(session, 200))
        self.assertEqual(self.answers(), [])
        self.assertIsNone(session.pending_proposal())

    def test_a_proposal_without_file_changes_asks_nothing(self) -> None:
        self.script(
            [
                {"proposal": {"kind": "proposal", "id": "p-3", "files": []}},
                {"text": "nothing to change"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("look at the files")
        self.assertTrue(session.wait_for_idle(20))
        shown = self.screen(session)
        self.assertIn("nothing to change", shown)
        self.assertNotIn("decide:", shown)
        self.assertNotIn(message("proposal_title"), shown)


class EndingDuringDecisionTest(StreamCase):
    def test_ending_the_session_while_the_decision_waits_applies_nothing(self) -> None:
        self.propose()
        session = self.session("change those two files\n")

        started = time.monotonic()
        code = session.run()
        elapsed = time.monotonic() - started

        self.assertEqual(code, 0)
        # The session ends without waiting for a decision it can no longer
        # receive: no answer is sent, so nothing is applied.
        self.assertLess(elapsed, 20.0)
        self.assertEqual(self.answers(), [])
        shown = "\n".join(session.composition.conversation(200))
        self.assertIn(message("decision_ended"), shown)
        self.assertNotIn("the change is applied", shown)
        self.assertNotIn(message("decision_accepted") % 2, shown)


class LargeProposalTest(StreamCase):
    def test_the_decision_is_reachable_before_every_line_is_shown(self) -> None:
        files = [
            {
                "file": "src/file%03d.py" % index,
                "added": ["added line %d of file %d" % (row, index) for row in range(30)],
                "removed": ["removed line %d of file %d" % (row, index) for row in range(5)],
            }
            for index in range(40)
        ]
        self.script(
            [
                {"proposal": {"kind": "proposal", "id": "p-4", "files": files}},
                {"await_answer": True},
                {"text": "done"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("change every file")
        self.assertTrue(
            wait_for(lambda: "src/file039.py" in self.screen(session)),
            self.screen(session),
        )
        self.assertIn("src/file000.py", "\n".join(session.composition.conversation(80)))

        # The screen stays bounded and shows the preview plus its stated
        # remainder, and the decision is offered.
        lines, _cursor = session.composition.frame(40, 24, "", interactive.PROMPT, 0)
        self.assertLessEqual(len(lines), 24)
        self.assertIn("decide:", "\n".join(lines))

        session.dispatch(Key("char", "a"))
        self.assertTrue(wait_for(lambda: self.answers() != []), self.output())
        self.assertTrue(session.wait_for_idle(30))
        self.assertIn(
            message("decision_accepted") % 40, self.screen(session, 200)
        )


class LanguageTest(StreamCase):
    def test_the_labels_follow_the_owner_while_the_content_stays_as_given(self) -> None:
        self.propose()
        session = self.session()
        session.submit("поменяй те два файла, пожалуйста")
        self.assertTrue(wait_for(lambda: "src/app.py" in self.screen(session)))

        shown = self.screen(session)
        self.assertIn(message("proposal_title", "ru"), shown)
        self.assertIn(message("decision_hint", "ru"), self.screen(session, 200))
        for fragment in ("src/app.py", "+ def main():", "- print('hello')"):
            self.assertIn(fragment, shown)
        self.assertNotIn(message("proposal_title", "en"), shown)

        session.dispatch(Key("char", "a"))
        self.assertTrue(session.wait_for_idle(20))
        self.assertIn(
            message("decision_accepted", "ru") % 2, self.screen(session, 200)
        )


class ScriptedRunTest(unittest.TestCase):
    """A run without an interactive terminal asks nothing and waits for nothing."""

    def test_a_scripted_request_is_never_asked_to_decide(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            script = home / "engine.py"
            script.write_text(
                "import json\n"
                "import sys\n"
                "argv = sys.argv[1:]\n"
                "if argv[:1] == ['version']:\n"
                "    print(json.dumps({'ok': True, 'version': '0.1.1'}))\n"
                "    raise SystemExit(0)\n"
                "print(json.dumps({'ok': True}))\n",
                encoding="utf-8",
            )
            launcher = home / "forgel"
            launcher.write_text(
                '#!/bin/sh\nexec %s %s "$@"\n'
                % (shlex.quote(sys.executable), shlex.quote(str(script))),
                encoding="utf-8",
            )
            launcher.chmod(
                launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
            )

            def handler(request):
                if request.name != "say":
                    return False
                request.output(
                    {
                        "kind": "proposal",
                        "id": "p-1",
                        "files": [{"file": "a.py", "added": ["a"], "removed": ["b"]}],
                    }
                )
                if request.answerable:
                    request.need_input()
                    request.read_input()
                request.result({"ok": True, "reply": "nothing was applied"})
                return True

            daemon = start_daemon(self, home / "engine-home", handler=handler)
            env = dict(os.environ)
            env["FORGEL_ENGINE"] = str(launcher)
            env["FORGEL_CODE_HOME"] = str(home / "config")
            env["FORGEL_HOME"] = str(daemon.home)

            completed = subprocess.run(
                [sys.executable, "-m", "forgel_code", "say", "change the file"],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                stdin=subprocess.DEVNULL,
                timeout=60,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertNotIn("decide:", completed.stdout)
            self.assertNotIn("accept", completed.stdout)


if __name__ == "__main__":
    unittest.main()
