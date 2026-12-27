"""An agent's question: its options, a free-text answer and the answer's delivery.

The agent reports a question while the request runs and waits for the owner's
answer on the request's own input. The session shows the question with its
ready-made options and a free-text form, takes the answer from the keyboard,
delivers it as the answer to that question and carries on in the same
conversation. A question that accepts several answers carries a checkbox per
option and its own free-text form, and several pending questions are one list
answered in turn.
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

from forgel_code import interactive, screen, stream  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from tests.fake_daemon import close_session, start_daemon  # noqa: E402

STUB = Path(__file__).resolve().parent / "stream_engine.py"

# A question that accepts one answer, with a label and a short description per
# option, as the engine reports it.
SINGLE = {
    "kind": "question",
    "id": "q-1",
    "question": "which database should the service use?",
    "options": [
        {
            "id": "postgres",
            "label": "Postgres",
            "description": "the managed instance",
        },
        {
            "id": "sqlite",
            "label": "SQLite",
            "description": "one file beside the code",
        },
    ],
}

# A question that accepts several answers at once.
MULTIPLE = {
    "kind": "question",
    "id": "q-2",
    "question": "which checks should run?",
    "multiple": True,
    "options": [
        {"id": "lint", "label": "Lint"},
        {"id": "unit", "label": "Unit tests"},
        {"id": "e2e", "label": "End-to-end tests"},
    ],
}

# Three questions waiting at the same time.
THREE = [
    {
        "kind": "question",
        "id": "q-1",
        "question": "which database should the service use?",
        "options": [{"id": "postgres", "label": "Postgres"}],
    },
    {
        "kind": "question",
        "id": "q-2",
        "question": "which port should it listen on?",
        "options": [{"id": "8000", "label": "8000"}],
    },
    {
        "kind": "question",
        "id": "q-3",
        "question": "should the change be documented?",
        "options": [{"id": "yes", "label": "Yes"}],
    },
]


# Three questions asked in one call, named by that call's own identifier.
SHARED = [
    {
        "kind": "question",
        "id": "q-settings",
        "question": "which port should it listen on?",
        "options": [
            {"id": "8080", "label": "8080"},
            {"id": "9090", "label": "9090"},
        ],
    },
    {
        "kind": "question",
        "id": "q-settings",
        "question": "which host should it bind to?",
        "options": [
            {"id": "localhost", "label": "localhost"},
            {"id": "any", "label": "0.0.0.0"},
        ],
    },
    {
        "kind": "question",
        "id": "q-settings",
        "question": "which database should the service use?",
        "options": [
            {"id": "postgres", "label": "Postgres"},
            {"id": "sqlite", "label": "SQLite"},
        ],
    },
]


def labels(lang: str = "en"):
    """The session's own wording for the screen, as the session composes it."""
    return interactive._screen_labels(lang)


def message(key: str, lang: str = "en") -> str:
    """One of the session's own sentences, as it writes it."""
    return interactive.MESSAGES[key][lang]


def question(payload):
    """One question as the session keeps it, read from the engine's report."""
    return stream.classify(payload).data


def drawn(lang: str = "en") -> screen.Composition:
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


class QuestionEventTest(unittest.TestCase):
    """What one JSON object of the stream asks the owner."""

    def test_a_single_answer_question_is_an_event_of_its_own(self) -> None:
        event = stream.classify(SINGLE)

        self.assertIsNotNone(event)
        self.assertEqual(event.kind, stream.QUESTION)
        self.assertEqual(event.data["id"], "q-1")
        self.assertEqual(event.data["text"], SINGLE["question"])
        self.assertFalse(event.data["multiple"])
        self.assertEqual(event.data["state"], stream.QUESTION_PENDING)

    def test_each_option_carries_its_answer_its_label_and_its_description(self) -> None:
        options = stream.classify(SINGLE).data["options"]

        self.assertEqual(
            options,
            [
                {
                    "id": "postgres",
                    "label": "Postgres",
                    "description": "the managed instance",
                },
                {
                    "id": "sqlite",
                    "label": "SQLite",
                    "description": "one file beside the code",
                },
            ],
        )

    def test_a_question_that_accepts_several_answers_says_so(self) -> None:
        data = stream.classify(MULTIPLE).data

        self.assertTrue(data["multiple"])
        self.assertEqual([entry["label"] for entry in data["options"]], [
            "Lint",
            "Unit tests",
            "End-to-end tests",
        ])
        self.assertEqual(data["options"][0]["description"], "")

    def test_a_question_naming_nothing_is_no_event(self) -> None:
        self.assertIsNone(stream.classify({"kind": "question", "id": "q-9"}))
        self.assertIsNone(
            stream.classify({"kind": "question", "id": "q-9", "options": []})
        )

    def test_a_question_answers_are_reported_as_pending_answered_or_withdrawn(self) -> None:
        self.assertEqual(
            stream.classify(dict(SINGLE, state="answered")).data["state"],
            stream.QUESTION_ANSWERED,
        )
        self.assertEqual(
            stream.classify(dict(SINGLE, state="withdrawn")).data["state"],
            stream.QUESTION_WITHDRAWN,
        )

    def test_a_question_may_carry_its_own_report_as_one_object(self) -> None:
        event = stream.classify(
            {
                "kind": "question",
                "id": "q-7",
                "state": "open",
                "question": {
                    "prompt": "which database should the service use?",
                    "options": [{"id": "sqlite", "label": "SQLite"}],
                },
            }
        )

        self.assertIsNotNone(event)
        self.assertEqual(event.data["id"], "q-7")
        self.assertEqual(event.data["text"], "which database should the service use?")
        self.assertEqual(event.data["options"][0]["id"], "sqlite")
        self.assertEqual(event.data["state"], stream.QUESTION_PENDING)

    def test_questions_asked_together_are_one_event_with_each_of_them(self) -> None:
        event = stream.classify(
            {
                "kind": "questions",
                "questions": [
                    {
                        "id": "q-settings",
                        "question": "which port should it listen on?",
                        "options": [{"id": "8080", "label": "8080"}],
                    },
                    {
                        "id": "q-settings",
                        "question": "which host should it bind to?",
                        "options": [{"id": "any", "label": "0.0.0.0"}],
                    },
                    {"id": "q-settings"},
                ],
            }
        )

        self.assertIsNotNone(event)
        self.assertEqual(
            [item["text"] for item in event.data["questions"]],
            ["which port should it listen on?", "which host should it bind to?"],
        )
        self.assertEqual(
            [item["state"] for item in event.data["questions"]],
            [stream.QUESTION_PENDING, stream.QUESTION_PENDING],
        )

    def test_an_action_and_a_text_are_still_what_they_were(self) -> None:
        self.assertEqual(
            stream.classify({"kind": "tool", "tool": "read_file"}).kind, stream.ACTION
        )
        self.assertEqual(
            stream.classify({"kind": "text", "text": "hello"}).kind, stream.TEXT
        )


