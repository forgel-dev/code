"""Tests for the ``forgel-code`` client against a stand-in engine."""

from __future__ import annotations

import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "forgel_code"

sys.path.insert(0, str(ROOT))

from tests.fake_daemon import start_daemon  # noqa: E402

# The stub mirrors the real engine's ``task`` parser: the action is a required
# positional argument (``accept``/``reject``/...), the option set is fixed and
# ``--accept`` is an option that takes a value. A client that invents
# ``--reason`` or calls ``forgel task --accept --task X`` therefore fails here
# exactly as it fails against the engine.
#
# ``FORGEL_STUB_MODE`` models the engine shapes the client must handle:
#   * ``error``               - plain failure, exit 3, text on stderr;
#   * ``structured-error``    - ``{"ok": false, "error": {...}}`` with exit 0;
#   * ``structured-error-string`` - the same with a string ``error``;
#   * ``no-task-action``      - no ``task`` command at all (exit 2, text);
#   * ``no-task-action-ru``   - the same with a non-English message;
#   * ``usage-other``         - exit 2 with a structured non-usage error;
#   * ``noisy``               - a log line with ``{`` before the JSON answer;
#   * ``garbage``             - output with no decodable JSON object;
#   * ``non-ascii``           - UTF-8 text in the answer;
#   * ``stdin``               - records whatever arrives on stdin;
#   * ``sleep``               - never answers until it is stopped.
STUB_ENGINE = textwrap.dedent(
    """\
    import json
    import os
    import sys
    import time

    argv = sys.argv[1:]
    with open(os.environ["FORGEL_STUB_ARGV"], "w", encoding="utf-8") as handle:
        json.dump(argv, handle)

    mode = os.environ.get("FORGEL_STUB_MODE", "ok")


    def emit(payload, code=0):
        sys.stdout.write(json.dumps(payload, ensure_ascii=False))
        sys.stdout.write(chr(10))
        sys.stdout.flush()
        sys.exit(code)


    if argv[:1] == ["version"]:
        version = os.environ.get("FORGEL_STUB_VERSION", "0.9.0")
        emit({"ok": True, "kind": "version", "text": version, "version": version})

    if mode == "sleep":
        time.sleep(float(os.environ.get("FORGEL_STUB_SLEEP", "10")))
        emit({"ok": True})

    if mode == "stdin":
        data = sys.stdin.buffer.read()
        with open(os.environ["FORGEL_STUB_STDIN"], "wb") as handle:
            handle.write(data)
        emit({"ok": True, "stdin_bytes": len(data)})

    if mode == "non-ascii":
        emit({"ok": True, "text": "Привет, мир"})

    if mode == "noisy":
        sys.stdout.write("log line with a brace { and no json here")
        sys.stdout.write(chr(10))
        emit(json.loads(os.environ["FORGEL_STUB_PAYLOAD"]))

    if mode == "garbage":
        sys.stdout.write("engine fell over before answering: {broken")
        sys.stdout.write(chr(10))
        sys.exit(0)

    if mode == "structured-error":
        emit(
            {
                "ok": False,
                "error": {
                    "code": "task_closed",
                    "kind": "conflict",
                    "message": "task is already closed",
                },
            },
            0,
        )

    if mode == "structured-error-string":
        emit({"ok": False, "error": "the milestone is missing"}, 0)

    if mode == "usage-other":
        emit({"ok": False, "error": {"code": "validation", "message": "bad"}}, 2)

    if mode == "error":
        sys.stderr.write("engine refused: task is already closed")
        sys.stderr.write(chr(10))
        sys.exit(3)

    if mode in ("no-task-action", "no-task-action-ru") and argv[:1] == ["task"]:
        if mode == "no-task-action":
            sys.stderr.write("engine: unknown command 'task'")
        else:
            sys.stderr.write("движок: неизвестная команда 'task'")
        sys.stderr.write(chr(10))
        sys.exit(2)

    # Argument contract of the engine's ``task`` command.
    TASK_ACTIONS = ("accept", "reject", "retry", "cancel", "add")
    TASK_VALUE_OPTIONS = {
        "--task",
        "--actor",
        "--notes",
        "--title",
        "--require",
        "--accept",
        "--constraint",
        "--repo",
        "--test-command",
        "--project",
    }
    TASK_FLAGS = {"--json"}

    if argv[:1] == ["task"]:
        if len(argv) < 2 or argv[1].startswith("-"):
            sys.stderr.write(
                "engine: the following arguments are required: action"
            )
            sys.stderr.write(chr(10))
            sys.exit(2)
        action = argv[1]
        if action not in TASK_ACTIONS:
            sys.stderr.write(
                "engine: argument action: invalid choice: '%s'" % action
            )
            sys.stderr.write(chr(10))
            sys.exit(2)
        index = 2
        while index < len(argv):
            token = argv[index]
            if token in TASK_VALUE_OPTIONS:
                index += 1
                if index >= len(argv):
                    sys.stderr.write(
                        "engine: argument %s: expected one argument" % token
                    )
                    sys.stderr.write(chr(10))
                    sys.exit(2)
            elif token not in TASK_FLAGS:
                sys.stderr.write("engine: unrecognized arguments: %s" % token)
                sys.stderr.write(chr(10))
                sys.exit(2)
            index += 1

    if argv[:1] == ["use"] and len(argv) < 2:
        sys.stderr.write("engine: use needs a project key")
        sys.stderr.write(chr(10))
        sys.exit(2)

    emit(json.loads(os.environ["FORGEL_STUB_PAYLOAD"]))
    """
)

