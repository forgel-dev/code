"""Key material never reaches the session screen."""

from __future__ import annotations

import io
import json
import os
import shlex
import stat
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from forgel_code import interactive  # noqa: E402
from forgel_code.engine import Engine  # noqa: E402
from forgel_code.session import Session  # noqa: E402
from tests.fake_daemon import response_handler, start_daemon  # noqa: E402

RELEASE = {"ok": True, "release": {"version": "0.1.1", "state": "open"}}

# A daemon whose reply and whose task titles carry key material.
REPLY = {
    "*": RELEASE,
    "say": {
        "ok": True,
        "reply": "'token': 'abc123' and the token: abc123 was stored",
    },
    "tasks": {
        "ok": True,
        "tasks": [{"id": "t-1", "state": "ready", "title": "use password=hunter2"}],
    },
}

# A daemon that fails with key material in its error message.
ERROR = {"*": {"__error__": ("operation_failed", "denied: password: hunter2")}}

# A daemon whose reply puts the values of a label on the next line and
# prefixes them with punctuation.
NEWLINE_REPLY = {
    "*": RELEASE,
    "say": {
        "ok": True,
        "reply": "stored values:\npassword:\nhunter2\ntoken: !abc123",
    },
}


class RedactFormTest(unittest.TestCase):
    def test_a_colon_joined_value_is_masked(self) -> None:
        self.assertEqual(
            interactive.redact("password: hunter2"), "password: [redacted]"
        )
        self.assertEqual(
            interactive.redact("password:hunter2"), "password:[redacted]"
        )
        self.assertEqual(interactive.redact("token:abc123"), "token:[redacted]")

    def test_an_equals_joined_value_is_masked(self) -> None:
        self.assertEqual(
            interactive.redact("password=hunter2"), "password=[redacted]"
        )
        self.assertEqual(
            interactive.redact("password = hunter2"), "password = [redacted]"
        )

    def test_every_separator_character_stays_visible(self) -> None:
        for text, shown in (
            ("password==hunter2", "password==[redacted]"),
            ("token::abc", "token::[redacted]"),
            ("password = = hunter2", "password = = [redacted]"),
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text), shown)

    def test_a_quoted_value_is_masked_between_its_quotes(self) -> None:
        for text, shown in (
            ('password: "hunter2 and more"', 'password: "[redacted]"'),
            ("password: 'hunter2 and more'", "password: '[redacted]'"),
            ("password: `hunter2 and more`", "password: `[redacted]`"),
            ("password: «hunter2 and more»", "password: «[redacted]»"),
            ('password "hunter2 and more"', 'password "[redacted]"'),
            ('password: "hunter2 and more', 'password: "[redacted]'),
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text), shown)

    def test_a_single_quoted_label_keeps_its_quotes_and_masks_the_value(self) -> None:
        for text, shown in (
            ("'token': 'abc123'", "'token': '[redacted]'"),
            ("'password'='hunter2'", "'password'='[redacted]'"),
            ("the 'secret': 'swordfish' stays", "the 'secret': '[redacted]' stays"),
            ("'api-key': 'ab-12 cd'", "'api-key': '[redacted]'"),
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text), shown)

    def test_a_double_quoted_label_keeps_its_quotes_and_masks_the_value(self) -> None:
        for text, shown in (
            ('"token": "abc123"', '"token": "[redacted]"'),
            ('"password" = "hunter2 and more"', '"password" = "[redacted]"'),
            ('"secret" : "swordfish"', '"secret" : "[redacted]"'),
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text), shown)

    def test_a_json_style_label_masks_its_value(self) -> None:
        for text, shown in (
            ('{"token":"abc123"}', '{"token":"[redacted]"}'),
            ('{"password":"hunter2"}', '{"password":"[redacted]"}'),
            (
                '{"key": "abc123", "release": "0.1.1"}',
                '{"key": "[redacted]", "release": "0.1.1"}',
            ),
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text), shown)

    def test_a_quoted_label_masks_an_unquoted_value(self) -> None:
        for text, shown in (
            ("'token': abc123 now", "'token': [redacted] now"),
            ('"password": hunter2, rest', '"password": [redacted], rest'),
            ("'secret'=swordfish", "'secret'=[redacted]"),
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text), shown)

    def test_a_quoted_label_keeps_repeated_separators_visible(self) -> None:
        for text, shown in (
            ("'token':: abc123", "'token':: [redacted]"),
            ('"token" == "abc123"', '"token" == "[redacted]"'),
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text), shown)

    def test_a_quoted_label_does_not_mask_its_neighbours(self) -> None:
        for text in (
            'the word "token" appears here',
            "say 'password' please",
            '"secret" is missing',
            "the 'token' was rotated.",
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text), text)

    def test_a_whitespace_joined_value_still_is_masked(self) -> None:
        self.assertEqual(interactive.redact("token abc"), "token [redacted]")
        self.assertEqual(interactive.redact("the token abc"), "the token [redacted]")
        self.assertEqual(
            interactive.redact("set password swordfish"), "set password [redacted]"
        )

    def test_an_authorization_scheme_stays_visible(self) -> None:
        self.assertEqual(
            interactive.redact("Authorization: Bearer abc123"),
            "Authorization: Bearer [redacted]",
        )
        self.assertEqual(
            interactive.redact("the token Bearer secretvalue"),
            "the token Bearer [redacted]",
        )

    def test_a_russian_label_is_masked(self) -> None:
        self.assertEqual(interactive.redact("пароль: hunter2"), "пароль: [redacted]")
        self.assertEqual(interactive.redact("Пароль=hunter2"), "Пароль=[redacted]")
        self.assertEqual(interactive.redact("токен abc123"), "токен [redacted]")
        self.assertEqual(interactive.redact("токен: abc123"), "токен: [redacted]")

    def test_a_compound_label_is_masked(self) -> None:
        for text, shown in (
            ("db_password=hunter2", "db_password=[redacted]"),
            ("aws.secret.key: hunter2", "aws.secret.key: [redacted]"),
            ("api-key=hunter2", "api-key=[redacted]"),
            ("AWS_SECRET_ACCESS_KEY=abc123", "AWS_SECRET_ACCESS_KEY=[redacted]"),
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text), shown)

    def test_a_mentioned_label_is_left_alone(self) -> None:
        for text in (
            "Password updated.",
            "Secret rotation scheduled",
            "the token is missing",
            "rotate the password please",
            "send the secret later",
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text), text)

    def test_secret_free_text_is_unchanged(self) -> None:
        for text in (
            "",
            "release: 0.1.1 open",
            "tasks: (none) -- punctuation, spacing and wording stay!",
            "нажмите на кнопку (дважды)!",
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text), text)

    def test_redaction_is_idempotent(self) -> None:
        for text in (
            "password: hunter2",
            "password==hunter2",
            'password: "hunter2 and more"',
            "token abc",
            "Authorization: Bearer abc123",
            "пароль: hunter2",
            "db_password=hunter2",
            "'token': 'abc123'",
            '"token": "abc123"',
            '{"token":"abc123"}',
            "'token': abc123",
        ):
            with self.subTest(text=text):
                once = interactive.redact(text)
                self.assertEqual(interactive.redact(once), once)
                self.assertIn("[redacted]", once)
                self.assertEqual(once.count("[redacted]"), 1)

    def test_each_masked_value_carries_exactly_one_marker(self) -> None:
        for text in (
            "password: hunter2",
            "password==hunter2",
            'password: "hunter2 and more"',
            "'token': 'abc123'",
            '"token": "abc123"',
            '{"token":"abc123"}',
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text).count("[redacted]"), 1)

    def test_no_character_of_a_quoted_secret_stays_visible(self) -> None:
        for text, secret in (
            ("'token': 'abc123'", "abc123"),
            ('"token": "abc123"', "abc123"),
            ('{"token":"abc123"}', "abc123"),
            ("'token': abc123 tail", "abc123"),
        ):
            with self.subTest(text=text):
                self.assertNotIn(secret, interactive.redact(text))