class QuestionDrawingTest(unittest.TestCase):
    """The question as the owner reads it before answering."""

    def surface(
        self,
        questions,
        choice=-1,
        checked=(),
        text="",
        required=False,
        position=None,
        total=None,
    ):
        questions = list(questions)
        return {
            "questions": questions,
            "position": int(position or 1),
            "total": int(total or len(questions)),
            "choice": choice,
            "checked": list(checked),
            "text": text,
            "required": required,
        }

    def rows(self, comp, questions, width=80, **state):
        comp.set_question(self.surface(questions, **state))
        return comp.question_lines(width)

    def test_a_single_question_shows_its_text_every_label_and_description(self) -> None:
        text = "\n".join(self.rows(drawn(), [question(SINGLE)]))

        self.assertIn(SINGLE["question"], text)
        for value in ("Postgres", "the managed instance", "SQLite", "one file beside the code"):
            self.assertIn(value, text)

    def test_a_single_question_always_offers_a_free_text_form(self) -> None:
        text = "\n".join(self.rows(drawn(), [question(SINGLE)]))

        self.assertIn(
            message("question_free") % message("question_free_empty"), text
        )
        # A question that accepts one answer carries no checkbox: the two
        # variants are told apart without colour.
        self.assertNotIn(screen.QUESTION_UNCHECKED, text)

    def test_the_option_the_owner_picked_is_marked(self) -> None:
        rows = self.rows(drawn(), [question(SINGLE)], choice=1)

        picked = [row for row in rows if "SQLite" in row][0]
        waiting = [row for row in rows if "Postgres" in row][0]
        self.assertTrue(picked.startswith(screen.QUESTION_PICK), picked)
        self.assertFalse(waiting.startswith(screen.QUESTION_PICK), waiting)

    def test_a_multi_select_question_shows_a_checkbox_per_option(self) -> None:
        text = "\n".join(self.rows(drawn(), [question(MULTIPLE)], checked=[0, 2]))

        self.assertIn(screen.QUESTION_CHECKED + "Lint", text)
        self.assertIn(screen.QUESTION_UNCHECKED + "Unit tests", text)
        self.assertIn(screen.QUESTION_CHECKED + "End-to-end tests", text)
        self.assertIn(message("question_multiple"), text)

    def test_a_multi_select_question_keeps_its_free_text_beside_the_checkboxes(self) -> None:
        text = "\n".join(
            self.rows(drawn(), [question(MULTIPLE)], checked=[0], text="and a smoke test")
        )

        self.assertIn(screen.QUESTION_CHECKED + "Lint", text)
        self.assertIn(message("question_free") % "and a smoke test", text)

    def test_several_questions_are_one_list_with_the_current_one_marked(self) -> None:
        pending = [question(payload) for payload in THREE]
        text = "\n".join(self.rows(drawn(), pending, choice=0, width=200))

        self.assertIn(message("question_count") % (1, 3, 2), text)
        for payload in THREE:
            self.assertIn(payload["question"], text)
        first = [row for row in text.splitlines() if THREE[0]["question"] in row][0]
        self.assertTrue(first.startswith(screen.QUESTION_PICK), first)
        for other in (THREE[1]["question"], THREE[2]["question"]):
            row = [line for line in text.splitlines() if other in line][0]
            self.assertTrue(row.startswith(screen.QUESTION_WAIT), row)

    def test_the_count_names_the_question_being_answered(self) -> None:
        pending = [question(THREE[1]), question(THREE[2])]
        text = "\n".join(self.rows(drawn(), pending, position=2, total=3, width=200))

        self.assertIn(message("question_count") % (2, 3, 1), text)
        self.assertNotIn(message("question_count") % (1, 3, 2), text)

    def test_the_surface_speaks_the_owner_language(self) -> None:
        text = "\n".join(self.rows(drawn("ru"), [question(MULTIPLE)], width=200))

        self.assertIn(message("question_title", "ru"), text)
        self.assertIn(message("question_multiple", "ru"), text)
        self.assertIn(
            message("question_free", "ru") % message("question_free_empty", "ru"), text
        )
        self.assertNotIn(message("question_title", "en"), text)
        # The question, the options and their states stay exactly as reported.
        self.assertIn(MULTIPLE["question"], text)
        self.assertIn("Unit tests", text)

    def test_no_pending_question_draws_no_surface(self) -> None:
        comp = drawn()

        self.assertEqual(comp.question_lines(80), [])
        comp.set_question(self.surface([question(SINGLE)]))
        self.assertNotEqual(comp.question_lines(80), [])
        comp.set_question(None)
        self.assertEqual(comp.question_lines(80), [])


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
    """A session against a stand-in engine that asks the owner while it works."""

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

    def ask(self, payload=SINGLE):
        """A request that asks one question and waits for the answer."""
        self.script(
            [
                {"text": "I need a decision. "},
                {"question": payload},
                {"await_answer": True},
                {"text": "I have the answer"},
                {"final": {"ok": True}},
            ]
        )

    def open_question(self, session, payload=SINGLE) -> None:
        session.submit("ask me something")
        self.assertTrue(
            wait_for(lambda: session.current_question() is not None),
            self.screen(session),
        )