PAYLOAD = {
    "ok": True,
    "tasks": [
        {"id": "t-1", "state": "ready", "title": "add a login screen"},
        {"id": "t-2", "state": "done", "title": "write the docs"},
    ],
}

# Every command from the Pareto scope with the engine argv it must produce
# while no project has been selected yet. The engine's own ``--json`` flag is
# appended by the client.
COMMAND_CASES = [
    (
        ("say", "add", "a", "login", "screen"),
        ["say", "--text", "add a login screen"],
    ),
    (("status",), ["status"]),
    (("tasks",), ["tasks"]),
    (("task", "t-1"), ["tasks"]),
    (
        ("rework", "t-1", "the", "button", "is", "dead"),
        [
            "task",
            "reject",
            "--task",
            "t-1",
            "--notes",
            "the button is dead",
        ],
    ),
    (("resume",), ["resume"]),
    (("pause",), ["pause"]),
    (("plan",), ["plan"]),
    (("plan", "ship", "v1"), ["plan", "--goal", "ship v1"]),
    (
        ("plan", "--milestone", "m-1", "ship", "v1"),
        ["plan", "m-1", "--goal", "ship v1"],
    ),
    (("history",), ["history"]),
    (("projects",), ["projects"]),
    (("session",), ["session"]),
    (("use", "other"), ["use", "other"]),
]


def _write_stub(directory: Path) -> Path:
    """Write a launcher that starts the stub with this test interpreter.

    The interpreter is reached through a POSIX shell, so a Python installed
    under a path with spaces still works and the stub does not depend on a
    ``#!`` line the kernel could truncate.
    """
    stub = directory / "forgel"
    script = directory / "forgel_stub.py"
    script.write_text(STUB_ENGINE, encoding="utf-8")
    stub.write_text(
        '#!/bin/sh\nexec %s %s "$@"\n'
        % (shlex.quote(sys.executable), shlex.quote(str(script))),
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return stub


class ClientTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin_dir = self.home / "bin"
        self.bin_dir.mkdir()
        self.argv_file = self.home / "argv.json"
        self.stdin_file = self.home / "stdin.bin"
        _write_stub(self.bin_dir)
        self.daemon = start_daemon(self, self.home / "engine-home")

        self.env = dict(os.environ)
        self.env["PATH"] = str(self.bin_dir) + os.pathsep + self.env.get("PATH", "")
        self.env["FORGEL_CODE_HOME"] = str(self.home / "session")
        self.env["FORGEL_HOME"] = str(self.daemon.home)
        self.env["FORGEL_STUB_ARGV"] = str(self.argv_file)
        self.env["FORGEL_STUB_STDIN"] = str(self.stdin_file)
        self.env["FORGEL_STUB_PAYLOAD"] = json.dumps(PAYLOAD)
        for name in (
            "FORGEL_STUB_MODE",
            "FORGEL_ENGINE",
            "FORGEL_STUB_SLEEP",
        ):
            self.env.pop(name, None)
        self.daemon.env = self.env

    def run_client(self, *args: str):
        import contextlib
        import io

        from forgel_code.cli import main

        stdout, stderr = io.StringIO(), io.StringIO()
        old_env = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.env)
        try:
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = main(list(args))
        finally:
            os.environ.clear()
            os.environ.update(old_env)
        return code, stdout.getvalue(), stderr.getvalue()

    def last_engine_argv(self):
        return json.loads(self.argv_file.read_text(encoding="utf-8"))

    def run_stub(self, *args: str):
        return subprocess.run(
            [str(self.bin_dir / "forgel"), *args],
            capture_output=True,
            text=True,
            env=self.env,
        )

    def assert_single_json_error(self, stdout: str) -> dict:
        self.assertEqual(stdout.count("\n"), 1, stdout)
        parsed = json.loads(stdout)
        self.assertIsInstance(parsed, dict)
        self.assertFalse(parsed["ok"])
        self.assertTrue(str(parsed["error"]).strip())
        self.assertNotIn("usage:", stdout.lower())
        return parsed