class LineBreakAndPunctuationFormTest(unittest.TestCase):
    def test_a_value_on_the_line_after_a_colon_is_masked(self) -> None:
        self.assertEqual(
            interactive.redact("password:\nhunter2"), "password:\n[redacted]"
        )
        self.assertEqual(
            interactive.redact("token=\nabc123"), "token=\n[redacted]"
        )

    def test_a_value_on_the_line_after_the_label_is_masked(self) -> None:
        self.assertEqual(
            interactive.redact("password\nhunter2"), "password\n[redacted]"
        )
        self.assertEqual(
            interactive.redact("the token\nabc123"), "the token\n[redacted]"
        )

    def test_any_whitespace_with_a_line_break_separates(self) -> None:
        for text, shown in (
            ("password:\r\nhunter2", "password:\r\n[redacted]"),
            ("password: \n \t hunter2", "password: \n \t [redacted]"),
            ("пароль=\nhunter2", "пароль=\n[redacted]"),
            ("aws.secret.key: \nhunter2", "aws.secret.key: \n[redacted]"),
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text), shown)

    def test_other_lines_stay_character_for_character(self) -> None:
        text = "release: 0.1.1\npassword: hunter2\nstate: open\n"
        self.assertEqual(
            interactive.redact(text),
            "release: 0.1.1\npassword: [redacted]\nstate: open\n",
        )

    def test_a_value_on_the_next_line_keeps_the_line_count(self) -> None:
        text = "first line\npassword:\nhunter2\nlast line\n"
        shown = interactive.redact(text)
        self.assertEqual(shown.count("\n"), text.count("\n"))
        self.assertEqual(shown, "first line\npassword:\n[redacted]\nlast line\n")

    def test_punctuation_before_a_value_is_masked_with_it(self) -> None:
        for text, shown in (
            ("password: !hunter2", "password: [redacted]"),
            ("password: !hunter2 and more", "password: [redacted] and more"),
            ("password == !hunter2", "password == [redacted]"),
            ("token=@abc123", "token=[redacted]"),
            ("secret: #swordfish", "secret: [redacted]"),
            ("aws.secret.key: !abc-123", "aws.secret.key: [redacted]"),
            ("пароль: !hunter2", "пароль: [redacted]"),
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text), shown)

    def test_a_bracketed_value_is_masked_with_its_brackets(self) -> None:
        for text, shown in (
            ("password: [hunter2]", "password: [redacted]"),
            ("token=[abc123]", "token=[redacted]"),
            ("secret: [swordfish and more]", "secret: [redacted]"),
            ("пароль: [hunter2]", "пароль: [redacted]"),
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text), shown)

    def test_a_label_without_a_value_stays_as_written(self) -> None:
        for text in (
            "password:",
            "password:\n",
            "password:\n\n",
            "the secret:",
            "the token\nis missing",
            "the password\nwas rotated",
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text), text)

    def test_secret_free_multiline_text_is_unchanged(self) -> None:
        for text in (
            "release: 0.1.1 open\nstate: open\n",
            "tasks: (none)\n-- punctuation, spacing and wording stay!\n",
            "нажмите на кнопку (дважды)!\nи ещё раз\n",
            "line one\nline two\n",
        ):
            with self.subTest(text=text):
                self.assertEqual(interactive.redact(text), text)

    def test_the_new_forms_are_idempotent_and_carry_one_marker(self) -> None:
        for text, secret in (
            ("password:\nhunter2", "hunter2"),
            ("password\nhunter2", "hunter2"),
            ("password: !hunter2", "hunter2"),
            ("token=@abc123", "abc123"),
            ("password: [hunter2]", "hunter2"),
            ("пароль=\nhunter2", "hunter2"),
        ):
            with self.subTest(text=text):
                once = interactive.redact(text)
                self.assertNotIn(secret, once)
                self.assertEqual(once.count("[redacted]"), 1)
                self.assertEqual(interactive.redact(once), once)


class ScreenMaskingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.backup = dict(os.environ)
        self.addCleanup(self._restore)

    def _restore(self) -> None:
        os.environ.clear()
        os.environ.update(self.backup)

    def run_session(self, responses, lines) -> str:
        start_daemon(
            self, self.home / "engine-home", handler=response_handler(responses)
        )
        out = io.StringIO()
        session = interactive.InteractiveSession(
            Engine(str(self.home / "forgel")),
            Session(self.home / "session" / "session.json"),
            out,
            io.StringIO("".join(line + "\n" for line in lines)),
        )
        session.run()
        return out.getvalue()

    def test_an_engine_reply_is_masked_before_display(self) -> None:
        text = self.run_session(REPLY, ["hello there"])
        self.assertNotIn("abc123", text)
        self.assertIn("token: [redacted]", text)

    def test_a_quoted_label_in_an_engine_reply_is_masked(self) -> None:
        text = self.run_session(REPLY, ["hello there"])
        self.assertNotIn("abc123", text)
        self.assertIn("'token': '[redacted]'", text)

    def test_engine_state_shown_in_the_session_is_masked(self) -> None:
        text = self.run_session(REPLY, ["hello there"])
        self.assertNotIn("hunter2", text)
        self.assertIn("password=[redacted]", text)

    def test_an_engine_error_is_masked_before_display(self) -> None:
        text = self.run_session(ERROR, ["hello there"])
        self.assertNotIn("hunter2", text)
        self.assertIn("[redacted]", text)

    def test_a_value_on_the_next_line_of_a_reply_is_masked(self) -> None:
        text = self.run_session(NEWLINE_REPLY, ["hello there"])
        self.assertNotIn("hunter2", text)
        self.assertIn("password:\n[redacted]", text)
        self.assertIn("token: [redacted]", text)


if __name__ == "__main__":
    unittest.main()
