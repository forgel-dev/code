"""The conversation survives the session and continues in the same context.

The client is opened twice in the same working place against the same stand-in
engine: what the first run held must be there in the second, in its order and
appearance, must reach the agent with the next message, and must never carry a
turn of another working place.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import stat
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import interactive, markup  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.screen import (  # noqa: E402
    ACTION,
    ACTION_DONE,
    DONE,
    INTERRUPTED,
    NOTICE,
    PROPOSAL,
    TEXT,
    Block,
    Composition,
    Item,
)
from forgel_code.session import Session  # noqa: E402
from forgel_code.transcript import Transcript, place_key  # noqa: E402
from tests.fake_daemon import close_session, start_daemon  # noqa: E402

# The stand-in answers like the engine's machine-readable form. ``say`` answers
# with the scripted reply of that position and reports the text as it arrives;
# every command and every request text is appended to ``CONVERSATION_LOG``.
STUB_ENGINE = textwrap.dedent(
    """\
    import json
    import os
    import sys
    import time

    argv = sys.argv[1:]
    command = argv[0] if argv else ""
    log = os.environ.get("CONVERSATION_LOG")
    if log:
        record = {"command": command}
        if command == "say":
            record["text"] = argv[argv.index("--text") + 1]
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + chr(10))

    def emit(payload):
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + chr(10))
        sys.stdout.flush()

    def replies():
        path = os.environ.get("CONVERSATION_REPLIES")
        if not path:
            return []
        try:
            with open(path, encoding="utf-8") as handle:
                loaded = json.load(handle)
        except (OSError, ValueError):
            return []
        return loaded if isinstance(loaded, list) else []

    def said_so_far():
        if not log:
            return 0
        with open(log, encoding="utf-8") as handle:
            return sum(
                1
                for line in handle
                if line.strip() and json.loads(line).get("command") == "say"
            )

    if command == "version":
        emit({"ok": True, "kind": "version", "text": "0.1.1", "version": "0.1.1"})
    elif command == "tasks":
        emit({"ok": True, "tasks": [{"id": "t-1", "state": "ready", "title": "a task"}]})
    elif command == "status":
        emit({"ok": True, "release": {"version": "0.1.1", "state": "open"}})
    elif command == "say":
        scripted = replies()
        position = said_so_far() - 1
        answer = scripted[position] if position < len(scripted) else {}
        for action in answer.get("actions") or []:
            emit(dict(action))
        for piece in answer.get("pieces") or [answer.get("reply", "the agent answered")]:
            emit({"kind": "text", "text": piece})
        proposal = answer.get("proposal")
        if proposal:
            # The request stays open until the owner answers on its own input.
            emit(dict(proposal))
            line = sys.stdin.readline() if sys.stdin is not None else ""
            try:
                recorded = json.loads(line)
            except ValueError:
                recorded = line
            answers = os.environ.get("CONVERSATION_ANSWERS")
            if answers:
                with open(answers, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps(recorded, ensure_ascii=False) + chr(10))
        if answer.get("sleep") is not None:
            time.sleep(float(answer["sleep"]))
        emit({"ok": True})
    else:
        emit({"ok": True, "reply": "done"})
    """
)


def wait_for(predicate, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class ConversationCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin_dir = self.home / "bin"
        self.bin_dir.mkdir()
        stub = self.bin_dir / "conversation_stub.py"
        stub.write_text(STUB_ENGINE, encoding="utf-8")
        self.engine_path = self.bin_dir / "forgel"
        self.engine_path.write_text(
            '#!/bin/sh\nexec %s %s "$@"\n'
            % (shlex.quote(sys.executable), shlex.quote(str(stub))),
            encoding="utf-8",
        )
        self.engine_path.chmod(
            self.engine_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        )
        self.log = self.home / "argv.log"
        self.answers_log = self.home / "answers.log"
        self.replies_file = self.home / "replies.json"
        self.write_replies([])
        self.store = Session(self.home / "config" / "session.json")
        # The working place these sessions are held in. It is named here so the
        # suite never depends on the directory the tests happen to run in.
        self.place = str(self.home / "workspace")
        self.daemon = start_daemon(self, self.home / "engine-home")
        self.env = dict(os.environ)
        self.env.update(
            {
                "CONVERSATION_LOG": str(self.log),
                "CONVERSATION_REPLIES": str(self.replies_file),
                "CONVERSATION_ANSWERS": str(self.answers_log),
                "FORGEL_CODE_HOME": str(self.home / "config"),
                "FORGEL_ENGINE": str(self.engine_path),
                "FORGEL_HOME": str(self.daemon.home),
            }
        )
        self.daemon.env = self.env
        self.previous = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.env)
        self.addCleanup(self.restore_environment)
        self.out = io.StringIO()

    def restore_environment(self) -> None:
        os.environ.clear()
        os.environ.update(self.previous)

    def write_replies(self, replies) -> None:
        self.replies_file.write_text(json.dumps(replies), encoding="utf-8")

    def session(self, inp: str = "", place=None):
        session = interactive.InteractiveSession(
            Engine(str(self.engine_path)),
            self.store,
            self.out,
            io.StringIO(inp),
            place=self.place if place is None else place,
        )
        self.addCleanup(close_session, session)
        return session

    def keep_turns(self, turns, place=None) -> Transcript:
        """Seed the conversation of this place as an earlier run left it."""
        transcript = Transcript(
            self.store.path.parent / "conversations",
            self.place if place is None else place,
        )
        transcript.sync(turns)
        return transcript

    def calls(self):
        if not self.log.exists():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def requests(self):
        return [call["text"] for call in self.calls() if call["command"] == "say"]

    def answers(self):
        if not self.answers_log.exists():
            return []
        return [
            json.loads(line)
            for line in self.answers_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def notes(self, session):
        """The session's own wording kept in the conversation so far."""
        return [
            item.data.get("text")
            for block in session.composition.blocks
            for item in block.items
            if item.kind == NOTICE
        ]

    def restored_text(self, session, width: int = 80) -> str:
        return "\n".join(
            line
            for line in session.composition.conversation(width)
        )