class HelpTest(unittest.TestCase):
    def test_scope_commands_are_exactly_the_pareto_set(self) -> None:
        from forgel_code.cli import COMMANDS

        self.assertEqual(
            sorted(COMMANDS),
            sorted(
                [
                    "say",
                    "status",
                    "tasks",
                    "task",
                    "rework",
                    "resume",
                    "pause",
                    "plan",
                    "history",
                    "projects",
                    "session",
                    "use",
                    "config",
                ]
            ),
        )

    def test_help_lists_the_commands_and_nothing_else(self) -> None:
        from forgel_code.cli import COMMANDS, build_parser

        parser = build_parser()
        actions = [
            action
            for action in parser._subparsers._group_actions[0].choices  # type: ignore[union-attr]
        ]
        self.assertEqual(sorted(actions), sorted(COMMANDS))
        text = parser.format_help()
        for command in COMMANDS:
            self.assertIn(command, text)
        self.assertNotIn("accept", COMMANDS)
        self.assertNotIn("accept", text)

    def test_global_options_are_declared_once(self) -> None:
        text = (SRC / "cli.py").read_text(encoding="utf-8")
        lines = [line.strip() for line in text.splitlines()]
        self.assertEqual(lines.count('"--json",'), 1, text)
        self.assertEqual(lines.count('"--engine",'), 1, text)


