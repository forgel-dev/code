"""Read one engine request as it happens, instead of only when it ends.

The client's channel is the engine's standard output. That output is read as it
arrives: every JSON object the engine prints is one event, and the object that
closes the request is the answer. An event that carries output text appends it
to the answer, an event that carries an action shows the action with its target
and its result, an event that carries a changed file shows the change, and an
event that withholds a change until the owner decides asks the owner inside the
session. The decision is handed back to the same engine process — the client
never applies a change itself.

Nothing else is read: no event the engine does not print is invented, the model
and the sandbox stay where they are, and an engine that prints only the closing
answer still works, its answer simply arrives whole.
"""

from __future__ import annotations

import codecs
import json
import os
import select
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

from .engine import Engine, EngineError, _structured_message, parse_json_object
from .render import render_human

# What one event of the stream is.
TEXT = "text"
ACTION = "action"
CHANGE = "change"
DECISION = "decision"

# The kinds a text event names itself with.
TEXT_KINDS = frozenset(["text", "delta", "reply", "chunk", "token", "message", "output"])
ACTION_KINDS = frozenset(["action", "tool", "step", "call", "command"])
CHANGE_KINDS = frozenset(["change", "diff", "patch", "edit", "file_change"])
DECISION_KINDS = frozenset(
    ["decision", "confirm", "confirmation", "permission", "approval"]
)

# The fields an event may use for the text it carries.
TEXT_FIELDS = ("delta", "chunk", "content", "text", "reply")
# The fields an event may use for the action it reports.
ACTION_FIELDS = ("action", "tool", "name", "command", "step")
TARGET_FIELDS = ("target", "path", "file", "command", "arg", "input", "subject")
RESULT_FIELDS = ("result", "output", "status", "summary", "error")
# The fields a change may name its file and its content with.
CHANGE_PATH_FIELDS = ("path", "file", "target", "name")
CHANGE_TEXT_FIELDS = ("diff", "patch", "change")
# The fields a decision may name its own identity and its question with.
DECISION_ID_FIELDS = ("id", "decision_id", "request_id", "key")
DECISION_PROMPT_FIELDS = (
    "prompt",
    "question",
    "description",
    "message",
    "text",
    "title",
)

# How long a killed engine may take to end before it is killed outright.
KILL_GRACE = 0.5

# How long one read waits before the loop looks at the clock again.
READ_SLICE = 0.2


class Event:
    """One thing the engine reported while it worked."""

    __slots__ = ("kind", "data")

    def __init__(self, kind: str, data: Dict[str, Any]) -> None:
        self.kind = kind
        self.data = data

    def __repr__(self) -> str:  # pragma: no cover - diagnostics
        return "Event(%r, %r)" % (self.kind, self.data)


class StreamDecoder:
    """Split the engine's output into the JSON objects it prints."""

    def __init__(self) -> None:
        self.buffer = ""

    def feed(self, text: str) -> List[Dict[str, Any]]:
        self.buffer += text
        objects: List[Dict[str, Any]] = []
        decoder = json.JSONDecoder()
        while True:
            start = self.buffer.find("{")
            if start < 0:
                self.buffer = ""
                break
            if start:
                self.buffer = self.buffer[start:]
            try:
                value, end = decoder.raw_decode(self.buffer)
            except ValueError:
                # The object is not complete yet; the rest will complete it.
                break
            self.buffer = self.buffer[end:]
            if isinstance(value, dict):
                objects.append(value)
        return objects

    def close(self) -> List[Dict[str, Any]]:
        """The objects a finished stream still carries, if any."""
        objects = self.feed("")
        rest = self.buffer.strip()
        self.buffer = ""
        if rest:
            try:
                value = parse_json_object(rest)
            except EngineError:
                return objects
            objects.append(value)
        return objects