class ShownQuestionTest(StreamCase):
    """The question stays on the screen, unchanged content included, until answered."""

    def test_the_question_and_its_options_are_shown_while_the_engine_waits(self) -> None:
        self.ask()
        session = self.session()
        self.open_question(session)

        shown = self.screen(session)
        self.assertIn("I need a decision.", shown)
        self.assertIn(SINGLE["question"], shown)
        self.assertIn("Postgres", shown)
        self.assertIn("the managed instance", shown)
        self.assertIn(message("question_free_empty"), shown)
        self.assertEqual(self.answers(), [])

    def test_a_question_is_shown_before_the_request_that_asked_it_ends(self) -> None:
        self.ask()
        session = self.session()
        session.submit("ask me something")
        self.assertTrue(
            wait_for(lambda: session.current_question() is not None),
            self.screen(session),
        )
        # The request is still open: the question is on the screen while the
        # engine waits for the answer, not only once the answer has ended.
        self.assertIsNotNone(session.worker)
        self.assertTrue(session.worker.running(), self.output())
        self.assertIn(SINGLE["question"], self.screen(session))
        self.assertIn("Postgres — the managed instance", self.screen(session))

        # The answer lets the same request continue to its end.
        session.dispatch(Key("enter"))
        self.assertTrue(session.wait_for_idle(20), self.output())
        self.assertIn("I have the answer", self.screen(session))

    def test_the_rest_of_the_session_keeps_working_while_the_question_waits(self) -> None:
        self.ask()
        session = self.session()
        self.open_question(session)

        lines, _cursor = session.composition.frame(
            80, 24, session.composer.text(), interactive.PROMPT, session.composer.caret()
        )
        shown = "\n".join(lines)
        self.assertIn(message("state_answering") % 1, shown)
        self.assertIn(labels()["state"], shown)
        self.assertIn(labels()["question_title"], shown)
        self.assertIn(screen.INPUT_TOP_LEFT, shown)