class CliSmokeTests(unittest.TestCase):
    """``forgel-code --help`` and ``forgel-code --version`` exit 0."""

    def run_main(self, *args: str):
        import contextlib
        import io

        from forgel_code.cli import main

        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_help_exits_zero_and_lists_the_commands(self) -> None:
        code, stdout, stderr = self.run_main("--help")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stderr, "")
        for command in ("say", "status", "plan", "use"):
            self.assertIn(command, stdout)

    def test_command_help_exits_zero(self) -> None:
        code, stdout, stderr = self.run_main("plan", "--help")
        self.assertEqual(code, 0, stderr)
        self.assertIn("--milestone", stdout)

    def test_version_exits_zero_and_prints_the_client_version(self) -> None:
        from forgel_code import MIN_ENGINE_VERSION, __version__

        code, stdout, stderr = self.run_main("--version")
        self.assertEqual(code, 0, stderr)
        lines = stdout.strip().splitlines()
        self.assertEqual(lines[0], "forgel-code %s" % __version__)
        self.assertIn(MIN_ENGINE_VERSION, "\n".join(lines[1:]))

    def test_help_and_version_exit_zero_as_processes(self) -> None:
        for argv in (["--help"], ["--version"]):
            with self.subTest(argv=argv):
                completed = subprocess.run(
                    [sys.executable, "-m", "forgel_code", *argv],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertTrue(completed.stdout.strip())


class CommandTest(ClientTestCase):
    CASES = COMMAND_CASES

    def test_text_output_without_flag(self) -> None:
        for args, expected in self.CASES:
            with self.subTest(command=args[0]):
                code, stdout, stderr = self.run_client(*args)
                self.assertEqual(code, 0)
                self.assertEqual(stderr, "")
                self.assertIn("state:", stdout)
                self.assertNotIn("{", stdout)
                self.assertEqual(self.last_engine_argv(), expected + ["--json"])

    def test_json_output_with_flag(self) -> None:
        for args, expected in self.CASES:
            with self.subTest(command=args[0]):
                code, stdout, stderr = self.run_client(*args, "--json")
                self.assertEqual(code, 0)
                self.assertEqual(stderr, "")
                parsed = json.loads(stdout)
                self.assertIsInstance(parsed, dict)
                self.assertTrue(parsed["ok"])
                self.assertEqual(parsed["command"], args[0])
                expected_result = PAYLOAD
                if args[0] == "task":
                    expected_result = PAYLOAD["tasks"][0]
                for key, value in expected_result.items():
                    self.assertEqual(parsed["result"][key], value)
                self.assertEqual(stdout.strip().count("\n"), 0)
                self.assertEqual(self.last_engine_argv(), expected + ["--json"])

    def test_json_flag_before_the_command(self) -> None:
        code, stdout, _ = self.run_client("--json", "status")
        self.assertEqual(code, 0)
        self.assertIsInstance(json.loads(stdout), dict)

    def test_engine_is_always_called_with_json_flag(self) -> None:
        for args, _ in self.CASES:
            with self.subTest(command=args[0]):
                self.run_client(*args)
                self.assertEqual(self.last_engine_argv()[-1], "--json")

    def test_say_keeps_a_phrase_mentioning_json(self) -> None:
        code, stdout, stderr = self.run_client("say", "add the --json flag", "--json")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(
            self.last_engine_argv(),
            ["say", "--text", "add the --json flag", "--json"],
        )
        for key, value in PAYLOAD.items():
            self.assertEqual(json.loads(stdout)["result"][key], value)

    def test_engine_option_is_parsed_not_scanned(self) -> None:
        stub = str(self.bin_dir / "forgel")
        code, _, stderr = self.run_client("status", "--engine", stub)
        self.assertEqual(code, 0, stderr)
        code, _, stderr = self.run_client("--engine", stub, "--json", "status")
        self.assertEqual(code, 0, stderr)


class ProjectPropagationTest(ClientTestCase):
    # The commands that act on the selected project: each carries its key.
    PROJECT_SCOPED = [
        case
        for case in COMMAND_CASES
        if case[0][0] not in ("use", "resume", "pause", "history", "projects")
    ]

    # The commands that act on the installation: the engine declares no
    # project key for them, so a selected project never reaches them.
    INSTALLATION = [
        case
        for case in COMMAND_CASES
        if case[0][0] in ("resume", "pause", "history", "projects")
    ]

    def test_selected_project_reaches_every_scoped_command(self) -> None:
        self.assertEqual(self.run_client("use", "acme")[0], 0)
        for args, expected in self.PROJECT_SCOPED:
            with self.subTest(command=args[0]):
                self.run_client(*args)
                argv = self.last_engine_argv()
                self.assertEqual(
                    argv, expected + ["--project", "acme", "--json"], args
                )

    def test_an_installation_command_is_sent_without_the_project(self) -> None:
        self.assertEqual(self.run_client("use", "acme")[0], 0)
        for args, expected in self.INSTALLATION:
            with self.subTest(command=args[0]):
                code, _, stderr = self.run_client(*args)
                self.assertEqual(code, 0, stderr)
                self.assertEqual(self.last_engine_argv(), expected + ["--json"])

    def test_the_scope_table_names_no_command_that_takes_no_project(self) -> None:
        from forgel_code.commands import PROJECT_SCOPED

        # The engine declares no project key for the commands that act on the
        # installation; sending one makes it refuse the request as malformed.
        for name in ("resume", "pause", "history", "projects", "daemon", "use"):
            self.assertNotIn(name, PROJECT_SCOPED)
        # The table carries the engine's own command names; a client intent is
        # scoped through the engine command it becomes.
        self.assertEqual(
            PROJECT_SCOPED,
            frozenset(
                ["say", "status", "tasks", "task", "plan", "session", "answer"]
            ),
        )

    def test_without_use_no_project_is_passed(self) -> None:
        for args, _ in self.PROJECT_SCOPED + self.INSTALLATION:
            with self.subTest(command=args[0]):
                self.run_client(*args)
                argv = self.last_engine_argv()
                self.assertNotIn("--project", argv)
                self.assertNotIn("local", argv)

    def test_json_envelope_reports_the_project_actually_passed(self) -> None:
        code, stdout, _ = self.run_client("status", "--json")
        self.assertEqual(code, 0)
        self.assertIsNone(json.loads(stdout)["project"])

        self.assertEqual(self.run_client("use", "acme")[0], 0)
        code, stdout, _ = self.run_client("status", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout)["project"], "acme")


