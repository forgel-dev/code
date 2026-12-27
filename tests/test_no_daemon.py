from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from forgel_code import cli
from forgel_code.daemon import Daemon
from forgel_code.engine import Engine, EngineError
from tests.fake_daemon import DaemonServer, response_handler, start_daemon


class NoDaemonTest(unittest.TestCase):
    def test_the_opt_out_skips_the_engine_call(self) -> None:
        engine = Engine("forgel")
        with mock.patch.dict(
            os.environ, {"FORGEL_CODE_NO_DAEMON": "1"}, clear=False
        ), mock.patch.object(engine, "_run") as run:
            self.assertIsNone(engine.ensure_daemon())
        run.assert_not_called()

    def test_without_the_opt_out_the_engine_is_asked(self) -> None:
        engine = Engine("forgel")
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(
            engine, "_run", return_value={"ok": True}
        ) as run:
            self.assertEqual(
                engine.ensure_daemon(), {"ok": True}
            )
        run.assert_called_once_with(["daemon", "--ensure"])


class LocalDaemonLifecycleTest(unittest.TestCase):
    """A same-machine caller configures nothing and starts no daemon by hand."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "engine-home"
        self.previous = os.environ.get("FORGEL_HOME")

    def tearDown(self) -> None:
        if self.previous is None:
            os.environ.pop("FORGEL_HOME", None)
        else:
            os.environ["FORGEL_HOME"] = self.previous

    def test_no_running_daemon_is_brought_up_and_the_operation_succeeds(self) -> None:
        os.environ["FORGEL_HOME"] = str(self.home)
        os.environ.pop("FORGEL_CODE_NO_DAEMON", None)
        engine = Engine("forgel")
        servers = []

        def ensure():
            server = DaemonServer(
                self.home,
                handler=response_handler(
                    {"status": {"ok": True, "text": "ready", "release": {}}}
                ),
            )
            servers.append(server)
            self.addCleanup(server.close)
            return {"ok": True}

        engine.ensure_daemon = ensure
        result = Daemon(engine).call("status")

        self.assertTrue(result["ok"])
        self.assertEqual(result["text"], "ready")
        self.assertEqual(len(servers), 1)
        self.assertEqual(
            [request["operation"] for request in servers[0].requests],
            ["status"],
        )

    def test_no_daemon_and_none_makeable_available_fails_promptly(self) -> None:
        os.environ["FORGEL_HOME"] = str(self.home)
        os.environ.pop("FORGEL_CODE_NO_DAEMON", None)
        engine = Engine("forgel")
        engine.ensure_daemon = lambda: None
        started = time.monotonic()

        with self.assertRaises(EngineError) as caught:
            Daemon(engine).call("status")

        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 5.0)
        self.assertIn("daemon is unavailable", caught.exception.message)
        self.assertIn("forgel daemon --ensure", caught.exception.message)

    def test_client_operations_use_the_engine_only_for_version_and_lifecycle(
        self,
    ) -> None:
        home = Path(self.tmp.name) / "client-engine-home"
        daemon = start_daemon(
            self,
            home,
            handler=response_handler({"status": {"ok": True, "text": "ready"}}),
        )
        bin_dir = Path(self.tmp.name) / "bin"
        bin_dir.mkdir()
        log = Path(self.tmp.name) / "argv.log"
        script = bin_dir / "forgel"
        log_path = shlex.quote(str(log))
        script.write_text(
            "#!/bin/sh\n"
            'printf "%s\\n" "$*" >> ' + log_path + "\n"
            'if [ "$1" = version ]; then\n'
            '  printf "%s\\n" \'{"ok": true, "version": "0.9.0"}\'\n'
            "else\n"
            '  printf "%s\\n" \'{"ok": true}\'\n'
            "fi\n",
            encoding="utf-8",
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        out = io.StringIO()
        with mock.patch.dict(
            os.environ,
            {
                "FORGEL_HOME": str(daemon.home),
                "FORGEL_ENGINE": str(script),
                "FORGEL_CODE_HOME": str(Path(self.tmp.name) / "client"),
            },
            clear=False,
        ):
            with contextlib.redirect_stdout(out):
                code = cli.main(["status", "--json"])

        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(
            log.read_text(encoding="utf-8").splitlines(),
            ["version --json"],
        )
        self.assertEqual(
            [request["operation"] for request in daemon.requests],
            ["status"],
        )


class CommandOperationContractTest(unittest.TestCase):
    """A forwarded command's answer is its streamed output, not result text."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "engine-home"

    def command_daemon(self, payload, exit_code: int = 0) -> Daemon:
        def handler(request) -> bool:
            if request.name != "command":
                return False
            if payload is not None:
                text = (
                    payload
                    if isinstance(payload, str)
                    else json.dumps(payload, ensure_ascii=False)
                )
                request.send_frame(
                    {"type": "output", "stream": "stdout", "data": text}
                )
            request.result({"exit_code": exit_code})
            return True

        start_daemon(self, self.home, handler=handler)
        return Daemon(Engine("forgel"))

    def test_the_answer_comes_from_the_streamed_output(self) -> None:
        answer = {
            "ok": True,
            "kind": "control",
            "text": "The work is resumed.",
            "paused": False,
        }
        result = self.command_daemon(answer).command(["resume"])
        self.assertEqual(result, answer)

    def test_result_text_is_not_taken_for_the_answer(self) -> None:
        def handler(request) -> bool:
            if request.name != "command":
                return False
            request.result(
                {
                    "ok": True,
                    "kind": "command",
                    "text": "invented",
                    "exit_code": 0,
                }
            )
            return True

        start_daemon(self, self.home, handler=handler)
        with self.assertRaises(EngineError):
            Daemon(Engine("forgel")).command(["status"])

    def test_a_failed_command_reports_its_structured_failure(self) -> None:
        problem = {
            "ok": False,
            "error": {
                "code": "work_disabled",
                "message": "the work cannot be resumed",
            },
        }
        with self.assertRaises(EngineError) as caught:
            self.command_daemon(problem, exit_code=1).command(["resume"])
        self.assertIn("the work cannot be resumed", caught.exception.message)
        self.assertEqual(
            (caught.exception.payload or {}).get("code"), "work_disabled"
        )


if __name__ == "__main__":
    unittest.main()
