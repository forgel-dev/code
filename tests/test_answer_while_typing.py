"""An answer keeps arriving while the owner types in the input window.

The session runs its real input loop against a terminal with a real pipe as its
keyboard and a display as its screen. An answer arrives piece by piece over time
while the owner keeps typing: every typed character appears in the framed input
window within the bound, later pieces of the answer keep reaching the screen
while the owner is still typing, the input text stays whole and unaltered, and
nothing already written above the input window is repeated or rewritten.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import interactive  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from forgel_code.terminal import Terminal  # noqa: E402
from tests.fake_daemon import start_daemon  # noqa: E402
from tests.test_typing_delay import (  # noqa: E402
    ECHO_BOUND,
    PROMPT,
    PipeInput,
    TerminalOutput,
    TypingCase,
    state_handler,
    wait_for,
)


def compact(text: str) -> str:
    return " ".join(text.split())


class AnswerWhileTypingCase(TypingCase):
    """A streamed answer arriving while the owner types a sentence."""

    def answer_with_pieces(
        self,
        count: int = 30,
        interval: float = 0.03,
        ending: str = "ANSWERENDS",
    ):
        """A ``say`` handler streaming ``count`` pieces then an ending marker."""
        began = threading.Event()
        finished = threading.Event()
        said: list = []

        def say(request) -> None:
            said.append(str(request.params.get("text") or ""))
            request.output(
                {
                    "kind": "action",
                    "tool": "read_file",
                    "target": "src/app.py",
                    "state": "running",
                    "id": "a-1",
                }
            )
            request.output({"kind": "text", "text": "answer begins "})
            began.set()
            for index in range(count):
                request.output({"kind": "text", "text": "P%03d " % index})
                if index == count // 2:
                    request.output(
                        {
                            "kind": "action",
                            "tool": "read_file",
                            "target": "src/app.py",
                            "state": "done",
                            "id": "a-1",
                        }
                    )
                    request.output(
                        {
                            "kind": "progress",
                            "event": "progress",
                            "work": "task",
                            "id": "t-1",
                            "task": "t-1",
                            "title": "open the entry point",
                            "status": "done",
                            "task_stage": "done",
                            "final": True,
                        }
                    )
                    request.output(
                        {
                            "kind": "progress",
                            "event": "progress",
                            "work": "release",
                            "release": "0.4.0",
                            "release_stage": "finalization",
                        }
                    )
                time.sleep(interval)
            request.output({"kind": "text", "text": ending})
            finished.set()
            request.result({"ok": True})

        return say, began, finished, said

    def test_the_answer_keeps_arriving_while_the_owner_keeps_typing(self) -> None:
        say, began, finished, said = self.answer_with_pieces()
        self.open({"say": say})
        os.write(self.write_fd, b"go\r")
        self.assertTrue(
            wait_for(
                lambda: "answer begins" in compact(self.output.visible()),
                timeout=15.0,
            ),
            "the streaming answer never began",
        )
        self.assertTrue(began.wait(5), "the answer never started streaming")

        sentence = "typing steadily while the answer keeps arriving on the screen"
        total = 30
        typed = ""
        first_seen: dict = {}
        end_at = None
        for index, character in enumerate(sentence):
            elapsed = self.type_key(character)
            typed += character
            self.assertLess(
                elapsed,
                ECHO_BOUND,
                "the character %r waited %.3fs while the answer arrived"
                % (character, elapsed),
            )
            self.assertTrue(
                self.output.input_shows(typed),
                "the input window did not hold %r" % typed,
            )
            shown = compact(self.output.visible())
            for number in range(total):
                marker = "P%03d" % number
                if marker in shown and marker not in first_seen:
                    first_seen[marker] = index
            if "ANSWERENDS" in shown and end_at is None:
                end_at = index
            if index + 1 < len(sentence):
                # Keep the owner typing across the whole stream so the answer
                # is still arriving when later keys are pressed.
                time.sleep(0.035)

        # The answer kept arriving while the owner was typing: pieces produced
        # after typing began reached the screen before the typing stopped.
        self.assertEqual(
            len(first_seen),
            total,
            "only %d of %d answer pieces arrived while the owner was typing"
            % (len(first_seen), total),
        )
        for marker, index in first_seen.items():
            self.assertLess(
                index,
                len(sentence) - 1,
                "the answer piece %r arrived only after the typing stopped"
                % marker,
            )
        self.assertIsNotNone(
            end_at,
            "the end of the answer never reached the screen while typing went on",
        )
        self.assertLess(
            end_at,
            len(sentence) - 1,
            "the end of the answer arrived only once the typing stopped",
        )
        self.assertTrue(
            finished.is_set(),
            "the answer had not ended while the owner was still typing",
        )

        # Once the answer ends the whole answer stands on the screen with the
        # typed text still in the input window, unsent and unaltered.
        self.assertTrue(
            wait_for(
                lambda: "ANSWERENDS" in compact(self.output.visible()),
                timeout=10.0,
            ),
            "the end of the answer never reached the screen",
        )
        shown = compact(self.output.visible())
        for marker in (
            ["answer begins"]
            + ["P%03d" % number for number in range(total)]
            + ["ANSWERENDS"]
        ):
            self.assertEqual(
                shown.count(marker),
                1,
                "the answer text %r appeared %d times on the screen"
                % (marker, shown.count(marker)),
            )
        self.assertEqual(self.typed_text(), sentence)
        self.assertTrue(self.output.input_shows(sentence))
        self.assertEqual(said, ["go"], "the typed text was sent while typing")

        # Sending the typed message delivers it unchanged.
        os.write(self.write_fd, b"\r")
        self.assertTrue(
            wait_for(lambda: len(said) >= 2, timeout=10.0),
            "the typed message never reached the engine",
        )
        self.assertEqual(
            said[1].split("\n", 1)[0],
            sentence,
            "the message that reached the engine was not the one typed",
        )

    def test_a_one_piece_answer_arrives_while_the_owner_types(self) -> None:
        release = threading.Event()
        said: list = []

        def say(request) -> None:
            said.append(str(request.params.get("text") or ""))
            release.wait(10)
            request.output(
                {"kind": "text", "text": "ONEANSWER whole in one piece"}
            )
            request.result({"ok": True})

        self.addCleanup(release.set)
        self.open({"say": say})
        os.write(self.write_fd, b"go\r")
        self.assertTrue(
            wait_for(lambda: len(said) >= 1, timeout=10.0),
            "the request never reached the engine",
        )
        sentence = "typed before the whole answer arrives at once"
        typed = ""
        answer_at = None
        for index, character in enumerate(sentence):
            elapsed = self.type_key(character)
            typed += character
            self.assertLess(
                elapsed,
                ECHO_BOUND,
                "the character %r waited %.3fs while the answer arrived"
                % (character, elapsed),
            )
            self.assertTrue(self.output.input_shows(typed))
            if index == 5:
                release.set()
            if (
                "ONEANSWER" in compact(self.output.visible())
                and answer_at is None
            ):
                answer_at = index
            time.sleep(0.02)
        self.assertIsNotNone(
            answer_at,
            "the one-piece answer never reached the screen while typing went on",
        )
        self.assertLess(
            answer_at,
            len(sentence) - 1,
            "the one-piece answer arrived only once the typing stopped",
        )
        self.assertTrue(
            wait_for(
                lambda: "ONEANSWER" in compact(self.output.visible()),
                timeout=10.0,
            ),
            "the one-piece answer never reached the screen",
        )
        shown = compact(self.output.visible())
        self.assertEqual(
            shown.count("ONEANSWER"),
            1,
            "the one-piece answer appeared more than once on the screen",
        )
        self.assertEqual(self.typed_text(), sentence)

    def test_a_full_screen_arriving_answer_keeps_coming_while_typing(self) -> None:
        self.columns = 60
        self.lines = 10
        say, began, finished, said = self.answer_with_pieces(
            count=120, interval=0.006, ending="FULLSCREENEND"
        )
        self.open({"say": say})
        os.write(self.write_fd, b"go\r")
        self.assertTrue(
            wait_for(
                lambda: "answer begins" in compact(self.output.visible()),
                timeout=15.0,
            ),
            "the streaming answer never began",
        )
        self.assertTrue(began.wait(5))
        sentence = "typing beside an answer filling the screen"
        typed = ""
        end_at = None
        for index, character in enumerate(sentence):
            elapsed = self.type_key(character)
            typed += character
            self.assertLess(
                elapsed,
                ECHO_BOUND,
                "the character %r waited %.3fs beside a filling screen"
                % (character, elapsed),
            )
            self.assertTrue(self.output.input_shows(typed))
            if "FULLSCREENEND" in compact(self.output.visible()) and end_at is None:
                end_at = index
            if index + 1 < len(sentence):
                time.sleep(0.045)
        self.assertTrue(
            wait_for(
                lambda: "FULLSCREENEND" in compact(self.output.visible()),
                timeout=10.0,
            ),
            "the end of the answer never reached the full screen",
        )
        finished.wait(5)
        self.assertIsNotNone(
            end_at,
            "the answer never finished arriving while the owner typed",
        )
        self.assertLess(
            end_at,
            len(sentence) - 1,
            "the answer arrived only once the typing stopped",
        )
        shown = compact(self.output.visible())
        for marker in (
            ["answer begins"]
            + ["P%03d" % number for number in range(120)]
            + ["FULLSCREENEND"]
        ):
            self.assertEqual(
                shown.count(marker),
                1,
                "the row %r appeared %d times on the full screen"
                % (marker, shown.count(marker)),
            )
        self.assertEqual(self.typed_text(), sentence)
        self.assertEqual(said, ["go"], "the typed text was sent while typing")

    def test_a_long_fast_stream_keeps_both_typing_and_the_answer_moving(self) -> None:
        self.columns = 80
        self.lines = 24
        pieces = 300
        began = threading.Event()
        finished = threading.Event()
        said: list = []

        def say(request) -> None:
            said.append(str(request.params.get("text") or ""))
            request.output({"kind": "text", "text": "LONGSTREAM "})
            began.set()
            for index in range(pieces):
                request.output(
                    {
                        "kind": "text",
                        "text": "C%03d-%s " % (index, "w" * 24),
                    }
                )
                time.sleep(0.004)
            request.output({"kind": "text", "text": "LONGEND"})
            finished.set()
            request.result({"ok": True})

        self.open({"say": say})
        os.write(self.write_fd, b"go\r")
        self.assertTrue(
            wait_for(
                lambda: "LONGSTREAM" in compact(self.output.visible()),
                timeout=15.0,
            ),
            "the long streaming answer never began",
        )
        self.assertTrue(began.wait(5))
        sentence = "typing beside a long fast stream of answer pieces"
        typed = ""
        end_at = None
        for index, character in enumerate(sentence):
            elapsed = self.type_key(character)
            typed += character
            self.assertLess(
                elapsed,
                ECHO_BOUND,
                "the character %r waited %.3fs beside the long stream"
                % (character, elapsed),
            )
            self.assertTrue(self.output.input_shows(typed))
            if "LONGEND" in compact(self.output.visible()) and end_at is None:
                end_at = index
            time.sleep(0.03)
        self.assertTrue(
            wait_for(
                lambda: "LONGEND" in compact(self.output.visible()),
                timeout=15.0,
            ),
            "the end of the long stream never reached the screen",
        )
        finished.wait(5)
        shown = compact(self.output.visible())
        for marker in (
            ["LONGSTREAM"]
            + ["C%03d-" % number for number in range(pieces)]
            + ["LONGEND"]
        ):
            self.assertEqual(
                shown.count(marker),
                1,
                "the row %r appeared %d times on the screen"
                % (marker, shown.count(marker)),
            )
        self.assertEqual(self.typed_text(), sentence)
        self.assertEqual(said, ["go"], "the typed text was sent while typing")

    def test_continuous_fast_typing_never_holds_the_answer_back(self) -> None:
        self.columns = 80
        self.lines = 24
        pieces = 120
        began = threading.Event()
        said: list = []

        def say(request) -> None:
            said.append(str(request.params.get("text") or ""))
            request.output({"kind": "text", "text": "FASTSTART "})
            began.set()
            for index in range(pieces):
                request.output(
                    {"kind": "text", "text": "F%03d %s " % (index, "x" * 16)}
                )
                time.sleep(0.01)
            request.output({"kind": "text", "text": "FASTSTOP"})
            request.result({"ok": True})

        self.open({"say": say})
        os.write(self.write_fd, b"go\r")
        self.assertTrue(
            wait_for(
                lambda: "FASTSTART" in compact(self.output.visible()),
                timeout=15.0,
            ),
            "the streaming answer never began",
        )
        self.assertTrue(began.wait(5))

        typing = threading.Event()
        stop = threading.Event()

        def typist() -> None:
            while not stop.is_set():
                os.write(self.write_fd, b"z")
                time.sleep(0.01)

        thread = threading.Thread(target=typist, daemon=True)
        self.addCleanup(stop.set)
        thread.start()
        try:
            # The answer keeps arriving while the keys keep coming without a
            # pause: the end of the stream shows up while the typist still runs.
            deadline = time.monotonic() + 10.0
            seen = False
            while time.monotonic() < deadline:
                if "FASTSTOP" in compact(self.output.visible()):
                    seen = True
                    break
                if not thread.is_alive():
                    break
                time.sleep(0.005)
            self.assertTrue(
                seen,
                "the answer stopped arriving while the owner kept typing",
            )
            self.assertTrue(thread.is_alive(), "the typist stopped too early")
        finally:
            stop.set()
            thread.join(5)
        shown = compact(self.output.visible())
        for marker in (
            ["FASTSTART"]
            + ["F%03d" % number for number in range(pieces)]
            + ["FASTSTOP"]
        ):
            self.assertEqual(
                shown.count(marker),
                1,
                "the row %r appeared %d times on the screen"
                % (marker, shown.count(marker)),
            )
        self.assertEqual(said, ["go"], "the typed text was sent while typing")

    def test_editing_and_pasting_while_the_answer_arrives(self) -> None:
        say, began, finished, said = self.answer_with_pieces(
            count=24, interval=0.04, ending="EDITEND"
        )
        self.open({"say": say})
        os.write(self.write_fd, b"go\r")
        self.assertTrue(
            wait_for(
                lambda: "answer begins" in compact(self.output.visible()),
                timeout=15.0,
            ),
            "the streaming answer never began",
        )
        self.assertTrue(began.wait(5))

        elapsed = self.type_quickly("helo", "helo")
        self.assertLess(elapsed, ECHO_BOUND)
        os.write(self.write_fd, b"\x1b[D")  # caret left, before the last letter
        self.assertTrue(
            wait_for(lambda: self.session.composer.caret() == 3, timeout=5.0),
            "the caret never moved left inside the text",
        )
        self.typed = "hello"
        elapsed = self.type_until("l", "hello")
        self.assertLess(elapsed, ECHO_BOUND)
        self.assertTrue(self.output.input_shows("hello"))
        os.write(self.write_fd, b"\x7f")  # backspace removes the inserted letter
        self.assertTrue(
            wait_for(lambda: self.output.input_shows("helo"), timeout=5.0),
            "the backspace never changed the input window",
        )
        os.write(self.write_fd, b"\x1b[C")  # caret back to the end
        self.assertTrue(
            wait_for(lambda: self.session.composer.caret() == 4, timeout=5.0),
            "the caret never moved back to the end",
        )
        os.write(self.write_fd, b"\x1b[200~ world\x1b[201~")
        self.assertTrue(
            wait_for(
                lambda: self.output.input_shows("helo world"), timeout=5.0
            ),
            "the pasted text never appeared in the input window",
        )
        self.assertEqual(self.session.composer.text(), "helo world")
        self.assertEqual(said, ["go"], "the typed text was sent while typing")

        self.assertTrue(
            wait_for(
                lambda: "EDITEND" in compact(self.output.visible()),
                timeout=10.0,
            ),
            "the answer never finished arriving while the input was edited",
        )
        finished.wait(5)
        shown = compact(self.output.visible())
        for marker in (
            ["answer begins"]
            + ["P%03d" % number for number in range(24)]
            + ["EDITEND"]
        ):
            self.assertEqual(
                shown.count(marker),
                1,
                "the row %r appeared %d times on the screen"
                % (marker, shown.count(marker)),
            )
        self.assertTrue(self.output.input_shows("helo world"))
        os.write(self.write_fd, b"\r")
        self.assertTrue(
            wait_for(lambda: len(said) >= 2, timeout=10.0),
            "the edited message never reached the engine",
        )
        self.assertEqual(said[1].split("\n", 1)[0], "helo world")

    def test_arriving_rows_above_the_input_window_are_not_rewritten(self) -> None:
        say, began, finished, said = self.answer_with_pieces(
            count=24, interval=0.03, ending="ROWSEND"
        )
        self.open({"say": say})
        os.write(self.write_fd, b"go\r")
        self.assertTrue(
            wait_for(
                lambda: "answer begins" in compact(self.output.visible()),
                timeout=15.0,
            ),
            "the streaming answer never began",
        )
        self.assertTrue(began.wait(5))
        sentence = "keeping the rows above the window as they were written"
        typed = ""
        snapshots: list = []
        for index, character in enumerate(sentence):
            elapsed = self.type_key(character)
            typed += character
            self.assertLess(
                elapsed,
                ECHO_BOUND,
                "the character %r waited %.3fs while the answer arrived"
                % (character, elapsed),
            )
            frame = self.output.input_frame()
            # The frame stays clean: the typed text stands whole inside it,
            # with the prompt on its first row and the border around it.
            self.assertTrue(
                self.output.input_shows(typed),
                "the input frame held %r instead of %r" % (frame, typed),
            )
            snapshots.append(compact(self.output.visible()))
            if index + 1 < len(sentence):
                time.sleep(0.03)
        self.assertTrue(
            wait_for(
                lambda: "ROWSEND" in compact(self.output.visible()),
                timeout=10.0,
            ),
            "the end of the answer never reached the screen",
        )
        finished.wait(5)
        final = compact(self.output.visible())
        for marker in (
            ["answer begins"]
            + ["P%03d" % number for number in range(24)]
            + ["ROWSEND"]
        ):
            self.assertEqual(
                final.count(marker),
                1,
                "the row %r appeared %d times on the screen"
                % (marker, final.count(marker)),
            )
        # Every added row of the answer appears exactly once in the order it
        # was produced, and a row already on the screen keeps its text.
        positions = [final.find(marker) for marker in (
            ["answer begins"] + ["P%03d" % number for number in range(24)] + ["ROWSEND"]
        )]
        self.assertEqual(
            positions,
            sorted(positions),
            "the answer rows did not stand in the order they arrived",
        )
        for shown in snapshots:
            self.assertIn(
                "answer begins",
                shown,
                "an answer row already shown was removed while typing",
            )
        self.assertEqual(self.typed_text(), sentence)
        self.assertEqual(said, ["go"], "the typed text was sent while typing")


class ColourAnswerWhileTypingCase(TypingCase):
    """The same behaviour on the coloured terminal the owner reads."""

    columns = 80
    lines = 16

    def open(self, state: dict = None):
        self.state = dict(state or {})
        self.daemon = start_daemon(
            self,
            self.home / "engine-home",
            handler=state_handler(self.state, None),
        )
        os.environ.clear()
        os.environ.update(
            {
                "TERM": "xterm-256color",
                "FORGEL_HOME": str(self.daemon.home),
                "FORGEL_CODE_HOME": str(self.home / "config"),
                "FORGEL_CODE_NO_DAEMON": "1",
            }
        )
        read_fd, self.write_fd = os.pipe()
        self.reader_fd = read_fd
        self.input = PipeInput(read_fd)
        self.output = TerminalOutput(self.columns, self.lines)
        self.session = interactive.InteractiveSession(
            Engine("forgel"),
            Session(self.home / "config" / "session.json"),
            self.output,
            self.input,
            terminal=Terminal(
                self.output,
                self.input,
                size=(self.columns, self.lines),
            ),
            place=str(self.home / "place"),
        )
        self.typed = ""
        self.outcome: list = []
        self.session_thread = threading.Thread(
            target=lambda: self.outcome.append(self.session.run()), daemon=True
        )
        self.session_thread.start()
        self.assertTrue(
            wait_for(lambda: PROMPT in self.output.visible()),
            "the session never drew its input window",
        )
        return self.session

    def test_a_marked_up_answer_keeps_arriving_while_the_owner_types(self) -> None:
        began = threading.Event()
        finished = threading.Event()
        said: list = []
        pieces = [
            "# Heading **bold** and `code`\n\n",
            "A paragraph with *emphasis* that keeps growing ",
            "while the owner types beside it, ",
            "still arriving piece by piece ",
            "until the marked up answer ends.",
        ]

        def say(request) -> None:
            said.append(str(request.params.get("text") or ""))
            request.output({"kind": "text", "text": "MARKED "})
            began.set()
            for piece in pieces:
                request.output({"kind": "text", "text": piece})
                time.sleep(0.15)
            request.output({"kind": "text", "text": " MARKEDEND"})
            finished.set()
            request.result({"ok": True})

        self.open({"say": say})
        os.write(self.write_fd, b"go\r")
        self.assertTrue(
            wait_for(
                lambda: "MARKED" in compact(self.output.visible()),
                timeout=15.0,
            ),
            "the marked-up answer never began",
        )
        self.assertTrue(began.wait(5))
        sentence = "typing while a marked up answer arrives in its pieces"
        typed = ""
        end_at = None
        for index, character in enumerate(sentence):
            elapsed = self.type_key(character)
            typed += character
            self.assertLess(
                elapsed,
                ECHO_BOUND,
                "the character %r waited %.3fs beside a marked up answer"
                % (character, elapsed),
            )
            self.assertTrue(self.output.input_shows(typed))
            if "MARKEDEND" in compact(self.output.visible()) and end_at is None:
                end_at = index
            if index + 1 < len(sentence):
                time.sleep(0.04)
        self.assertTrue(
            wait_for(
                lambda: "MARKEDEND" in compact(self.output.visible()),
                timeout=10.0,
            ),
            "the marked-up answer never finished on the screen",
        )
        finished.wait(5)
        self.assertIsNotNone(
            end_at,
            "the marked-up answer never finished arriving while the owner typed",
        )
        self.assertLess(
            end_at,
            len(sentence) - 1,
            "the marked-up answer arrived only once the owner stopped typing",
        )
        shown = self.output.visible()
        self.assertEqual(
            shown.count("Heading bold and code"),
            1,
            "the heading row was repeated or rewritten:\n%s" % shown,
        )
        self.assertEqual(
            shown.count("A paragraph with emphasis that keeps growing"),
            1,
            "the paragraph row was repeated or rewritten:\n%s" % shown,
        )
        self.assertNotIn("**", shown, "the markup characters stayed on the screen")
        self.assertNotIn("`", shown, "the code marker stayed on the screen")
        self.assertEqual(self.typed_text(), sentence)
        self.assertEqual(said, ["go"], "the typed text was sent while typing")

    def test_typing_beside_a_long_answer_that_keeps_arriving_meets_the_bound(
        self,
    ) -> None:
        pieces = 400
        began = threading.Event()
        finished = threading.Event()
        said: list = []

        def say(request) -> None:
            said.append(str(request.params.get("text") or ""))
            request.output(
                {
                    "kind": "text",
                    "text": "LONGANSWERBEGIN\n"
                    + "\n".join(
                        "row %05d of a long marked up *answer* with `code`"
                        % index
                        for index in range(4000)
                    ),
                }
            )
            began.set()
            for index in range(pieces):
                request.output(
                    {
                        "kind": "text",
                        "text": "\npiece %03d of the answer keeps arriving "
                        "with *markup* and `code`" % index,
                    }
                )
                time.sleep(0.004)
            request.output({"kind": "text", "text": "\nLONGANSWEREND"})
            finished.set()
            request.result({"ok": True})

        self.open({"say": say})
        os.write(self.write_fd, b"go\r")
        self.assertTrue(
            wait_for(
                lambda: "LONGANSWERBEGIN" in self.output.visible(),
                timeout=30.0,
            ),
            "the long answer never began",
        )
        self.assertTrue(began.wait(20))
        self.assertTrue(
            wait_for(
                lambda: "row 03999" in self.output.visible(), timeout=30.0
            ),
            "the long answer never reached the screen",
        )
        sentence = "typing beside a long answer that keeps arriving"
        typed = ""
        for index, character in enumerate(sentence):
            elapsed = self.type_key(character)
            typed += character
            self.assertLess(
                elapsed,
                ECHO_BOUND,
                "the character %r waited %.3fs beside the long arriving "
                "answer" % (character, elapsed),
            )
            self.assertTrue(self.output.input_shows(typed))
            if index + 1 < len(sentence):
                time.sleep(0.02)
        self.assertTrue(
            wait_for(
                lambda: "LONGANSWEREND" in compact(self.output.visible()),
                timeout=20.0,
            ),
            "the end of the long answer never reached the screen",
        )
        finished.wait(5)
        shown = compact(self.output.visible())
        for marker in (
            "LONGANSWERBEGIN",
            "row 03999",
            "piece 000",
            "piece %03d" % (pieces - 1),
            "LONGANSWEREND",
        ):
            self.assertEqual(
                shown.count(marker),
                1,
                "the row %r appeared %d times on the screen"
                % (marker, shown.count(marker)),
            )
        self.assertEqual(self.typed_text(), sentence)
        self.assertEqual(said, ["go"], "the typed text was sent while typing")


if __name__ == "__main__":  # pragma: no cover - manual run
    unittest.main()