class ArgumentParseErrorTest(ClientTestCase):
    """FR-2: a parse error still yields exactly one JSON object with --json."""

    BROKEN_ARGV = [
        ("unknown-cmd", "--json"),
        ("status", "extra-argument", "--json"),
        ("status", "--no-such-flag", "--json"),
        ("task", "--json"),
    ]

    def test_every_parse_error_emits_one_json_object(self) -> None:
        for argv in self.BROKEN_ARGV:
            with self.subTest(argv=argv):
                code, stdout, _ = self.run_client(*argv)
                self.assertNotEqual(code, 0)
                self.assert_single_json_error(stdout)

    def test_unknown_command_with_json_has_an_error_field(self) -> None:
        code, stdout, _ = self.run_client("unknown-cmd", "--json")
        self.assertNotEqual(code, 0)
        parsed = self.assert_single_json_error(stdout)
        self.assertIn("unknown-cmd", parsed["error"])

    def test_extra_positional_with_json_has_an_error_field(self) -> None:
        code, stdout, _ = self.run_client("status", "extra-argument", "--json")
        self.assertNotEqual(code, 0)
        parsed = self.assert_single_json_error(stdout)
        self.assertIn("extra-argument", parsed["error"])

    def test_parse_error_without_json_writes_nothing_to_stdout(self) -> None:
        code, stdout, stderr = self.run_client("unknown-cmd")
        self.assertNotEqual(code, 0)
        self.assertEqual(stdout, "")
        self.assertIn("unknown-cmd", stderr)


class EngineCallTest(ClientTestCase):
    def test_utf8_output_is_decoded_regardless_of_the_locale(self) -> None:
        self.env["FORGEL_STUB_MODE"] = "non-ascii"
        env = dict(self.env)
        env["LC_ALL"] = "C"
        env["LANG"] = "C"
        env["PYTHONCOERCECLOCALE"] = "0"
        env["PYTHONUTF8"] = "0"
        env["PYTHONIOENCODING"] = "utf-8"
        saved = dict(os.environ)
        os.environ.update(env)
        try:
            completed = subprocess.run(
                [sys.executable, "-m", "forgel_code", "status", "--json"],
                cwd=str(ROOT),
                capture_output=True,
                env=env,
            )
        finally:
            os.environ.clear()
            os.environ.update(saved)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout.decode("utf-8"))
        self.assertEqual(payload["result"]["text"], "Привет, мир")

    def test_engine_does_not_receive_the_client_stdin(self) -> None:
        self.env["FORGEL_STUB_MODE"] = "stdin"
        code, stdout, stderr = self.run_client("status", "--json")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(stdout)["result"]["stdin_bytes"], 0)
        self.assertFalse(self.stdin_file.exists())


class StructuredErrorTest(ClientTestCase):
    def test_ok_false_with_exit_zero_is_a_failure(self) -> None:
        self.env["FORGEL_STUB_MODE"] = "structured-error"
        code, stdout, stderr = self.run_client("status")
        self.assertNotEqual(code, 0)
        self.assertIn("task_closed", stderr)
        self.assertIn("task is already closed", stderr)
        self.assertEqual(stdout, "")

    def test_structured_fields_reach_the_json_object(self) -> None:
        self.env["FORGEL_STUB_MODE"] = "structured-error"
        code, stdout, _ = self.run_client("status", "--json")
        self.assertNotEqual(code, 0)
        parsed = self.assert_single_json_error(stdout)
        self.assertIn("task_closed", parsed["error"])
        self.assertEqual(parsed["engine_error"]["code"], "task_closed")
        self.assertEqual(parsed["engine_error"]["kind"], "conflict")
        self.assertEqual(
            parsed["engine_error"]["message"], "task is already closed"
        )

    def test_string_error_is_carried_through(self) -> None:
        self.env["FORGEL_STUB_MODE"] = "structured-error-string"
        code, stdout, stderr = self.run_client("status", "--json")
        self.assertNotEqual(code, 0)
        self.assertIn("the milestone is missing", stderr)
        self.assertIn("the milestone is missing", json.loads(stdout)["error"])


class JsonExtractionTest(ClientTestCase):
    def test_a_brace_in_a_log_line_does_not_hide_the_answer(self) -> None:
        self.env["FORGEL_STUB_MODE"] = "noisy"
        code, stdout, stderr = self.run_client("status", "--json")
        self.assertEqual(code, 0, stderr)
        for key, value in PAYLOAD.items():
            self.assertEqual(json.loads(stdout)["result"][key], value)

    def test_undecodable_output_is_reported_with_an_excerpt(self) -> None:
        self.env["FORGEL_STUB_MODE"] = "garbage"
        code, stdout, stderr = self.run_client("status", "--json")
        self.assertEqual(code, 0, stderr)
        self.assertIn(
            "engine fell over",
            json.loads(stdout)["result"]["text"],
        )