class Result:
    """How one engine request ended."""

    def __init__(
        self,
        payload: Optional[Dict[str, Any]] = None,
        error: str = "",
        interrupted: bool = False,
        timed_out: bool = False,
        streamed: bool = False,
        returncode: int = 0,
        fields: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.payload = payload
        self.error = error
        self.interrupted = interrupted
        self.timed_out = timed_out
        self.streamed = streamed
        self.returncode = returncode
        self.fields = fields

    def failed(self) -> bool:
        return bool(self.error)


def _text_of(value: Any) -> str:
    """A field of an event as text, without losing its structure."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    return "\n".join(render_human(value))


def _first(data: Dict[str, Any], names: Sequence[str]) -> Any:
    for name in names:
        value = data.get(name)
        if value not in (None, ""):
            return value
    return None


def classify(payload: Dict[str, Any]) -> Optional[Event]:
    """The event one JSON object of the stream is, if it is one."""
    if "ok" in payload:
        # The engine's own envelope closes the request; it is not an event.
        return None
    kind = str(payload.get("kind") or payload.get("type") or "").lower()
    if kind in DECISION_KINDS or "decision" in payload or "confirm" in payload:
        data: Dict[str, Any] = {}
        identity = _first(payload, DECISION_ID_FIELDS)
        if identity is not None:
            data["id"] = str(identity)
        prompt = _first(payload, DECISION_PROMPT_FIELDS)
        if prompt is not None:
            data["prompt"] = _text_of(prompt)
        for field in ("diff", "patch", "path", "file"):
            value = payload.get(field)
            if value not in (None, ""):
                data[field] = _text_of(value)
        return Event(DECISION, data)
    if (
        kind in CHANGE_KINDS
        or "diff" in payload
        or "patch" in payload
        or ("before" in payload and "after" in payload)
    ):
        data = {}
        path = _first(payload, CHANGE_PATH_FIELDS)
        if path is not None:
            data["path"] = _text_of(path)
        change = _first(payload, CHANGE_TEXT_FIELDS)
        if change is not None:
            data["diff"] = _text_of(change)
        for field in ("before", "after"):
            if field in payload:
                data[field] = _text_of(payload.get(field))
        return Event(CHANGE, data)
    if kind in ACTION_KINDS or "action" in payload:
        data = {}
        name = _first(payload, ACTION_FIELDS)
        if name is not None:
            data["name"] = _text_of(name)
        target = _first(payload, TARGET_FIELDS)
        if target is not None:
            data["target"] = _text_of(target)
        result = _first(payload, RESULT_FIELDS)
        if result is not None:
            data["result"] = _text_of(result)
        return Event(ACTION, data)
    if kind in TEXT_KINDS or any(field in payload for field in TEXT_FIELDS):
        text = _first(payload, TEXT_FIELDS)
        if text is None:
            return None
        return Event(TEXT, {"text": _text_of(text)})
    return None


class Runner:
    """One engine request read as a stream, with interruption and decisions."""

    def __init__(
        self,
        engine: Engine,
        arguments: Sequence[str],
        on_event: Callable[[Event], None],
        on_finish: Callable[[Result], None],
    ) -> None:
        self.engine = engine
        self.arguments = list(arguments)
        self.on_event = on_event
        self.on_finish = on_finish
        self.process: Optional[Any] = None
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.stream = StreamDecoder()
        self.stderr: List[str] = []
        self.interrupted = False
        self.timed_out = False
        self.finished = False
        self.streamed_text = False
        self.payload: Optional[Dict[str, Any]] = None
        self.lock = threading.Lock()
        self.thread: Optional[threading.Thread] = None
        self.stderr_thread: Optional[threading.Thread] = None

    # -- lifecycle ------------------------------------------------------

    def start(self) -> None:
        """Start the engine and begin reading what it prints."""
        argv = self.engine.command(self.arguments)
        try:
            self.process = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except FileNotFoundError:
            self._report(
                Result(
                    error=self.engine.failure(
                        "executable not found: %s" % self.engine.binary, 127
                    ).message,
                    returncode=127,
                )
            )
            return
        except OSError as exc:
            self._report(
                Result(
                    error=self.engine.failure("cannot run: %s" % exc, 126).message,
                    returncode=126,
                )
            )
            return
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()
        self.stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self.stderr_thread.start()

    def join(self, timeout: Optional[float] = None) -> None:
        if self.thread is not None:
            self.thread.join(timeout)

    def running(self) -> bool:
        return self.process is not None and not self.finished

    def interrupt(self) -> None:
        """Stop the answer that is arriving, keeping what was already shown."""
        if self.finished:
            return
        self.interrupted = True
        self._kill()

    def decide(self, identity: str, accepted: bool) -> bool:
        """Hand the owner's decision back to the engine that asked for it."""
        process = self.process
        if process is None or process.stdin is None or self.finished:
            return False
        decision = {"decision": "accept" if accepted else "reject"}
        if identity:
            decision["id"] = identity
        try:
            with self.lock:
                process.stdin.write(
                    (json.dumps(decision, ensure_ascii=False) + "\n").encode("utf-8")
                )
                process.stdin.flush()
        except (OSError, ValueError):
            return False
        return True

    # -- reading --------------------------------------------------------

    def _read_stderr(self) -> None:
        process = self.process
        if process is None or process.stderr is None:
            return
        try:
            for line in iter(process.stderr.readline, b""):
                self.stderr.append(line.decode("utf-8", "replace"))
        except (OSError, ValueError):  # pragma: no cover - closed stream
            return

    def _read(self) -> None:
        process = self.process
        if process is None or process.stdout is None:  # pragma: no cover
            return
        descriptor = process.stdout.fileno()
        deadline = time.monotonic() + self.engine.timeout
        while True:
            if self.interrupted:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.timed_out = True
                self._kill()
                break
            try:
                ready, _writable, _failed = select.select(
                    [descriptor], [], [], min(remaining, READ_SLICE)
                )
            except (OSError, ValueError):  # pragma: no cover - closed pipe
                break
            if not ready:
                continue
            try:
                chunk = os.read(descriptor, 4096)
            except OSError:  # pragma: no cover - closed pipe
                break
            if not chunk:
                break
            self._feed(self.decoder.decode(chunk))
        self._feed(self.decoder.decode(b"", True))
        for payload in self.stream.close():
            self._dispatch(payload)
        try:
            returncode = process.wait(timeout=KILL_GRACE)
        except Exception:  # pragma: no cover - the engine ignored the end
            self._kill()
            returncode = process.poll() or 1
        if self.stderr_thread is not None:
            self.stderr_thread.join(KILL_GRACE)
        self._close()
        self._settle(returncode)

    def _close(self) -> None:
        """Close the pipes of a finished engine."""
        process = self.process
        if process is None:
            return
        for pipe in (process.stdin, process.stdout, process.stderr):
            try:
                if pipe is not None:
                    pipe.close()
            except (OSError, ValueError):  # pragma: no cover - already closed
                pass

    def _feed(self, text: str) -> None:
        if not text:
            return
        for payload in self.stream.feed(text):
            self._dispatch(payload)

    def _dispatch(self, payload: Dict[str, Any]) -> None:
        if "ok" in payload:
            self.payload = payload
            return
        event = classify(payload)
        if event is None:
            return
        if event.kind == TEXT:
            self.streamed_text = True
        try:
            self.on_event(event)
        except Exception:  # pragma: no cover - a listener never stops the engine
            pass

    # -- ending ---------------------------------------------------------

    def _settle(self, returncode: int) -> None:
        if self.finished:
            return
        payload = self.payload
        stderr = "".join(self.stderr).strip()
        if self.interrupted:
            self._report(
                Result(payload=payload, interrupted=True, returncode=returncode)
            )
            return
        if self.timed_out:
            self._report(
                Result(
                    payload=payload,
                    error=self.engine.failure(
                        "timed out after %g seconds" % self.engine.timeout, 124
                    ).message,
                    timed_out=True,
                    returncode=124,
                )
            )
            return
        if returncode != 0:
            error = payload.get("error") if payload else None
            message = (
                _structured_message(error)
                if error is not None
                else (stderr or "exited with code %d" % returncode)
            )
            self._report(
                Result(
                    payload=payload,
                    error=self.engine.failure(message, returncode or 1).message,
                    returncode=returncode or 1,
                    fields=error if isinstance(error, dict) else None,
                )
            )
            return
        if payload is None:
            self._report(
                Result(
                    error=self.engine.failure(
                        stderr or "engine printed no JSON object", 1
                    ).message,
                    returncode=1,
                )
            )
            return
        if payload.get("ok") is False:
            error = payload.get("error")
            message = (
                _structured_message(error)
                if error is not None
                else (stderr or "reported ok=false")
            )
            self._report(
                Result(
                    payload=payload,
                    error=self.engine.failure(message, 1).message,
                    returncode=1,
                    fields=error if isinstance(error, dict) else None,
                )
            )
            return
        self._report(
            Result(
                payload=payload,
                returncode=returncode,
                streamed=self.streamed_text,
            )
        )

    def _report(self, result: Result) -> None:
        with self.lock:
            if self.finished:
                return
            self.finished = True
        try:
            self.on_finish(result)
        except Exception:  # pragma: no cover - a listener never breaks the session
            pass

    def _kill(self) -> None:
        process = self.process
        if process is None or process.poll() is not None:
            return
        try:
            process.terminate()
            process.wait(timeout=KILL_GRACE)
        except Exception:
            try:
                process.kill()
            except OSError:  # pragma: no cover - already gone
                return


def run(
    engine: Engine,
    arguments: Sequence[str],
    on_event: Callable[[Event], None],
    on_finish: Callable[[Result], None],
    background: bool = True,
) -> Runner:
    """Start one engine request; the answer arrives event by event."""
    runner = Runner(engine, arguments, on_event, on_finish)
    if background:
        runner.start()
    return runner