class RestoreTest(ConversationCase):
    def test_the_earlier_exchanges_come_back_in_order_and_once(self) -> None:
        self.write_replies(
            [
                {"reply": "the first answer"},
                {"reply": "the second answer"},
                {"reply": "the third answer"},
            ]
        )
        first_run = self.session()
        for message in ("the first question", "the second question", "the third question"):
            first_run.submit(message)
            self.assertTrue(first_run.wait_for_idle(30))

        second_run = self.session()
        shown = self.restored_text(second_run)
        for turn in (
            "the first question",
            "the first answer",
            "the second question",
            "the second answer",
            "the third question",
            "the third answer",
        ):
            self.assertEqual(shown.count(turn), 1, turn)
            self.assertIn(turn, shown)
        self.assertLess(shown.index("the first answer"), shown.index("the second question"))
        self.assertLess(shown.index("the second answer"), shown.index("the third question"))

    def test_the_client_start_shows_the_conversation_without_being_asked(self) -> None:
        self.write_replies([{"reply": "the first answer"}])
        first_run = self.session()
        first_run.submit("the first question")
        self.assertTrue(first_run.wait_for_idle(30))

        self.out.seek(0)
        self.out.truncate(0)
        second_run = self.session()
        second_run.run()
        shown = self.out.getvalue()
        self.assertIn("the first question", shown)
        self.assertIn("the first answer", shown)
        self.assertLess(shown.index("the first question"), shown.index("the first answer"))

    def test_the_session_opens_the_conversation_of_its_own_working_place(self) -> None:
        self.write_replies([{"reply": "the first answer"}])
        first_run = self.session()
        first_run.submit("the first question")
        self.assertTrue(first_run.wait_for_idle(30))

        # The session named the working place it is held in and kept the turns
        # there; the transcript is not left without a place to write to.
        conversations = self.store.path.parent / "conversations"
        self.assertEqual(first_run.transcript.place, os.path.abspath(self.place))
        self.assertEqual(
            first_run.transcript.path,
            conversations / (place_key(os.path.abspath(self.place)) + ".jsonl"),
        )
        kept = [
            json.loads(line)
            for line in first_run.transcript.path.read_text(
                encoding="utf-8"
            ).splitlines()
            if line.strip()
        ]
        self.assertEqual(kept[0]["place"], os.path.abspath(self.place))
        self.assertEqual([record["role"] for record in kept[1:]], ["owner", "agent"])

        # A session that is not told its place works in the directory the
        # client was started in, so that place is the one it keeps.
        plain = interactive.InteractiveSession(
            Engine(str(self.engine_path)), self.store, self.out, io.StringIO("")
        )
        self.assertEqual(plain.transcript.place, os.getcwd())

        # Another working place starts empty; the first one still finds its own
        # conversation and continues it.
        elsewhere = str(self.home / "another-place")
        other = self.session(place=elsewhere)
        self.assertEqual(other.composition.blocks, [])
        restored = self.session()
        self.assertEqual(
            [block.text for block in restored.composition.blocks if block.role == "owner"],
            ["the first question"],
        )

    def test_an_abrupt_end_keeps_every_completed_exchange(self) -> None:
        self.write_replies(
            [
                {"reply": "the first answer"},
                {"reply": "the second answer"},
                {"reply": "the third answer"},
            ]
        )
        first_run = self.session()
        first_run.submit("the first question")
        self.assertTrue(first_run.wait_for_idle(30))
        first_run.submit("the second question")
        self.assertTrue(first_run.wait_for_idle(30))

        # A turn that was still being written when the client ended: the line
        # has no line break and no closing brace.
        path = first_run.transcript.path
        with open(path, "a", encoding="utf-8") as handle:
            handle.write('{"role": "owner", "text": "a turn that was cut sh')

        second_run = self.session()
        blocks = second_run.composition.blocks
        self.assertEqual(
            [block.text for block in blocks if block.role == "owner"],
            ["the first question", "the second question"],
        )
        self.assertIn("the first answer", self.restored_text(second_run))

        # Continuing the restored conversation still keeps every exchange, and
        # the turn that was cut short is not a completed turn of it.
        second_run.submit("the third question")
        self.assertTrue(second_run.wait_for_idle(30))
        third_run = self.session()
        self.assertEqual(
            [block.text for block in third_run.composition.blocks if block.role == "owner"],
            ["the first question", "the second question", "the third question"],
        )
        for turn in ("the first answer", "the second answer", "the third answer"):
            self.assertEqual(self.restored_text(third_run).count(turn), 1, turn)

    def test_keeping_the_conversation_never_duplicates_a_turn(self) -> None:
        self.write_replies([{"reply": "the first answer"}])
        session = self.session()
        session.submit("the first question")
        self.assertTrue(session.wait_for_idle(30))
        for _ in range(5):
            session.keep()
        lines = session.transcript.path.read_text(encoding="utf-8").splitlines()
        # The place, the owner's message and the answer, each once.
        self.assertEqual(len(lines), 3)