class TaskLookupTest(ClientTestCase):
    def test_task_shows_only_the_requested_task(self) -> None:
        code, stdout, _ = self.run_client("task", "t-2")
        self.assertEqual(code, 0)
        self.assertIn("t-2", stdout)
        self.assertIn("done", stdout)
        self.assertNotIn("t-1", stdout)

    def test_unknown_task_is_reported(self) -> None:
        code, _, stderr = self.run_client("task", "t-404")
        self.assertNotEqual(code, 0)
        self.assertIn("t-404", stderr)

        code, stdout, _ = self.run_client("task", "t-404", "--json")
        self.assertNotEqual(code, 0)
        self.assertIn("t-404", json.loads(stdout)["error"])

    def test_only_top_level_entries_are_matched(self) -> None:
        self.env["FORGEL_STUB_PAYLOAD"] = json.dumps(
            {
                "ok": True,
                "tasks": [{"id": "t-1", "state": "ready"}],
                "milestone": {"current": {"task": {"id": "t-9"}}},
            }
        )
        code, _, stderr = self.run_client("task", "t-9")
        self.assertNotEqual(code, 0)
        self.assertIn("t-9", stderr)

    def test_task_id_field_is_understood(self) -> None:
        self.env["FORGEL_STUB_PAYLOAD"] = json.dumps(
            {"ok": True, "tasks": [{"task_id": "t-7", "state": "ready"}]}
        )
        code, stdout, _ = self.run_client("task", "t-7")
        self.assertEqual(code, 0)
        self.assertIn("t-7", stdout)

    def test_ambiguous_task_is_an_error(self) -> None:
        self.env["FORGEL_STUB_PAYLOAD"] = json.dumps(
            {
                "ok": True,
                "tasks": [{"id": "t-1", "state": "ready"}, {"id": "t-1", "state": "done"}],
            }
        )
        code, stdout, stderr = self.run_client("task", "t-1", "--json")
        self.assertNotEqual(code, 0)
        self.assertIn("ambiguous", stderr)
        self.assertIn("ambiguous", json.loads(stdout)["error"])


class AcceptRefusalTest(ClientTestCase):
    """R4, R5, R6, R9: the client refuses an acceptance itself, locally."""

    def offered_commands(self):
        from forgel_code.cli import COMMANDS

        return list(COMMANDS)

    def assert_nothing_reached_the_engine(self) -> None:
        self.assertFalse(self.argv_file.exists())
        self.assertEqual(self.daemon.requests, [])

    def test_accept_is_refused_and_reaches_no_engine(self) -> None:
        code, stdout, stderr = self.run_client("accept", "t-1")

        self.assertNotEqual(code, 0)
        self.assertEqual(stdout, "")
        self.assertIn("accept", stderr)
        for command in self.offered_commands():
            self.assertIn(command, stderr)
        self.assert_nothing_reached_the_engine()

    def test_accept_with_json_emits_one_structured_failure(self) -> None:
        code, stdout, stderr = self.run_client("accept", "t-1", "--json")

        self.assertNotEqual(code, 0)
        self.assertIn("accept", stderr)
        parsed = self.assert_single_json_error(stdout)
        self.assertIn("accept", parsed["error"])
        self.assertIn("rework", parsed["error"])
        self.assert_nothing_reached_the_engine()

    def test_the_refusal_is_the_same_for_a_remote_engine(self) -> None:
        local = self.run_client("accept", "t-1")
        remote = self.run_client(
            "accept", "t-1", "--remote", "https://daemon.example", "--token", "s3cr3t"
        )

        self.assertNotEqual(remote[0], 0)
        self.assertEqual(remote[0], local[0])
        self.assertEqual(remote[1], local[1])
        self.assertEqual(remote[2], local[2])
        self.assertNotIn("s3cr3t", remote[1] + remote[2])
        self.assert_nothing_reached_the_engine()