class SingleAnswerTest(StreamCase):
    """One answer, picked from the options or written by the owner."""

    def test_the_arrows_pick_an_option_and_confirming_delivers_it(self) -> None:
        self.ask()
        session = self.session()
        self.open_question(session)

        session.dispatch(Key("down"))
        session.dispatch(Key("enter"))

        self.assertTrue(wait_for(lambda: self.answers() != []), self.output())
        self.assertEqual(
            self.answers(), [{"question": "q-1", "selected": ["sqlite"], "text": ""}]
        )
        self.assertTrue(session.wait_for_idle(20))
        self.assertIn("I have the answer", self.screen(session))

    def test_typing_an_answer_takes_the_place_of_the_picked_option(self) -> None:
        self.ask()
        session = self.session()
        self.open_question(session)

        session.dispatch(Key("down"))
        for character in "mysql":
            session.dispatch(Key("char", character))
        self.assertIn(message("question_free") % "mysql", self.screen(session))
        session.dispatch(Key("enter"))

        self.assertTrue(wait_for(lambda: self.answers() != []), self.output())
        self.assertEqual(
            self.answers(), [{"question": "q-1", "selected": [], "text": "mysql"}]
        )

    def test_the_arrows_return_to_an_option_after_typing(self) -> None:
        self.ask()
        session = self.session()
        self.open_question(session)

        for character in "mysql":
            session.dispatch(Key("char", character))
        session.dispatch(Key("up"))
        session.dispatch(Key("enter"))

        self.assertTrue(wait_for(lambda: self.answers() != []), self.output())
        self.assertEqual(
            self.answers(),
            [{"question": "q-1", "selected": ["postgres"], "text": ""}],
        )

    def test_the_answer_is_stated_as_taken_for_the_question_it_belongs_to(self) -> None:
        self.ask()
        session = self.session()
        self.open_question(session)

        session.dispatch(Key("enter"))
        self.assertTrue(wait_for(lambda: self.answers() != []), self.output())
        self.assertTrue(session.wait_for_idle(20))

        shown = self.screen(session, 200)
        self.assertIn(
            message("question_taken") % (SINGLE["question"], "Postgres"), shown
        )
        # The question stopped being displayed once it was answered.
        self.assertIsNone(session.composition.question)
        self.assertNotIn(labels()["question_title"], shown)


class MultipleAnswerTest(StreamCase):
    """Several answers at once, each ticked, and the owner's own words."""

    def test_the_checked_options_travel_with_the_typed_answer(self) -> None:
        self.ask(MULTIPLE)
        session = self.session()
        self.open_question(session, MULTIPLE)

        # The highlight starts on the first option; tab ticks it.
        session.dispatch(Key("tab"))
        session.dispatch(Key("down"))
        session.dispatch(Key("tab"))
        for character in "and smoke":
            session.dispatch(Key("char", character))
        session.dispatch(Key("enter"))

        self.assertTrue(wait_for(lambda: self.answers() != []), self.output())
        self.assertEqual(
            self.answers(),
            [
                {
                    "question": "q-2",
                    "selected": ["lint", "unit"],
                    "text": "and smoke",
                }
            ],
        )

    def test_an_option_unchecked_before_confirming_is_not_delivered(self) -> None:
        self.ask(MULTIPLE)
        session = self.session()
        self.open_question(session, MULTIPLE)

        session.dispatch(Key("tab"))
        session.dispatch(Key("down"))
        session.dispatch(Key("tab"))
        session.dispatch(Key("up"))
        session.dispatch(Key("tab"))
        session.dispatch(Key("enter"))

        self.assertTrue(wait_for(lambda: self.answers() != []), self.output())
        self.assertEqual(
            self.answers(),
            [{"question": "q-2", "selected": ["unit"], "text": ""}],
        )

    def test_typed_text_with_no_option_ticked_is_the_whole_answer(self) -> None:
        self.ask(MULTIPLE)
        session = self.session()
        self.open_question(session, MULTIPLE)

        for character in "smoke test only":
            session.dispatch(Key("char", character))
        session.dispatch(Key("enter"))

        self.assertTrue(wait_for(lambda: self.answers() != []), self.output())
        # Nothing was ticked, so the typed words are delivered on their own and
        # no offered option travels with them.
        self.assertEqual(
            self.answers(),
            [{"question": "q-2", "selected": [], "text": "smoke test only"}],
        )

    def test_confirming_nothing_sends_nothing_and_says_what_is_missing(self) -> None:
        self.ask(MULTIPLE)
        session = self.session()
        self.open_question(session, MULTIPLE)

        session.dispatch(Key("enter"))
        self.assertTrue(wait_for(lambda: message("question_required") in self.screen(session)))
        self.assertEqual(self.answers(), [])
        self.assertIsNotNone(session.current_question())

        # The question is still open: a tick and a confirmation answer it.
        session.dispatch(Key("tab"))
        session.dispatch(Key("enter"))
        self.assertTrue(wait_for(lambda: self.answers() != []), self.output())
        self.assertEqual(
            self.answers(),
            [{"question": "q-2", "selected": ["lint"], "text": ""}],
        )