class ContinuityTest(ConversationCase):
    def test_a_second_message_in_one_session_continues_the_first_exchange(self) -> None:
        self.write_replies([{"reply": "the first answer"}, {"reply": "the second answer"}])
        session = self.session()
        session.submit("the first question")
        self.assertTrue(session.wait_for_idle(30))
        session.submit("the follow-up")
        self.assertTrue(session.wait_for_idle(30))

        # The first message opened the conversation: nothing came before it.
        self.assertEqual(self.requests()[0], "the first question")
        # The second one is answered from the first exchange, in the order the
        # two turns happened, while its own message travels first and whole.
        request = self.requests()[-1]
        self.assertTrue(request.startswith("the follow-up"))
        self.assertIn("you: the first question", request)
        self.assertIn("agent: the first answer", request)
        self.assertLess(
            request.index("you: the first question"),
            request.index("agent: the first answer"),
        )
        # Both turns stay in view in the session, in their order, each once.
        shown = self.restored_text(session)
        self.assertEqual(shown.count("the first question"), 1)
        self.assertEqual(shown.count("the first answer"), 1)
        self.assertLess(shown.index("the first question"), shown.index("the first answer"))
        self.assertLess(shown.index("the first answer"), shown.index("the follow-up"))

    def test_an_action_of_an_earlier_answer_travels_within_the_same_session(self) -> None:
        self.write_replies(
            [
                {
                    "reply": "I read it.",
                    "actions": [
                        {
                            "kind": "action",
                            "tool": "read_file",
                            "target": "src/app.py",
                            "state": "running",
                            "id": "a-1",
                        },
                        {
                            "kind": "action",
                            "tool": "read_file",
                            "target": "src/app.py",
                            "state": "failed",
                            "reason": "no such file",
                            "id": "a-1",
                        },
                    ],
                },
                {"reply": "so it is"},
            ]
        )
        session = self.session()
        session.submit("read the file")
        self.assertTrue(session.wait_for_idle(30))
        session.submit("and now")
        self.assertTrue(session.wait_for_idle(30))
        request = self.requests()[-1]
        # What the agent did while answering the first message is still part of
        # what the next message is answered from, with its result.
        self.assertTrue(request.startswith("and now"))
        self.assertIn("action: read_file src/app.py [failed] no such file", request)
        self.assertIn("I read it.", request)
        self.assertLess(
            request.index("you: read the file"),
            request.index("action: read_file src/app.py"),
        )

    def test_a_decision_taken_in_the_session_travels_with_the_next_message(self) -> None:
        self.write_replies(
            [
                {
                    "reply": "here is the change",
                    "proposal": {
                        "kind": "proposal",
                        "id": "p-1",
                        "files": [
                            {"file": "src/app.py", "added": ["a line"], "removed": ["an old line"]}
                        ],
                    },
                },
                {"reply": "so it is"},
            ]
        )
        session = self.session()
        session.submit("change the file")
        self.assertTrue(
            wait_for(lambda: session.pending_proposal() is not None),
            "the proposed change was never offered for a decision",
        )
        session.decide(True)
        self.assertTrue(session.wait_for_idle(30))
        self.assertEqual(
            self.answers(), [{"proposal": "p-1", "decision": "accept"}]
        )

        session.submit("and now")
        self.assertTrue(session.wait_for_idle(30))
        request = self.requests()[-1]
        self.assertTrue(request.startswith("and now"))
        # The proposal and the decision taken on it are still part of what the
        # next message is answered from.
        self.assertIn(
            "proposes changes to: src/app.py (+1 -1) [accept]", request
        )
        self.assertLess(
            request.index("you: change the file"),
            request.index("proposes changes to:"),
        )

    def test_the_owner_is_told_how_many_earlier_turns_were_left_out(self) -> None:
        self.keep_turns(
            [
                turn
                for index in range(400)
                for turn in (
                    Block("owner", text=("question %03d " % index) + "x" * 200),
                    Block(
                        "agent",
                        items=[Item(TEXT, {"text": ("answer %03d " % index) + "y" * 200})],
                        state=DONE,
                    ),
                )
            ]
        )
        session = self.session()
        session.submit("the next message")
        self.assertTrue(session.wait_for_idle(30))
        request = self.requests()[-1]
        self.assertTrue(request.startswith("the next message"))
        left_out = int(
            re.search(r"(\d+) earlier turn\(s\)", request).group(1)
        )
        self.assertGreater(left_out, 0)
        # The owner is told the same number the agent is: the picture the answer
        # relies on is incomplete, and by how much.
        self.assertIn(
            interactive._message("earlier_left_out", "en") % left_out,
            self.notes(session),
        )

    def test_a_message_too_large_for_the_turns_is_whole_and_still_counted(self) -> None:
        self.keep_turns(
            [
                Block("owner", text="an earlier question"),
                Block(
                    "agent",
                    items=[Item(TEXT, {"text": "an earlier answer"})],
                    state=DONE,
                ),
            ]
        )
        message = "a very long message " * 8000
        self.assertGreater(len(message.encode("utf-8")), interactive.CONTEXT_BUDGET_BYTES)
        session = self.session()
        session.submit(message)
        self.assertTrue(session.wait_for_idle(30))
        # No room is taken from the message: it travels exactly as written, and
        # the two turns it could not carry are stated to the owner.
        self.assertEqual(self.requests()[-1], message)
        self.assertIn(
            interactive._message("earlier_left_out", "en") % 2,
            self.notes(session),
        )

    def test_the_next_message_carries_the_earlier_dialogue_in_order(self) -> None:
        self.write_replies([{"reply": "the first answer"}])
        first_run = self.session()
        first_run.submit("the first question")
        self.assertTrue(first_run.wait_for_idle(30))

        second_run = self.session()
        second_run.submit("the follow-up")
        self.assertTrue(second_run.wait_for_idle(30))
        request = self.requests()[-1]
        self.assertTrue(request.startswith("the follow-up"))
        self.assertLess(request.index("you: the first question"), request.index("agent: the first answer"))
        self.assertIn("the first question", request)
        self.assertIn("the first answer", request)

    def test_the_owner_text_is_carried_and_restored_unaltered(self) -> None:
        message = "первая строка\nвторая строка\n" + ("очень длинное сообщение " * 300)
        self.assertGreater(len(message), 5000)
        self.write_replies([{"reply": "принято"}])
        first_run = self.session()
        first_run.submit(message)
        self.assertTrue(first_run.wait_for_idle(30))

        second_run = self.session()
        owner = [block for block in second_run.composition.blocks if block.role == "owner"]
        self.assertEqual([block.text for block in owner], [message])
        second_run.submit("и что дальше")
        self.assertTrue(second_run.wait_for_idle(30))
        request = self.requests()[-1]
        self.assertTrue(request.startswith("и что дальше"))
        self.assertIn(message, request)

    def test_the_actions_and_decisions_of_the_conversation_travel_with_it(self) -> None:
        self.keep_turns(
            [
                Block("owner", text="change the file"),
                Block(
                    "agent",
                    items=[
                        Item(TEXT, {"text": "here is the change"}),
                        Item(
                            ACTION,
                            {
                                "name": "write",
                                "target": "src/app.py",
                                "outcome": ACTION_DONE,
                            },
                        ),
                        Item(
                            PROPOSAL,
                            {
                                "id": "p-1",
                                "decision": "accept",
                                "files": [
                                    {"name": "src/app.py", "rows": [["+", "a line"]]}
                                ],
                            },
                        ),
                    ],
                    state=DONE,
                ),
            ]
        )
        session = self.session()
        session.submit("and now")
        self.assertTrue(session.wait_for_idle(30))
        request = self.requests()[-1]
        self.assertTrue(request.startswith("and now"))
        self.assertIn("action: write src/app.py [done]", request)
        self.assertIn("proposes changes to: src/app.py (+1 -0) [accept]", request)
        self.assertLess(
            request.index("here is the change"), request.index("action: write")
        )
        self.assertLess(
            request.index("action: write"), request.index("proposes changes to:")
        )

    def test_a_long_conversation_still_travels_in_one_request(self) -> None:
        self.keep_turns(
            [
                turn
                for index in range(400)
                for turn in (
                    Block("owner", text=("question %03d " % index) + "x" * 200),
                    Block(
                        "agent",
                        items=[Item(TEXT, {"text": ("answer %03d " % index) + "y" * 200})],
                        state=DONE,
                    ),
                )
            ]
        )
        session = self.session()
        session.submit("the next message")
        self.assertTrue(session.wait_for_idle(30))
        request = self.requests()[-1]
        # The whole dialogue is longer than one request can hold: the message
        # still travels whole and the turns nearest it come with it.
        self.assertTrue(request.startswith("the next message"))
        self.assertLessEqual(
            len(request.encode("utf-8")), interactive.CONTEXT_BUDGET_BYTES
        )
        self.assertIn("answer 399", request)
        self.assertNotIn("answer 000", request)
        self.assertIn("are not carried here", request)
        self.assertLess(request.index("you: question 399"), request.index("answer 399"))

    def test_a_large_message_travels_whole_before_the_earlier_turns(self) -> None:
        self.keep_turns(
            [
                Block("owner", text="an earlier question"),
                Block(
                    "agent",
                    items=[Item(TEXT, {"text": "an earlier answer"})],
                    state=DONE,
                ),
            ]
        )
        message = "a large message " * 4000
        self.assertGreater(len(message.encode("utf-8")), 60000)
        session = self.session()
        session.submit(message)
        self.assertTrue(session.wait_for_idle(30))
        request = self.requests()[-1]
        self.assertTrue(request.startswith(message))
        self.assertLessEqual(
            len(request.encode("utf-8")), interactive.CONTEXT_BUDGET_BYTES
        )

    def test_turns_of_another_working_place_never_take_part(self) -> None:
        self.keep_turns(
            [
                Block("owner", text="a message of another place"),
                Block(
                    "agent",
                    items=[Item(TEXT, {"text": "an answer of another place"})],
                    state=DONE,
                ),
            ],
            place=str(self.home / "another-place"),
        )

        session = self.session()
        self.assertEqual(session.composition.blocks, [])
        session.submit("a message of this place")
        self.assertTrue(session.wait_for_idle(30))
        request = self.requests()[-1]
        self.assertEqual(request, "a message of this place")
        self.assertNotIn("another place", request)

    def test_a_kept_conversation_carries_no_secret(self) -> None:
        self.write_replies([{"reply": "noted"}])
        session = self.session()
        session.submit("my token is abc123")
        self.assertTrue(session.wait_for_idle(30))
        kept = session.transcript.path.read_text(encoding="utf-8")
        self.assertNotIn("abc123", kept)

        restored = self.session()
        self.assertEqual(restored.composition.blocks[0].text, "my token is [redacted]")