class ReworkTest(ClientTestCase):
    def test_rework_reaches_the_engine_and_carries_remarks(self) -> None:
        code, _, stderr = self.run_client("rework", "t-1", "no", "tests")
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        self.assertEqual(
            self.last_engine_argv(),
            [
                "task",
                "reject",
                "--task",
                "t-1",
                "--notes",
                "no tests",
                "--json",
            ],
        )

    def test_selected_project_is_passed_to_the_engine(self) -> None:
        self.assertEqual(self.run_client("use", "acme")[0], 0)
        self.assertEqual(self.run_client("rework", "t-1", "no tests")[0], 0)
        self.assertEqual(
            self.last_engine_argv(),
            [
                "task",
                "reject",
                "--task",
                "t-1",
                "--notes",
                "no tests",
                "--project",
                "acme",
                "--json",
            ],
        )

    def test_rejected_use_does_not_change_the_session(self) -> None:
        self.env["FORGEL_STUB_MODE"] = "error"
        code, _, _ = self.run_client("use", "acme")
        self.assertNotEqual(code, 0)

        from forgel_code.session import Session

        session = Session(Path(self.env["FORGEL_CODE_HOME"]) / "session.json")
        self.assertFalse(session.selected())

    def test_rework_requires_remarks(self) -> None:
        code, stdout, stderr = self.run_client("rework", "t-1", "--json")
        self.assertNotEqual(code, 0)
        self.assert_single_json_error(stdout)
        self.assertIn("remarks", stderr)

    def test_rework_reports_the_engine_error(self) -> None:
        self.env["FORGEL_STUB_MODE"] = "error"
        code, _, stderr = self.run_client("rework", "t-1", "no tests")

        self.assertNotEqual(code, 0)
        self.assertIn("engine refused", stderr)


class MissingEngineCommandTest(ClientTestCase):
    """FR-9: a missing engine command is inferred from the return code."""

    def test_rework_reports_a_missing_engine_command(self) -> None:
        self.env["FORGEL_STUB_MODE"] = "no-task-action"
        code, _, stderr = self.run_client("rework", "t-1", "no tests")
        self.assertNotEqual(code, 0)
        self.assertIn("no operation", stderr)
        self.assertIn("task reject", stderr)

    def test_detection_does_not_depend_on_the_message_language(self) -> None:
        self.env["FORGEL_STUB_MODE"] = "no-task-action-ru"
        code, _, stderr = self.run_client("rework", "t-1", "no tests")
        self.assertNotEqual(code, 0)
        self.assertIn("no operation", stderr)

    def test_a_structured_non_usage_error_is_not_a_missing_command(self) -> None:
        self.env["FORGEL_STUB_MODE"] = "usage-other"
        code, _, stderr = self.run_client("rework", "t-1", "no tests")
        self.assertNotEqual(code, 0)
        self.assertNotIn("no operation", stderr)

    def test_missing_engine_command_with_json_flag_emits_one_object(self) -> None:
        self.env["FORGEL_STUB_MODE"] = "no-task-action"
        code, stdout, stderr = self.run_client("rework", "t-1", "no tests", "--json")
        self.assertNotEqual(code, 0)
        self.assertIn("no operation", stderr)
        parsed = self.assert_single_json_error(stdout)
        self.assertIn("no operation", parsed["error"])

    def test_other_engine_errors_are_passed_through_unchanged(self) -> None:
        self.env["FORGEL_STUB_MODE"] = "error"
        code, _, stderr = self.run_client("rework", "t-1", "no tests")
        self.assertNotEqual(code, 0)
        self.assertIn("engine refused: task is already closed", stderr)
        self.assertNotIn("no operation", stderr)

    def test_the_client_has_no_english_error_markers(self) -> None:
        text = (SRC / "cli.py").read_text(encoding="utf-8")
        for marker in ("unrecognized", "invalid choice", "no such command"):
            self.assertNotIn(marker, text)


class StubContractTest(ClientTestCase):
    """The stand-in must behave like the engine's real ``task`` parser."""

    def test_stub_accepts_the_calls_the_client_makes(self) -> None:
        for argv in (
            ["task", "reject", "--task", "t-1", "--notes", "no tests", "--json"],
            ["task", "reject", "--task", "t-1", "--notes", "no tests", "--project", "acme", "--json"],
        ):
            with self.subTest(argv=argv):
                completed = self.run_stub(*argv)
                self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_stub_rejects_a_missing_action(self) -> None:
        for argv in (
            ["task", "--accept", "--task", "t-1", "--json"],
            ["task", "--task", "t-1", "--notes", "no tests", "--json"],
        ):
            with self.subTest(argv=argv):
                completed = self.run_stub(*argv)
                self.assertNotEqual(completed.returncode, 0)
                self.assertIn("required: action", completed.stderr)

    def test_stub_rejects_an_unknown_action(self) -> None:
        completed = self.run_stub("task", "approve", "--task", "t-1", "--json")
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("invalid choice", completed.stderr)

    def test_stub_rejects_the_unknown_options_the_client_must_not_send(self) -> None:
        for flag in ("--reason", "--approve"):
            with self.subTest(flag=flag):
                completed = self.run_stub(
                    "task",
                    "reject",
                    flag,
                    "x",
                    "--task",
                    "t-1",
                    "--notes",
                    "no tests",
                    "--json",
                )
                self.assertNotEqual(completed.returncode, 0)
                self.assertIn("unrecognized arguments", completed.stderr)
                self.assertIn(flag, completed.stderr)


