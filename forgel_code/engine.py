"""Run the Forgel engine executable for its own two local responsibilities.

The client never imports the engine. The engine's interface is used only for the
local daemon's life cycle (starting a local daemon when none is running,
stopping it and reporting its state, which the installation and update flow
uses) and for the engine's own version report. Every client operation goes
through the daemon's published API by means of the client library.
"""

from __future__ import annotations

import json
import os
import subprocess
from typing import Any, Dict, Optional, Sequence

# The only engine commands the client may run through the engine's own
# interface: its version report and the local daemon's life cycle.
ENGINE_COMMANDS = frozenset({"version", "daemon"})

# How much of an unreadable engine answer an error message quotes.
EXCERPT_LIMIT = 300


def _excerpt(text: str) -> str:
    """A bounded, single-line excerpt of what the engine printed."""
    flat = " ".join(text.split())
    if len(flat) <= EXCERPT_LIMIT:
        return flat
    return flat[:EXCERPT_LIMIT] + "..."


def _structured_message(error: Any) -> str:
    """Render a structured error's fields without inventing any."""
    if isinstance(error, str):
        return error.strip()
    if isinstance(error, dict):
        parts = []
        for key in ("code", "kind", "message"):
            if error.get(key) is not None:
                parts.append("%s=%s" % (key, error[key]))
        for key in sorted(error):
            if key in ("code", "kind", "message"):
                continue
            value = error[key]
            if isinstance(value, (str, int, float, bool)) and value != "":
                parts.append("%s=%s" % (key, value))
        if parts:
            return "engine reported " + ", ".join(parts)
        return "engine reported an empty error"
    if error is None:
        return ""
    return json.dumps(error, ensure_ascii=False, sort_keys=True)


class EngineError(Exception):
    """A client operation failed, or the engine answered unreadably.

    ``payload`` is the structured failure object when the daemon or the engine
    supplied one, ``version`` the engine version when a version report was
    refused, and ``code`` the stable failure code when one was named.
    """

    def __init__(
        self,
        message: str,
        returncode: int = 1,
        payload: Optional[Dict[str, Any]] = None,
        version: Optional[str] = None,
        code: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.returncode = returncode
        self.payload = payload
        self.version = version
        if code is None and isinstance(payload, dict):
            raw = payload.get("code")
            code = raw if isinstance(raw, str) and raw else None
        self.code = code


def parse_json_object(output: str) -> Dict[str, Any]:
    """Return the JSON object the engine printed, wherever it starts.

    The first decodable JSON object in the output wins: a log line that merely
    contains ``{`` must not make the real answer unreadable.
    """
    text = output.strip()
    if not text:
        raise EngineError("engine printed no output")

    try:
        whole = json.loads(text)
    except json.JSONDecodeError:
        whole = None
    if isinstance(whole, dict):
        return whole
    if whole is not None:
        raise EngineError(
            "engine printed a JSON value that is not an object: %s" % _excerpt(text)
        )

    decoder = json.JSONDecoder()
    index = text.find("{")
    while index >= 0:
        try:
            candidate, _end = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            candidate = None
        if isinstance(candidate, dict):
            return candidate
        index = text.find("{", index + 1)
    raise EngineError(
        "engine printed no JSON object; received: %s" % _excerpt(text)
    )


class Engine:
    """A handle on the ``forgel`` executable for life-cycle and version only."""

    def __init__(self, binary: str = "forgel") -> None:
        self.binary = binary

    def label(self) -> str:
        """How this engine is named in a report: its identity is its path."""
        return "engine %s" % self.binary

    def failure(
        self,
        detail: str,
        returncode: int,
        payload: Optional[Dict[str, Any]] = None,
    ) -> "EngineError":
        """An engine error that names the engine which failed."""
        return EngineError(
            "%s: %s" % (self.label(), detail), returncode, payload
        )

    def command(self, arguments: Sequence[str]) -> list:
        """Return the child argv: ``forgel <command> --json``."""
        return [self.binary, *arguments, "--json"]

    def ensure_daemon(self) -> Optional[Dict[str, Any]]:
        """Start the local daemon in the background when none is running.

        This is the local daemon's life-cycle operation of the engine's own
        interface. The daemon takes a single lock with a heartbeat, so a second
        request never leaves two daemons working; the engine decides that, not
        the client. A failure here never blocks the caller's own retry. An
        environment that drives the client as a test sets FORGEL_CODE_NO_DAEMON
        and owns the runtime itself.
        """
        if os.environ.get("FORGEL_CODE_NO_DAEMON", "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }:
            return None
        try:
            return self._run(["daemon", "--ensure"])
        except EngineError:
            return None

    def daemon_status(self) -> Dict[str, Any]:
        """Report the state of the local daemon."""
        return self._run(["daemon", "--status"])

    def stop_daemon(self) -> Dict[str, Any]:
        """Stop the local daemon."""
        return self._run(["daemon", "--stop"])

    def run(self, arguments: Sequence[str]) -> Dict[str, Any]:
        """Run one engine command for its version report or daemon life cycle.

        No client operation uses this interface: those reach the daemon through
        its published API by means of the client library.
        """
        if not arguments or arguments[0] not in ENGINE_COMMANDS:
            raise ValueError(
                "the engine interface serves only the daemon's life cycle and "
                "the engine's version report"
            )
        return self._run(arguments)

    def _run(self, arguments: Sequence[str]) -> Dict[str, Any]:
        argv = self.command(arguments)
        try:
            completed = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
            )
        except FileNotFoundError:
            raise self.failure(
                "executable not found: %s" % self.binary, 127
            ) from None
        except OSError as exc:
            raise self.failure("cannot run: %s" % exc, 126) from None

        # The engine always speaks UTF-8; the process locale must not matter.
        stdout = completed.stdout.decode("utf-8", "replace")
        stderr = completed.stderr.decode("utf-8", "replace")

        payload: Optional[Dict[str, Any]] = None
        unreadable: Optional[EngineError] = None
        try:
            payload = parse_json_object(stdout)
        except EngineError as exc:
            unreadable = exc

        returncode = completed.returncode
        if returncode != 0:
            error = payload.get("error") if payload is not None else None
            if error is not None:
                message = _structured_message(error)
                fields = error if isinstance(error, dict) else None
            else:
                message = stderr.strip() or stdout.strip()
                if not message:
                    message = "exited with code %d" % returncode
                fields = None
            raise self.failure(message, returncode or 1, fields)

        if payload is None:
            message = (
                unreadable.message
                if unreadable is not None
                else "printed no output"
            )
            raise self.failure(message, 1)

        if payload.get("ok") is False:
            error = payload.get("error")
            if error is not None:
                message = _structured_message(error)
            else:
                message = stderr.strip() or stdout.strip() or "reported ok=false"
            raise self.failure(
                message, 1, error if isinstance(error, dict) else None
            )

        return payload