class InterruptionTest(ConversationCase):
    def interrupted_run(self, replies=None):
        self.write_replies(
            replies or [{"reply": "the shown part", "sleep": 10.0}]
        )
        session = self.session()
        session.submit("write it")
        self.assertTrue(
            wait_for(
                lambda: any(
                    item.kind == TEXT and "the shown part" in item.data.get("text", "")
                    for block in session.composition.blocks
                    for item in block.items
                )
            )
        )
        session.interrupt()
        self.assertTrue(session.wait_for_idle(30))
        return session

    def test_an_interrupted_reply_is_kept_and_marked(self) -> None:
        session = self.interrupted_run()
        answer = session.composition.blocks[-1]
        self.assertEqual(answer.state, INTERRUPTED)
        self.assertIn("the shown part", self.restored_text(session))
        self.assertIn("(interrupted", self.restored_text(session))

    def test_the_following_message_continues_from_the_part_that_arrived(self) -> None:
        session = self.interrupted_run(
            [
                {"reply": "the shown part", "sleep": 10.0},
                {"reply": "the next answer"},
            ]
        )
        session.submit("carry on")
        self.assertTrue(session.wait_for_idle(30))
        request = self.requests()[-1]
        # The part that was already delivered is part of the conversation the
        # next message is answered from, and it is there as interrupted.
        self.assertTrue(request.startswith("carry on"))
        self.assertIn("agent: the shown part", request)
        self.assertIn("(interrupted", request)
        self.assertIn("the next answer", self.restored_text(session))

    def test_the_interruption_survives_a_restart_and_the_conversation_goes_on(self) -> None:
        session = self.interrupted_run(
            [
                {"reply": "the shown part", "sleep": 10.0},
                {"reply": "the next answer"},
            ]
        )
        restored = self.session()
        answer = restored.composition.blocks[-1]
        self.assertEqual(answer.state, INTERRUPTED)
        shown = self.restored_text(restored)
        self.assertIn("(interrupted", shown)
        # A completed reply is not marked this way, and neither is a failed one.
        self.assertNotIn(interactive._message("failure", "en"), shown)
        self.assertIn("the shown part", shown)

        restored.submit("again")
        self.assertTrue(restored.wait_for_idle(30))
        request = self.requests()[-1]
        self.assertTrue(request.startswith("again"))
        self.assertIn("agent: the shown part", request)
        self.assertIn("(interrupted", request)
        self.assertIn("the next answer", self.restored_text(restored))


