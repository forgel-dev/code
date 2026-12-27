"""Pressing Enter in the input window sends what was typed there.

The input window stays the owner's message editor even while the structured
task list or a task's detail is open above it: once text is being composed
there, Enter sends that text and leaves the input empty, and the arrows and
in-line editing keep working on the message. With an empty input window the
task list still takes its own keys, so Enter opens the selected task's detail
exactly as before.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import slash  # noqa: E402
from forgel_code.keys import Key  # noqa: E402
from tests.test_slash import wait_for  # noqa: E402
from tests.test_task_list_view import ViewCase, task  # noqa: E402


class EnterSendTest(ViewCase):
    """Enter sends the typed message, including over the task list view."""

    def said(self) -> list:
        """The free-text requests the engine was asked to carry out."""
        return [entry for entry in self.calls() if entry[:1] == ["say"]]

    def test_enter_sends_the_typed_message_while_the_task_list_is_open(self) -> None:
        self.set_payloads(
            [
                task("t-1", "running", "build the parser", release="0.10.0"),
                task("t-2", "ready", "write the docs", release="0.10.0"),
            ],
            {"ok": True, "release": {"version": "0.10.0", "state": "running"}},
        )
        self.open()
        self.open_tasks()
        self.assertIsNotNone(self.session.composition.task_view)

        self.type("the typed message")
        self.assertEqual(self.session.composer.text(), "the typed message")
        self.press("enter")

        self.assertTrue(
            wait_for(lambda: self.said() != []),
            "Enter did not send the typed message over the task list:\n%s"
            % self.drawn(),
        )
        entry = self.said()[-1]
        self.assertEqual(entry[:2], ["say", "--text"])
        self.assertTrue(entry[2].startswith("the typed message\n"), entry)
        self.assertEqual(entry[-1], "--json")
        self.assertEqual(self.session.composer.text(), "")
        self.assertIsNone(self.session.composition.task_view)
        self.wait_idle()

    def test_enter_sends_the_typed_message_while_a_task_detail_is_open(self) -> None:
        self.set_payloads(
            [
                task(
                    "t-1",
                    "running",
                    "build the parser",
                    release="0.10.0",
                    requirements="# Parser plan",
                )
            ],
            {"ok": True, "release": {"version": "0.10.0", "state": "running"}},
        )
        self.open()
        self.open_tasks()
        self.press("enter")
        self.assertEqual(self.session.composition.task_view["mode"], "detail")

        self.type("send from the detail")
        self.press("enter")

        self.assertTrue(
            wait_for(lambda: self.said() != []),
            "Enter did not send the typed message over the task detail:\n%s"
            % self.drawn(),
        )
        entry = self.said()[-1]
        self.assertEqual(entry[:2], ["say", "--text"])
        self.assertTrue(entry[2].startswith("send from the detail\n"), entry)
        self.assertEqual(entry[-1], "--json")
        self.assertEqual(self.session.composer.text(), "")
        self.assertIsNone(self.session.composition.task_view)
        self.wait_idle()

    def test_arrows_and_in_line_editing_work_on_the_message_over_the_task_list(
        self,
    ) -> None:
        self.set_payloads(
            [
                task("t-1", "running", "build the parser", release="0.10.0"),
                task("t-2", "ready", "write the docs", release="0.10.0"),
            ],
            {"ok": True, "release": {"version": "0.10.0", "state": "running"}},
        )
        self.open()
        self.open_tasks()
        index = self.session.composition.task_view["index"]

        self.type("hello")
        self.press("left")
        self.type("X")
        self.assertEqual(self.session.composer.text(), "hellXo")
        self.assertEqual(
            self.session.composition.task_view["index"],
            index,
            "the arrows moved the task list while the message was being edited",
        )

        self.press("delete-line")
        self.assertEqual(self.session.composer.text(), "")
        self.session.dispatch(Key("paste", "one\ntwo"))
        self.assertEqual(self.session.composer.text(), "one\ntwo")
        self.press("up")
        self.type("!")
        self.assertEqual(self.session.composer.text(), "one!\ntwo")

    def test_enter_with_an_empty_input_window_still_opens_the_task_detail(
        self,
    ) -> None:
        self.set_payloads(
            [
                task(
                    "t-1",
                    "running",
                    "build the parser",
                    release="0.10.0",
                    requirements="# Parser plan",
                )
            ],
            {"ok": True, "release": {"version": "0.10.0", "state": "running"}},
        )
        self.open()
        self.open_tasks()

        self.press("enter")

        self.assertEqual(self.session.composition.task_view["mode"], "detail")
        self.assertIn("Parser plan", self.drawn())

    def test_enter_accepts_a_slash_suggestion_instead_of_sending_raw_text(
        self,
    ) -> None:
        self.open()
        offered = list(slash.COMMANDS)
        self.assertGreater(len(offered), 1)
        self.type("/")
        self.press("down")
        self.press("enter")

        self.assertTrue(
            wait_for(lambda: self.calls() != []),
            "Enter did not run the highlighted suggestion:\n%s" % self.drawn(),
        )
        forwarded = [entry for entry in self.calls() if entry[:1] == [offered[1]]]
        self.assertTrue(forwarded, self.calls())
        self.assertEqual(forwarded[-1], [offered[1], "--json"])
        self.assertEqual(self.said(), [])
        self.wait_idle()

    def test_pasting_lines_only_fills_the_input_and_a_later_enter_sends_it(
        self,
    ) -> None:
        self.open()
        block = "first line\nsecond line"
        self.session.dispatch(Key("paste", block))
        self.assertEqual(self.session.composer.text(), block)
        self.assertEqual(self.said(), [])

        self.press("enter")
        self.assertTrue(
            wait_for(lambda: self.said() != []),
            "Enter did not send the pasted message:\n%s" % self.drawn(),
        )
        self.assertEqual(self.said()[-1], ["say", "--text", block, "--json"])
        self.assertEqual(self.session.composer.text(), "")
        self.wait_idle()


if __name__ == "__main__":
    unittest.main()