class FailureTest(ClientTestCase):
    def test_engine_error_is_reported_and_exit_code_is_non_zero(self) -> None:
        self.env["FORGEL_STUB_MODE"] = "error"
        code, stdout, stderr = self.run_client("status")
        self.assertNotEqual(code, 0)
        self.assertIn("engine refused: task is already closed", stderr)
        self.assertEqual(stdout, "")

    def test_engine_error_with_json_flag_emits_one_object(self) -> None:
        self.env["FORGEL_STUB_MODE"] = "error"
        code, stdout, stderr = self.run_client("status", "--json")
        self.assertNotEqual(code, 0)
        self.assertIn("engine refused", stderr)
        parsed = self.assert_single_json_error(stdout)
        self.assertIn("engine refused", parsed["error"])

    def test_missing_engine_is_reported(self) -> None:
        code, _, stderr = self.run_client("--engine", "forgel-missing", "status")
        self.assertNotEqual(code, 0)
        self.assertIn("forgel-missing", stderr)


class SessionTest(ClientTestCase):
    def test_default_project_is_not_selected(self) -> None:
        from forgel_code.session import Session

        session = Session(Path(self.env["FORGEL_CODE_HOME"]) / "session.json")
        self.assertFalse(session.selected())

    def test_use_persists_the_active_project(self) -> None:
        from forgel_code.session import Session

        session = Session(Path(self.env["FORGEL_CODE_HOME"]) / "session.json")
        self.assertFalse(session.selected())
        code, _, _ = self.run_client("use", "acme")
        self.assertEqual(code, 0)
        self.assertEqual(session.project(), "acme")
        self.assertTrue(session.selected())

    def test_projects_command_goes_to_the_engine(self) -> None:
        code, _, _ = self.run_client("projects")
        self.assertEqual(code, 0)
        self.assertEqual(self.last_engine_argv(), ["projects", "--json"])


class PlanShapeTest(ClientTestCase):
    def test_free_text_is_the_goal(self) -> None:
        code, _, stderr = self.run_client("plan", "ship", "v1")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.last_engine_argv(), ["plan", "--goal", "ship v1", "--json"])

    def test_milestone_is_an_explicit_option(self) -> None:
        code, _, stderr = self.run_client("plan", "--milestone", "m-1", "ship", "v1")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(
            self.last_engine_argv(),
            ["plan", "m-1", "--goal", "ship v1", "--json"],
        )

    def test_a_goal_alone_is_never_read_as_a_milestone(self) -> None:
        code, _, stderr = self.run_client("plan", "m-1")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.last_engine_argv(), ["plan", "--goal", "m-1", "--json"])


class NoEngineImportTest(unittest.TestCase):
    ALLOWED_STDLIB = {
        "__future__",
        "argparse",
        "codecs",
        "dataclasses",
        "difflib",
        "hashlib",
        "json",
        "os",
        "pathlib",
        "re",
        "sdk",
        "select",
        "shutil",
        "subprocess",
        "sys",
        "termios",
        "threading",
        "time",
        "tty",
        "typing",
        "unicodedata",
        "urllib",
    }

    def test_client_sources_import_only_stdlib(self) -> None:
        import ast

        files = sorted(SRC.glob("*.py"))
        self.assertTrue(files)
        for path in files:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    if node.level:
                        continue
                    names = [node.module or ""]
                else:
                    continue
                for name in names:
                    top = name.split(".")[0]
                    with self.subTest(file=path.name, module=name):
                        self.assertIn(top, self.ALLOWED_STDLIB)

    def test_client_sources_never_mention_the_engine_package(self) -> None:
        for path in sorted(SRC.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            with self.subTest(file=path.name):
                self.assertNotIn("import forgel\n", text)
                self.assertNotIn("from forgel import", text)


if __name__ == "__main__":
    unittest.main()