class AppearanceTest(ConversationCase):
    MARKED = "\n".join(
        [
            "# a heading",
            "",
            "a list:",
            "",
            "- the first",
            "- the second",
            "",
            "some *emphasis* and a `code span`.",
            "",
            "```",
            "print('a fenced block')",
            "```",
            "",
            "| one | two |",
            "| --- | --- |",
            "| a   | b   |",
            "",
            "> a quote",
        ]
    )

    def restored_composition(self) -> Composition:
        transcript = self.keep_turns(
            [
                Block("owner", text="show the constructs"),
                Block(
                    "agent",
                    items=[Item(TEXT, {"text": self.MARKED})],
                    state=DONE,
                ),
            ]
        )
        composition = Composition(interactive._screen_labels("en"), markup.MARKUP)
        composition.blocks.extend(transcript.load())
        return composition

    def test_a_restored_reply_is_shown_as_it_was_live(self) -> None:
        restored = self.restored_composition()
        answer = restored.blocks[-1]
        live = Composition(interactive._screen_labels("en"), markup.MARKUP)
        live.blocks.append(Block("agent", items=list(answer.items), state=DONE))
        self.assertEqual(
            restored.answer_lines_of(answer, 80),
            live.answer_lines_of(live.blocks[-1], 80),
        )
        shown = "\n".join(restored.answer_lines_of(answer, 80))
        self.assertNotIn("# a heading", shown)
        self.assertIn("a heading", shown)
        self.assertIn("print('a fenced block')", shown)
        self.assertNotIn("```", shown)
        self.assertNotIn("**", shown)

    def test_owner_and_agent_turns_stay_distinguishable(self) -> None:
        restored = self.restored_composition()
        owner, answer = restored.blocks[0], restored.blocks[1]
        labels = restored.labels
        self.assertTrue(restored.owner_lines(owner, 80)[0].startswith(labels["you"]))
        self.assertFalse(
            restored.answer_lines_of(answer, 80)[0].startswith(labels["you"])
        )

    def test_an_answer_that_arrived_in_pieces_comes_back_whole(self) -> None:
        self.write_replies(
            [
                {
                    "pieces": ["the first part, ", "the second part, ", "the last part"],
                }
            ]
        )
        session = self.session()
        session.submit("write it")
        self.assertTrue(session.wait_for_idle(30))

        restored = self.session()
        answer = restored.composition.blocks[-1]
        texts = [item.data["text"] for item in answer.items if item.kind == TEXT]
        self.assertEqual(texts, ["the first part, the second part, the last part"])
        shown = self.restored_text(restored)
        self.assertIn("the first part, the second part, the last part", shown)
        self.assertEqual(shown.count("the last part"), 1)

    def test_the_whole_history_scrolls_back_past_the_screen(self) -> None:
        self.keep_turns(
            [
                turn
                for index in range(40)
                for turn in (
                    Block("owner", text="question %02d" % index),
                    Block(
                        "agent",
                        items=[Item(TEXT, {"text": "answer %02d" % index})],
                        state=DONE,
                    ),
                )
            ]
        )
        session = self.session()
        lines = session.composition.conversation(80)
        self.assertGreater(len(lines), 24)
        frame, _ = session.composition.frame(80, 24, "", interactive.PROMPT, 0)
        self.assertFalse(any("question 00" in line for line in frame))

        # Scrolling back past the screen reads the rows the session already
        # wrote, in the terminal's own scrollback: every turn is there once,
        # in the order it happened.
        kept = "\n".join(lines)
        self.assertIn("question 00", kept)
        self.assertIn("answer 39", kept)
        positions = [kept.index("question %02d" % index) for index in range(40)]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(kept.count("question 00"), 1)
        # The view stays at the live tail, where the newest content is.
        self.assertTrue(any("answer 39" in line for line in frame))


if __name__ == "__main__":
    unittest.main()