class SeveralQuestionsTest(StreamCase):
    """Three questions at once, answered in turn, each answer with its own question."""

    def three(self) -> None:
        self.script(
            [{"question": payload} for payload in THREE]
            + [
                {"await_answer": True},
                {"await_answer": True},
                {"await_answer": True},
                {"text": "all three are answered"},
                {"final": {"ok": True}},
            ]
        )

    def test_they_are_one_list_with_the_current_one_marked_and_the_rest_counted(self) -> None:
        self.three()
        session = self.session()
        session.submit("ask me three things")
        self.assertTrue(
            wait_for(lambda: len(session.pending_questions()) == 3),
            self.screen(session),
        )

        shown = self.screen(session, 200)
        self.assertIn(message("question_count") % (1, 3, 2), shown)
        for payload in THREE:
            self.assertIn(payload["question"], shown)
        current = [row for row in shown.splitlines() if THREE[0]["question"] in row][0]
        self.assertTrue(current.startswith(screen.QUESTION_PICK), current)

    def test_each_answer_is_delivered_once_to_the_question_that_asked_it(self) -> None:
        self.three()
        session = self.session()
        session.submit("ask me three things")
        self.assertTrue(
            wait_for(lambda: len(session.pending_questions()) == 3),
            self.screen(session),
        )

        for expected in range(1, 4):
            session.dispatch(Key("enter"))
            self.assertTrue(
                wait_for(lambda: len(self.answers()) == expected), self.output()
            )
        self.assertEqual(
            self.answers(),
            [
                {"question": "q-1", "selected": ["postgres"], "text": ""},
                {"question": "q-2", "selected": ["8000"], "text": ""},
                {"question": "q-3", "selected": ["yes"], "text": ""},
            ],
        )
        # The request continued only once the whole set had reached the agent.
        self.assertTrue(session.wait_for_idle(20), self.output())
        self.assertIn("all three are answered", self.screen(session))
        self.assertIsNone(session.composition.question)

    def test_the_count_follows_the_answer_being_given(self) -> None:
        self.three()
        session = self.session()
        session.submit("ask me three things")
        self.assertTrue(
            wait_for(lambda: len(session.pending_questions()) == 3),
            self.screen(session),
        )

        session.dispatch(Key("enter"))
        self.assertTrue(wait_for(lambda: len(self.answers()) == 1), self.output())
        self.assertTrue(
            wait_for(
                lambda: message("question_count") % (2, 3, 1)
                in self.screen(session, 200)
            ),
            self.screen(session, 200),
        )


class SharedIdentifierQuestionsTest(StreamCase):
    """Questions an engine names with one identifier, each with its own answer.

    An engine may ask a whole set of questions in one call and name them all with
    that call's identifier: the session still has to keep every question in its
    own place and deliver each answer to the one it was given for.
    """

    def asked(self) -> None:
        self.script(
            [{"question": payload} for payload in SHARED]
            + [
                {"await_answer": True},
                {"await_answer": True},
                {"await_answer": True},
                {"text": "every setting is decided"},
                {"final": {"ok": True}},
            ]
        )

    def opened(self):
        self.asked()
        session = self.session()
        session.submit("ask me three things")
        self.assertTrue(
            wait_for(lambda: len(session.pending_questions()) == 3),
            self.screen(session),
        )
        return session

    def test_they_are_all_kept_in_the_order_they_were_asked(self) -> None:
        session = self.opened()

        shown = self.screen(session, 200)
        self.assertIn(message("question_count") % (1, 3, 2), shown)
        self.assertLess(
            shown.index(SHARED[0]["question"]), shown.index(SHARED[1]["question"])
        )
        self.assertLess(
            shown.index(SHARED[1]["question"]), shown.index(SHARED[2]["question"])
        )

    def test_each_answer_reaches_the_question_it_was_given_for(self) -> None:
        session = self.opened()

        # The first question takes its second offered answer, the second one a
        # typed answer instead, and the third its first offered answer.
        session.dispatch(Key("down"))
        session.dispatch(Key("enter"))
        self.assertTrue(wait_for(lambda: len(self.answers()) == 1), self.output())
        for character in "this machine only":
            session.dispatch(Key("char", character))
        session.dispatch(Key("enter"))
        self.assertTrue(wait_for(lambda: len(self.answers()) == 2), self.output())
        session.dispatch(Key("enter"))
        self.assertTrue(wait_for(lambda: len(self.answers()) == 3), self.output())

        self.assertEqual(
            self.answers(),
            [
                {"question": "q-settings", "selected": ["9090"], "text": ""},
                {
                    "question": "q-settings",
                    "selected": [],
                    "text": "this machine only",
                },
                {"question": "q-settings", "selected": ["postgres"], "text": ""},
            ],
        )
        self.assertTrue(session.wait_for_idle(20), self.output())
        self.assertIn("every setting is decided", self.screen(session))
        self.assertIsNone(session.composition.question)

    def test_an_answered_question_leaves_the_others_in_their_order(self) -> None:
        session = self.opened()

        session.dispatch(Key("enter"))
        self.assertTrue(wait_for(lambda: len(self.answers()) == 1), self.output())
        self.assertTrue(
            wait_for(
                lambda: message("question_count") % (2, 3, 1)
                in self.screen(session, 200)
            ),
            self.screen(session, 200),
        )
        shown = self.screen(session, 200)
        self.assertEqual(
            [entry["text"] for entry in session.composition.question["questions"]],
            [SHARED[1]["question"], SHARED[2]["question"]],
        )
        self.assertLess(
            shown.index(SHARED[1]["question"]), shown.index(SHARED[2]["question"])
        )

    def test_a_report_that_carries_the_whole_set_shows_each_of_its_questions(
        self,
    ) -> None:
        session = self.session()
        report = {
            "kind": "questions",
            "questions": [
                {
                    "id": payload["id"],
                    "question": payload["question"],
                    "options": payload["options"],
                }
                for payload in SHARED
            ],
        }

        session.report_question(question(report))

        self.assertEqual(
            [item["text"] for item in session.pending_questions()],
            [payload["question"] for payload in SHARED],
        )
        shown = self.screen(session, 200)
        self.assertIn(message("question_count") % (1, 3, 2), shown)
        self.assertIn(SHARED[0]["question"], shown)
        self.assertIn(SHARED[2]["question"], shown)

    def test_one_question_being_over_leaves_the_others_of_its_set(self) -> None:
        session = self.session()
        for payload in SHARED:
            session.report_question(question(payload))
        self.assertEqual(len(session.pending_questions()), 3)

        # A report that names only the identifier is the end of the one being
        # answered; a report that names its own question drops exactly that one.
        session.report_question({"id": "q-settings", "state": stream.QUESTION_ANSWERED})
        self.assertEqual(
            [item["text"] for item in session.pending_questions()],
            [SHARED[1]["question"], SHARED[2]["question"]],
        )
        session.report_question(
            {
                "id": "q-settings",
                "text": SHARED[2]["question"],
                "state": stream.QUESTION_WITHDRAWN,
            }
        )
        self.assertEqual(
            [item["text"] for item in session.pending_questions()],
            [SHARED[1]["question"]],
        )


class QuestionScopeTest(StreamCase):
    """Where the question reaches, and what ordinary input keeps doing."""

    def test_a_request_without_a_question_leaves_the_input_as_it_was(self) -> None:
        self.script([{"text": "a plain answer"}, {"final": {"ok": True}}])
        session = self.session()

        for character in "ab":
            session.dispatch(Key("char", character))
        session.dispatch(Key("left"))
        self.assertEqual(session.composer.text(), "ab")
        self.assertEqual(session.composer.caret(), 1)
        session.dispatch(Key("right"))
        session.dispatch(Key("enter"))

        self.assertTrue(wait_for(lambda: self.said() != []), self.output())
        self.assertEqual(self.said(), ["ab"])
        self.assertTrue(session.wait_for_idle(20))
        self.assertIn("a plain answer", self.screen(session))
        self.assertIsNone(session.composition.question)

    def test_the_keyboard_acts_inside_the_question_and_the_composed_text_stays(self) -> None:
        session = self.session()
        session.composer.replace("my own message")
        session.composition.add_answer()
        session.report_question(question(SINGLE))

        for character in "note":
            session.dispatch(Key("char", character))
        session.dispatch(Key("enter"))

        self.assertEqual(session.composer.text(), "my own message")
        self.assertEqual(self.said(), [])
        # The answer could not be delivered, and that is a failure, never a
        # report that the answer was taken: the question keeps its place and
        # keeps waiting, with the answer given to it so far.
        shown = self.screen(session, 200)
        self.assertIn(message("question_undelivered"), shown)
        self.assertNotIn(message("question_taken") % (SINGLE["question"], "note"), shown)
        self.assertIn(labels()["question_title"], shown)
        self.assertIn(SINGLE["question"], shown)
        self.assertIn(message("question_free") % "note", shown)
        self.assertEqual(self.answers(), [])
        self.assertEqual(
            [item["text"] for item in session.pending_questions()],
            [SINGLE["question"]],
            "a question whose answer could not be delivered stopped waiting",
        )

    def test_a_question_the_engine_withdraws_stops_being_displayed(self) -> None:
        self.script(
            [
                {"question": SINGLE},
                # The withdrawal reaches the session after the question was
                # displayed, so the surface is first shown and then removed.
                {"sleep": 0.5},
                {"question": {"kind": "question", "id": "q-1", "state": "withdrawn"}},
                {"text": "moving on"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("ask me something")
        self.assertTrue(
            wait_for(lambda: session.current_question() is not None),
            self.screen(session),
        )

        self.assertTrue(
            wait_for(lambda: session.composition.question is None),
            self.screen(session),
        )
        self.assertTrue(session.wait_for_idle(20))
        self.assertEqual(self.answers(), [])
        self.assertIn("moving on", self.screen(session))
        self.assertNotIn(labels()["question_title"], self.screen(session))

    def test_a_failing_request_leaves_the_question_unanswered(self) -> None:
        self.script([{"question": SINGLE}, {"exit": 3, "stderr": "the engine is down"}])
        session = self.session()
        session.submit("ask me something")
        self.assertTrue(session.wait_for_idle(20))

        shown = self.screen(session, 200)
        self.assertIn(message("question_error_undecided"), shown)
        self.assertEqual(self.answers(), [])
        self.assertIsNone(session.composition.question)

    def test_leaving_the_question_sends_no_answer(self) -> None:
        self.ask()
        session = self.session()
        self.open_question(session)

        session.dispatch(Key("escape"))
        self.assertTrue(session.wait_for_idle(20))

        self.assertEqual(self.answers(), [])
        self.assertIn(message("question_left"), self.screen(session, 200))
        self.assertFalse(session.leave_requested)
        self.assertIsNone(session.composition.question)

    def test_a_later_request_asking_the_same_question_is_answered_again(self) -> None:
        self.ask()
        session = self.session()
        self.open_question(session)
        session.dispatch(Key("enter"))
        self.assertTrue(wait_for(lambda: len(self.answers()) == 1), self.output())
        self.assertTrue(session.wait_for_idle(20), self.output())

        # The next request names its question the way the earlier one did; it
        # is a new question and the owner is asked it again.
        self.ask()
        session.submit("ask me once more")
        self.assertTrue(
            wait_for(lambda: session.current_question() is not None),
            self.screen(session),
        )
        session.dispatch(Key("enter"))
        self.assertTrue(wait_for(lambda: len(self.answers()) == 2), self.output())

        self.assertEqual([entry["question"] for entry in self.answers()], ["q-1", "q-1"])


class QuestionOutlivingItsRequestTest(StreamCase):
    """Questions a finished request left behind keep waiting, in their order."""

    def left_waiting(self):
        """One request asks two questions, hears one answer and ends."""
        self.script(
            [
                {"question": SINGLE},
                {"question": MULTIPLE},
                {"await_answer": True},
                {"text": "one answer reached the agent"},
                {"final": {"ok": True}},
            ]
        )
        session = self.session()
        session.submit("ask me two things")
        self.assertTrue(
            wait_for(lambda: len(session.pending_questions()) == 2),
            "%r\n%s" % (session.pending_questions(), self.screen(session)),
        )
        session.dispatch(Key("enter"))
        self.assertTrue(wait_for(lambda: len(self.answers()) == 1), self.output())
        self.assertTrue(session.wait_for_idle(20), self.output())
        return session

    def test_a_question_left_by_a_finished_request_keeps_waiting(self) -> None:
        session = self.left_waiting()

        self.assertIsNone(session.worker)
        self.assertEqual(
            [item["id"] for item in session.pending_questions()],
            ["q-2"],
            "a question the finished request never answered stopped waiting",
        )
        shown = self.screen(session, 200)
        self.assertIn(MULTIPLE["question"], shown)
        self.assertIn(message("state_answering") % 1, shown)
        # The answered question left the screen with its own options.
        self.assertNotIn("Postgres — the managed instance", shown)
        self.assertNotIn("SQLite — one file beside the code", shown)

    def test_an_answer_after_the_request_ended_reaches_no_other_question(self) -> None:
        session = self.left_waiting()

        session.dispatch(Key("tab"))
        session.dispatch(Key("enter"))
        self.assertTrue(
            wait_for(lambda: message("question_undelivered") in self.screen(session, 200)),
            self.screen(session, 200),
        )
        self.assertEqual(
            self.answers(),
            [{"question": "q-1", "selected": ["postgres"], "text": ""}],
            "an answer was recorded against a question it was not given for",
        )
        self.assertEqual(
            [item["id"] for item in session.pending_questions()],
            ["q-2"],
            "the question whose answer could not be delivered stopped waiting",
        )
        self.assertIn(MULTIPLE["question"], self.screen(session, 200))


class _AnswerChannel:
    """A daemon channel that records delivered answer input or refuses it."""

    def __init__(self, handle=None, closed: bool = False) -> None:
        self.handle = handle
        self.closed = closed
        self.request_ids: List[str] = []

    def answer_input(self, request_id: str, data: str) -> Dict[str, Any]:
        if self.closed or self.handle is None:
            from forgel_code.engine import EngineError

            raise EngineError("the request input is closed")
        self.request_ids.append(request_id)
        handle = self.handle
        if hasattr(handle, "closed") and handle.closed:
            from forgel_code.engine import EngineError

            raise EngineError("the request input is closed")
        if hasattr(handle, "write"):
            payload = data.encode("utf-8")
            try:
                handle.write(payload)
            except ValueError:
                from forgel_code.engine import EngineError

                raise EngineError("the request input is closed") from None
        return {"ok": True}


class AnswerDeliveryRuleTest(unittest.TestCase):
    """The answer travels on the input of the request that is waiting for it."""

    def runner(self, handle, *, request_id: Optional[str] = "run-1", closed: bool = False):
        channel = _AnswerChannel(handle, closed=closed)
        runner = stream.Runner(
            channel, "say", {}, lambda event: None, lambda result: None
        )
        runner.request_id = request_id
        return runner

    def test_an_answer_is_written_while_the_requests_input_is_open(self) -> None:
        handle = io.BytesIO()
        runner = self.runner(handle)
        # The answer the request already printed does not close its input: the
        # decision is delivered while the request can still receive it.
        runner.finished = True

        self.assertTrue(
            runner.answer({"question": "q-1", "selected": ["sqlite"], "text": ""})
        )
        self.assertEqual(
            json.loads(handle.getvalue().decode("utf-8")),
            {"question": "q-1", "selected": ["sqlite"], "text": ""},
        )

    def test_an_answer_to_a_request_with_no_input_is_not_delivered(self) -> None:
        self.assertFalse(
            self.runner(None, request_id=None).answer({"question": "q-1"})
        )

    def test_an_answer_to_a_closed_input_is_not_delivered(self) -> None:
        closed = io.BytesIO()
        closed.close()

        self.assertFalse(
            self.runner(closed).answer({"question": "q-1"})
        )


class EndingDuringQuestionTest(StreamCase):
    def test_ending_the_session_sends_no_answer(self) -> None:
        self.ask()
        session = self.session("ask me something\n")

        started = time.monotonic()
        code = session.run()
        elapsed = time.monotonic() - started

        self.assertEqual(code, 0)
        self.assertLess(elapsed, 20.0)
        self.assertEqual(self.answers(), [])
        shown = "\n".join(session.composition.conversation(200))
        self.assertIn(message("question_ended"), shown)
        self.assertNotIn("I have the answer", shown)


class KeptQuestionTest(StreamCase):
    """A question the engine keeps in its state, with no request in flight."""

    def setUp(self) -> None:
        super().setUp()
        self.questions_path = self.home / "questions.json"
        self.env["STREAM_QUESTIONS"] = str(self.questions_path)

    def keep(self, *questions) -> None:
        self.questions_path.write_text(json.dumps(list(questions)), encoding="utf-8")

    def test_the_question_the_engine_keeps_is_shown_at_rest(self) -> None:
        session = self.session()
        self.keep(
            {
                "id": "q-1",
                "project": "acme",
                "question": SINGLE["question"],
                "options": SINGLE["options"],
                "state": "pending",
            }
        )

        session.refresh()

        shown = self.screen(session, 200)
        self.assertIn(SINGLE["question"], shown)
        self.assertIn("Postgres", shown)
        self.assertIn("the managed instance", shown)
        self.assertIn(message("question_free_empty"), shown)
        self.assertIn(message("state_answering") % 1, shown)
        self.assertFalse(
            session.worker is not None and session.worker.running(),
            "the question was only shown while a request was running",
        )

    def test_the_answer_to_a_kept_question_is_recorded_against_it(self) -> None:
        session = self.session()
        self.keep(
            {
                "id": "q-1",
                "project": "acme",
                "question": SINGLE["question"],
                "options": SINGLE["options"],
                "state": "pending",
            }
        )
        session.refresh()

        session.dispatch(Key("down"))
        session.dispatch(Key("enter"))

        self.assertEqual(
            self.answers(),
            [{"question": "q-1", "selected": ["sqlite"], "text": ""}],
            "the answer did not reach the question the engine keeps",
        )
        self.assertEqual(session.pending_questions(), [])
        self.assertIsNone(
            session.composition.question, "the answered question stayed on the screen"
        )
        self.assertIn(
            message("question_taken") % (SINGLE["question"], "SQLite"),
            "\n".join(session.composition.conversation(200)),
        )

    def test_an_object_that_is_no_question_is_not_shown_or_asked(self) -> None:
        session = self.session()
        self.keep(
            {
                "id": "t-1",
                "title": "open the entry point",
                "state": "pending",
            }
        )

        session.refresh()

        self.assertEqual(session.pending_questions(), [])
        self.assertEqual(self.answers(), [])

    def test_an_engine_that_refuses_the_answer_leaves_the_question_waiting(self) -> None:
        session = self.session()
        self.keep(
            {
                "id": "q-gone",
                "question": SINGLE["question"],
                "options": SINGLE["options"],
                "state": "pending",
            }
        )
        session.refresh()
        # The engine stops waiting for it between the read and the answer.
        self.keep()

        session.dispatch(Key("enter"))

        self.assertEqual(self.answers(), [])
        self.assertEqual(
            [item["text"] for item in session.pending_questions()],
            [SINGLE["question"]],
            "a question whose answer could not be recorded stopped waiting",
        )
        self.assertIn(
            message("question_undelivered"),
            "\n".join(session.composition.conversation(200)),
        )


class StateAnswerParsingTest(unittest.TestCase):
    """The questions one engine state answer reports, wherever it carries them."""

    def test_questions_are_read_from_the_state_they_are_kept_in(self) -> None:
        found = stream.questions_in(
            {
                "ok": True,
                "kind": "session",
                "questions": [
                    {
                        "id": "q-1",
                        "question": "which database should the service use?",
                        "options": [{"id": "sqlite", "label": "SQLite"}],
                        "state": "pending",
                    }
                ],
            }
        )

        self.assertEqual([item["id"] for item in found], ["q-1"])
        self.assertEqual(found[0]["text"], "which database should the service use?")
        self.assertEqual(found[0]["options"][0]["id"], "sqlite")

    def test_a_nested_question_is_found_and_an_answered_one_is_skipped(self) -> None:
        found = stream.questions_in(
            {
                "project": {
                    "questions": [
                        {"id": "q-1", "prompt": "which port?", "state": "pending"},
                        {"id": "q-2", "prompt": "which host?", "state": "answered"},
                    ]
                }
            }
        )

        self.assertEqual([item["id"] for item in found], ["q-1"])
        self.assertEqual(found[0]["state"], stream.QUESTION_PENDING)

    def test_an_object_that_merely_has_an_identifier_and_a_title_is_no_question(self) -> None:
        found = stream.questions_in(
            {
                "tasks": [
                    {"id": "t-1", "title": "open the entry point", "state": "running"},
                    {"id": "t-2", "title": "write the docs", "message": "queued"},
                ]
            }
        )

        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
