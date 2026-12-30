#!/usr/bin/env python3
"""A local stand-in daemon speaking the published daemon API contract.

The client's verification starts this small HTTP server on the loopback
interface and records its endpoint and per-user credential in the engine home
the SDK reads. Client requests reach it over the daemon API exactly as they
reach a real daemon; no engine command line is involved.

The answer behaviour of the stand-in is driven by the same fixture state the
client's tests describe: scripted streaming steps, project state files, and the
canned results of the command suites.
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import socket
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlsplit

API_VERSION = 1
LOCAL_CREDENTIAL = "local-daemon-test-credential"
STREAM_PROFILE = "stream"


def _home_instance(home: Path) -> str:
    resolved = str(Path(home).expanduser().resolve())
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:24]


def _work_event_frame(api_version: int, event: str, **fields: Any) -> Dict[str, Any]:
    """One live work-event frame in the published contract's shape."""
    frame = {
        "api_version": api_version,
        "type": "event",
        "event": str(event),
        "project": str(fields.pop("project", "")),
        "release": str(fields.pop("release", "")),
        "task": str(fields.pop("task", "")),
        "stage": str(fields.pop("stage", "")),
    }
    frame.update(fields)
    return frame


def _http_headers(status: int, content_type: str, length: Optional[int]) -> bytes:
    reason = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden"}.get(
        status, "Status"
    )
    lines = [
        "HTTP/1.1 %d %s" % (status, reason),
        "Content-Type: %s" % content_type,
    ]
    if length is not None:
        lines.append("Content-Length: %d" % length)
        lines.append("Connection: close")
    else:
        lines.append("Transfer-Encoding: chunked")
        lines.append("Connection: close")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")


def _json_bytes(payload: Dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _send_json(connection: socket.socket, status: int, payload: Dict[str, Any]) -> None:
    body = _json_bytes(payload)
    connection.sendall(_http_headers(status, "application/json", len(body)) + body)


class _Reply:
    """Write one contract response, incrementally for a streamed operation."""

    def __init__(self, connection: socket.socket, *, streamed: bool) -> None:
        self.connection = connection
        self.streamed = streamed
        self.started = False

    def start(self) -> None:
        if self.started:
            return
        self.started = True
        if self.streamed:
            self.connection.sendall(
                _http_headers(200, "application/x-ndjson", None)
            )
        else:
            self.frame_bytes = bytearray()

    def send(self, payload: Dict[str, Any]) -> None:
        data = _json_bytes(payload) + b"\n"
        self.start()
        if self.streamed:
            self.connection.sendall(("%X\r\n" % len(data)).encode("ascii") + data + b"\r\n")
        else:
            self.frame_bytes.extend(data)

    def finish(self) -> None:
        self.start()
        if self.streamed:
            self.connection.sendall(b"0\r\n\r\n")
        else:
            body = bytes(self.frame_bytes)
            self.connection.sendall(
                _http_headers(200, "application/x-ndjson", len(body)) + body
            )


class _Request:
    def __init__(
        self,
        name: str,
        request_id: str,
        params: Dict[str, Any],
        *,
        answerable: bool = False,
        env: Optional[Dict[str, str]] = None,
        api_version: int = API_VERSION,
    ) -> None:
        self.name = name
        self.request_id = request_id
        self.params = params
        self.answerable = answerable
        self.api_version = api_version
        # The fixture environment of the daemon instance serving this request,
        # never the process environment another test may have changed.
        self.env: Dict[str, str] = env if env is not None else {}
        self.inputs: "queue.Queue[str]" = queue.Queue()
        self.interrupted = threading.Event()
        # What the handler lets the daemon do when the request is stopped, so
        # the state a stopped request leaves is reported before the stop is
        # answered.
        self.on_interrupt: List[Any] = []
        self.reply: Optional[_Reply] = None
        self.active = True

    def send_frame(self, payload: Dict[str, Any]) -> None:
        payload = dict(payload)
        payload.setdefault("api_version", self.api_version)
        assert self.reply is not None
        self.reply.send(payload)

    def output(self, record: Dict[str, Any], *, stream: str = "stdout") -> None:
        self.send_frame(
            {
                "type": "output",
                "stream": stream,
                "data": json.dumps(record, ensure_ascii=False),
            }
        )

    def result(self, result: Dict[str, Any]) -> None:
        payload = dict(result)
        payload.setdefault("ok", True)
        payload.setdefault("kind", self.name)
        payload.setdefault("text", "")
        payload.setdefault("error", "")
        self.send_frame(
            {
                "type": "result",
                "operation": self.name,
                "ok": bool(payload.get("ok") is not False),
                "exit_code": 0 if payload.get("ok") is not False else 1,
                "result": payload,
            }
        )

    def error(self, code: str, message: str, **details: Any) -> None:
        error: Dict[str, Any] = {"code": code, "message": message}
        error.update(details)
        self.send_frame({"type": "error", "ok": False, "error": error})

    def need_input(self) -> None:
        self.send_frame({"type": "need_stdin"})

    def read_input(self) -> Optional[str]:
        while True:
            if self.interrupted.is_set():
                return None
            try:
                return self.inputs.get(timeout=0.05)
            except queue.Empty:
                continue


class _CaptureRequest:
    """Collect the result a fixture handler gives without touching the network."""

    def __init__(self, name: str, params: Dict[str, Any], env: Dict[str, str]) -> None:
        self.name = name
        self.params = dict(params)
        self.env = dict(env)
        self.result_payload: Optional[Dict[str, Any]] = None
        self.error_payload: Optional[Dict[str, Any]] = None
        self.interrupted = threading.Event()

    def result(self, result: Dict[str, Any]) -> None:
        payload = dict(result)
        self.result_payload = payload

    def error(self, code: str, message: str, **details: Any) -> None:
        error: Dict[str, Any] = {"code": code, "message": message}
        error.update(details)
        self.error_payload = error

    def send_frame(self, payload: Dict[str, Any]) -> None:
        return


def _event_env(env: Dict[str, str]) -> Dict[str, str]:
    """The fixture environment without side-effect markers and request logs."""
    markers = (
        "LOG",
        "_OPEN",
        "_BUSY",
        "_SLOW",
        "_STALL",
        "_REFUSE",
        "_RELEASE",
        "_FAIL",
    )
    return {
        key: value
        for key, value in env.items()
        if not any(marker in key.upper() for marker in markers)
    }


def _record(path: Optional[str], payload: Any) -> None:
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _read_json(path: str, default: Any = None) -> Any:
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def _argv(name: str, params: Dict[str, Any]) -> List[str]:
    """The daemon request described in the log shape the tests already read."""
    argv = [name]
    project = params.get("project")
    if name == "command":
        argv = [str(item) for item in params.get("argv") or []]
        argv.append("--json")
        return argv
    if name == "say":
        argv.extend(["--text", str(params.get("text") or "")])
    elif name == "answer":
        if params.get("question_id"):
            argv.extend(["--question", str(params["question_id"])])
        for option in params.get("options") or []:
            argv.extend(["--option", str(option)])
        if params.get("text"):
            argv.extend(["--text", str(params["text"])])
    elif name == "task":
        action = str(params.get("action") or "")
        argv.append(action)
        if params.get("task_id"):
            argv.extend(["--task", str(params["task_id"])])
        if params.get("notes"):
            argv.extend(["--notes", str(params["notes"])])
    elif name == "plan":
        if params.get("goal"):
            argv.extend(["--goal", str(params["goal"])])
    elif name == "project-for":
        argv.append(str(params.get("folder") or ""))
    elif name == "use":
        argv.append(str(project or ""))
        argv.append("--json")
        return argv
    if project:
        argv.extend(["--project", str(project)])
    argv.append("--json")
    return argv


def _command_answer(
    request: _Request, payload: Any = None, *, exit_code: int = 0
) -> None:
    """Close one command operation as the published contract does.

    The command's own output travels on the operation's output stream and the
    terminal result carries only the command's exit code.
    """
    if payload is not None:
        text = (
            payload
            if isinstance(payload, str)
            else json.dumps(payload, ensure_ascii=False)
        )
        request.send_frame(
            {"type": "output", "stream": "stdout", "data": text}
        )
    request.result({"exit_code": int(exit_code)})


# ---------------------------------------------------------------------------
# Scripted streaming fixture


def _stream_script(env: Dict[str, str]) -> List[Dict[str, Any]]:
    path = env.get("STREAM_SCRIPT")
    if not path:
        return []
    loaded = _read_json(path, [])
    return loaded if isinstance(loaded, list) else []


def _kept_questions(env: Dict[str, str]) -> List[Dict[str, Any]]:
    path = env.get("STREAM_QUESTIONS")
    if not path:
        return []
    loaded = _read_json(path, [])
    if not isinstance(loaded, list):
        return []
    return [item for item in loaded if item.get("state", "pending") == "pending"]


def _stream_answer_record(request: _Request) -> None:
    env = request.env
    params = request.params
    identifier = str(params.get("question_id") or "")
    selected = [str(option) for option in params.get("options") or []]
    text = str(params.get("text") or "")
    known = [
        item for item in _kept_questions(env) if str(item.get("id") or "") == identifier
    ]
    if not known:
        request.error(
            "operation_failed",
            "no question with id %s" % (identifier or "(empty)"),
        )
        return
    _record(
        env.get("STREAM_ANSWER_LOG"),
        {"question": identifier, "selected": selected, "text": text},
    )
    path = env.get("STREAM_QUESTIONS")
    if path:
        loaded = _read_json(path, [])
        for item in loaded:
            if item.get("state", "pending") == "pending" and str(
                item.get("id") or ""
            ) == identifier:
                item["state"] = "answered"
                break
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(loaded, handle)
    request.result(
        {"ok": True, "kind": "answer", "text": "The answer is recorded."}
    )


def _stream_say(request: _Request) -> None:
    env = request.env
    params = request.params
    text = str(params.get("text") or "")
    _record(
        env.get("STREAM_SAY_LOG"),
        {"text": text},
    )
    _record(env.get("STREAM_LOG"), _argv("say", params))
    reply = ""
    for step in _stream_script(env):
        if request.interrupted.is_set():
            request.error("interrupted", "the request was interrupted")
            return
        if "sleep" in step:
            deadline = time.monotonic() + float(step["sleep"])
            while time.monotonic() < deadline:
                if request.interrupted.is_set():
                    request.error("interrupted", "the request was interrupted")
                    return
                time.sleep(0.01)
            continue
        if "text" in step:
            request.output({"kind": "text", "text": step["text"]})
            reply += str(step["text"])
            continue
        if "action" in step:
            request.output(dict(step["action"]))
            continue
        if "proposal" in step:
            request.output(dict(step["proposal"]))
            continue
        if "question" in step:
            request.output(dict(step["question"]))
            continue
        if "publish" in step:
            # Script state changes are published by file for the state tests.
            continue
        if "await_answer" in step:
            if not request.answerable:
                continue
            request.need_input()
            data = request.read_input()
            if data is None:
                return
            if data == "\x00EOF\x00":
                continue
            try:
                parsed: Any = json.loads(data)
            except ValueError:
                parsed = data.rstrip("\n")
            _record(env.get("STREAM_ANSWER_LOG"), parsed)
            continue
        if "abandon" in step:
            # The stream ends before the request reports its outcome.
            return
        if "final" in step:
            result = dict(step["final"])
            request.result(result)
            return
        if "exit" in step:
            error = step.get("error")
            if isinstance(error, dict):
                code = str(error.get("code") or "operation_failed")
                message = str(
                    error.get("message") or step.get("stderr") or "the request failed"
                )
            elif error:
                code = "operation_failed"
                message = str(error)
            else:
                code = "operation_failed"
                message = str(step.get("stderr") or "the request failed")
            request.error(code, message)
            return
    request.result({"ok": True, "reply": reply})


def _stream_handler(request: _Request) -> None:
    params = request.params
    name = request.name
    if name == "say":
        _stream_say(request)
        return
    if name == "answer":
        _stream_answer_record(request)
        return
    _record(request.env.get("STREAM_LOG"), _argv(name, params))
    if name == "tasks":
        request.result(
            {
                "ok": True,
                "tasks": [
                    {"id": "t-1", "state": "ready", "title": "add a login screen"},
                    {"id": "t-2", "state": "done", "title": "write the docs"},
                ],
            }
        )
        return
    if name == "status":
        request.result(
            {"ok": True, "release": {"version": "0.1.1", "state": "open"}}
        )
        return
    if name == "session":
        request.result(
            {
                "ok": True,
                "kind": "session",
                "text": "Session local reports its waiting questions.",
                "session": "local",
                "questions": _kept_questions(request.env),
            }
        )
        return
    if name == "projects":
        request.result({"ok": True, "projects": [], "text": ""})
        return
    if name == "project-for":
        request.result(
            {
                "ok": True,
                "folder": str(params.get("folder") or ""),
                "project": None,
            }
        )
        return
    if name == "use":
        key = str(params.get("project") or "")
        request.result(
            {
                "ok": True,
                "session": "local",
                "project": {"id": key, "name": key},
            }
        )
        return
    if name == "resume":
        request.result(
            {"ok": True, "kind": "control", "text": "the work is resumed", "paused": False}
        )
        return
    if name == "pause":
        request.result({"ok": True, "paused": True})
        return
    if name == "command":
        _command_answer(request, {"ok": True, "text": "done"})
        return
    request.result({"ok": True})


# ---------------------------------------------------------------------------
# Generic canned result fixture


def _stub_handler(request: _Request) -> None:
    env = request.env
    params = request.params
    name = request.name
    argv = _argv(name, params)
    _record(env.get("FORGEL_STUB_LOG"), argv)
    argv_path = env.get("FORGEL_STUB_ARGV")
    if argv_path:
        with open(argv_path, "w", encoding="utf-8") as handle:
            json.dump(argv, handle)
    sleep = env.get("FORGEL_STUB_SLEEP")
    if sleep:
        time.sleep(float(sleep))
    mode = env.get("FORGEL_STUB_MODE", "ok")
    if mode == "error":
        request.error("operation_failed", "engine refused: task is already closed")
        return
    if mode == "structured-error":
        request.error("task_closed", "task is already closed", kind="conflict")
        return
    if mode == "structured-error-string":
        request.error("operation_failed", "the milestone is missing")
        return
    if mode == "usage-other":
        request.error("validation", "bad goal")
        return
    if mode == "non-ascii":
        if name == "command":
            _command_answer(request, {"ok": True, "text": "Привет, мир"})
            return
        request.result({"ok": True, "text": "Привет, мир"})
        return
    if mode == "stdin":
        if name == "command":
            _command_answer(request, {"ok": True, "stdin_bytes": 0})
            return
        request.result({"ok": True, "stdin_bytes": 0})
        return
    if mode == "noisy":
        request.send_frame(
            {
                "type": "output",
                "stream": "stdout",
                "data": "log line with a brace { and no json here",
            }
        )
    if mode == "garbage":
        if name == "command":
            _command_answer(request, "engine fell over before answering: {broken")
            return
        request.result(
            {"ok": True, "text": "engine fell over before answering: {broken"}
        )
        return
    if mode in ("no-task-action", "no-task-action-ru", "no-task-accept"):
        if name == "task":
            request.error(
                "unsupported_operation",
                "the daemon offers no task operation for this action",
            )
            return
    if mode == "sleep":
        time.sleep(float(env.get("FORGEL_STUB_SLEEP", "10")))
    canned = env.get("FORGEL_STUB_STDOUT")
    source = canned if canned is not None else env.get("FORGEL_STUB_PAYLOAD")
    if source is not None:
        try:
            payload = json.loads(source)
        except ValueError:
            request.error("operation_failed", source.strip() or "unreadable answer")
            return
        if name == "command":
            failed = isinstance(payload, dict) and payload.get("ok") is False
            _command_answer(request, payload, exit_code=1 if failed else 0)
            return
        if isinstance(payload, dict) and payload.get("ok") is False:
            error = payload.get("error")
            if isinstance(error, dict):
                code = str(error.get("code") or "operation_failed")
                message = str(error.get("message") or "")
                extras = {
                    key: value
                    for key, value in error.items()
                    if key not in ("code", "message")
                }
                request.error(code, message, **extras)
            else:
                request.error("operation_failed", str(error or ""))
            return
        if isinstance(payload, dict):
            request.result(payload)
            return
    if name == "command":
        raw = [str(item) for item in params.get("argv") or []]
        _command_answer(
            request,
            {
                "ok": True,
                "command": raw[0] if raw else "command",
                "args": raw[1:],
                "project": params.get("project"),
            },
        )
        return
    request.result(
        {
            "ok": True,
            "command": name,
            "args": [],
            "project": params.get("project"),
        }
    )


# ---------------------------------------------------------------------------
# Per-fixture answer models


# ---------------------------------------------------------------------------
# Fixture models shared by the session suites


def _project_ref(value: Any) -> Optional[Dict[str, str]]:
    if isinstance(value, str) and value:
        return {"id": value, "name": value}
    if isinstance(value, dict):
        return value
    return None


def _state_reply(request: _Request, payload: Optional[Dict[str, Any]] = None) -> None:
    result = dict(payload or {})
    result.setdefault("ok", True)
    result.setdefault("kind", request.name)
    result.setdefault("text", "")
    result.setdefault("error", "")
    request.result(result)


def _publish_state(path: str, value: Any) -> None:
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(value, handle)
    os.replace(temporary, path)


def _say_steps(
    request: _Request,
    steps: List[Dict[str, Any]],
    *,
    project: str = "",
    state_path: Optional[str] = None,
    open_marker: Optional[str] = None,
    text_marker: Optional[str] = None,
) -> bool:
    if open_marker and text_marker is not None:
        with open(open_marker, "w", encoding="utf-8") as handle:
            handle.write(text_marker)
    reply = ""
    for step in steps:
        if request.interrupted.is_set():
            request.error("interrupted", "the request was interrupted")
            return True
        if "sleep" in step:
            deadline = time.monotonic() + float(step["sleep"])
            while time.monotonic() < deadline:
                if request.interrupted.is_set():
                    request.error("interrupted", "the request was interrupted")
                    return True
                time.sleep(0.01)
            continue
        if "publish" in step and state_path:
            _publish_state(state_path, step["publish"])
            continue
        if "action" in step:
            request.output(dict(step["action"]))
            continue
        if "text" in step:
            payload = {"kind": "text", "text": step["text"]}
            if project:
                payload["project"] = project
            request.output(payload)
            reply += str(step["text"])
            continue
        if "abandon" in step:
            return True
        if "error" in step:
            request.error("operation_failed", str(step["error"]))
            return True
        if "final" in step:
            request.result(dict(step["final"]))
            return True
    request.result({"ok": True, "reply": reply or "done"})
    return True


def _conversation_handler(request: _Request) -> bool:
    env = request.env
    name = request.name
    params = request.params
    log = env.get("CONVERSATION_LOG")
    _record(
        log,
        {
            "command": name,
            **({"text": str(params.get("text") or "")} if name == "say" else {}),
        },
    )
    if name == "say":
        scripted = _read_json(env.get("CONVERSATION_REPLIES") or "", []) or []
        count = 0
        if log and os.path.exists(log):
            for line in Path(log).read_text(encoding="utf-8").splitlines():
                if line.strip() and json.loads(line).get("command") == "say":
                    count += 1
        position = count - 1
        answer = scripted[position] if 0 <= position < len(scripted) else {}
        if not isinstance(answer, dict):
            answer = {}
        for action in answer.get("actions") or []:
            request.output(dict(action))
        for piece in answer.get("pieces") or [answer.get("reply", "the agent answered")]:
            request.output({"kind": "text", "text": piece})
        proposal = answer.get("proposal")
        if proposal:
            request.output(dict(proposal))
            request.need_input()
            data = request.read_input()
            if data and data != "\x00EOF\x00":
                try:
                    recorded: Any = json.loads(data)
                except ValueError:
                    recorded = data.rstrip("\n")
                _record(env.get("CONVERSATION_ANSWERS"), recorded)
        if answer.get("sleep") is not None:
            time.sleep(float(answer["sleep"]))
        request.result({"ok": True})
        return True
    if name == "tasks":
        request.result(
            {"ok": True, "tasks": [{"id": "t-1", "state": "ready", "title": "a task"}]}
        )
        return True
    if name == "status":
        request.result({"ok": True, "release": {"version": "0.1.1", "state": "open"}})
        return True
    if name == "project-for":
        request.result({"ok": True, "project": None})
        return True
    if name == "projects":
        request.result({"ok": True, "projects": [], "text": ""})
        return True
    if name == "session":
        request.result({"ok": True, "project": None, "questions": []})
        return True
    request.result({"ok": True, "reply": "done"})
    return True


def _idle_handler(request: _Request) -> bool:
    env = request.env
    params = request.params
    argv = [str(item) for item in params.get("argv") or []]
    name = argv[0] if request.name == "command" and argv else request.name
    _record(env.get("IDLE_STUB_LOG"), _argv(request.name, params))
    busy = env.get("IDLE_STUB_BUSY")
    if busy:
        if os.path.exists(busy):
            with open(busy + ".overlap", "a", encoding="utf-8") as handle:
                handle.write(json.dumps(_argv(name, params), ensure_ascii=False) + "\n")
        else:
            with open(busy, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(_argv(name, params), ensure_ascii=False))
    try:
        slow = env.get("IDLE_STUB_SLOW")
        if slow and name == slow:
            time.sleep(float(env.get("IDLE_STUB_SLOW_SECONDS") or 2.0))
        fail = env.get("IDLE_STUB_FAIL")
        if name in ("tasks", "status") and fail and os.path.exists(fail):
            request.error("operation_failed", "the engine is down")
            return True
        unreadable = env.get("IDLE_STUB_FAIL_READ")
        if (
            name in ("session", "projects", "tasks", "status")
            and unreadable
            and os.path.exists(unreadable)
        ):
            request.error("operation_failed", "the engine is down")
            return True
        stall = env.get("IDLE_STUB_STALL")
        refuse = env.get("IDLE_STUB_REFUSE")
        if refuse and name == refuse:
            request.error(
                "work_disabled",
                "the work cannot be resumed: the installation owner has stopped it",
            )
            return True
        if stall and name == stall:
            release = env.get("IDLE_STUB_RELEASE")
            deadline = time.monotonic() + 120.0
            while release and not os.path.exists(release):
                if time.monotonic() > deadline or request.interrupted.is_set():
                    break
                time.sleep(0.05)
            if request.name == "command":
                _command_answer(
                    request,
                    {"ok": True, "kind": "control", "text": "the work is resumed"},
                )
            else:
                request.result(
                    {"ok": True, "text": "the work is resumed", "exit_code": 0}
                )
            return True
        if name == "say":
            request.result({"ok": True, "reply": "the agent answered"})
            return True
        if name == "project-for":
            request.result({"ok": True, "kind": "project_for", "project": None})
            return True
        if request.name == "command":
            _command_answer(request, {"ok": True, "text": "done"})
            return True
        state = _read_json(env.get("IDLE_STUB_STATE") or "", {}) or {}
        project = str(params.get("project") or "")
        if name == "projects":
            request.result(
                {
                    "ok": True,
                    "kind": "projects",
                    "text": str(state.get("text") or ""),
                    "projects": list(state.get("projects") or []),
                }
            )
            return True
        work = state.get("work")
        if project and isinstance(work, dict):
            payload = work.get(project) or {"ok": True}
        else:
            payload = state
        _state_reply(request, payload if isinstance(payload, dict) else {"ok": True})
        return True
    finally:
        if busy and os.path.exists(busy):
            try:
                os.unlink(busy)
            except OSError:
                pass


def _activity_handler(request: _Request) -> bool:
    env = request.env
    name = request.name
    params = request.params
    state_env = env.get("ACTIVITY_STUB_STATE") or env.get("LIVE_ORDER_STATE")
    project_env = env.get("ACTIVITY_STUB_PROJECT") or env.get("LIVE_ORDER_PROJECT") or ""
    log = env.get("ACTIVITY_STUB_LOG")
    if log:
        _record(log, _argv(name, params))
    if name == "project-for":
        request.result(
            {
                "ok": True,
                "kind": "project_for",
                "text": "folder",
                "folder": str(params.get("folder") or ""),
                "project": _project_ref(project_env),
            }
        )
        return True
    if name == "active":
        request.result({"ok": True, "text": "active", "project": None})
        return True
    if name == "projects":
        request.result({"ok": True, "kind": "projects", "text": "", "projects": []})
        return True
    state = _read_json(state_env or "", {}) or {}
    if name == "session":
        request.result(
            {
                "ok": True,
                "kind": "session",
                "text": "session",
                "session": "local",
                "project": None,
                "questions": state.get("questions") or [],
            }
        )
        return True
    if name == "tasks":
        request.result({"ok": True, "tasks": state.get("tasks") or []})
        return True
    if name == "status":
        release = {"version": "0.10.0", "state": "running"}
        if state.get("stage"):
            release["stage"] = state["stage"]
        request.result({"ok": True, "release": release})
        return True
    if name == "answer":
        _record(env.get("STREAM_ANSWER_LOG") or env.get("LIVE_ORDER_ANSWER_LOG"), {
            "question": str(params.get("question_id") or ""),
            "selected": list(params.get("options") or []),
            "text": str(params.get("text") or ""),
        })
        request.result(
            {"ok": True, "kind": "answer", "text": "The answer is recorded."}
        )
        return True
    if name == "use":
        request.result(
            {
                "ok": True,
                "kind": "use",
                "text": "selected " + project_env,
                "project": _project_ref(project_env),
            }
        )
        return True
    if name == "say":
        _say_steps(
            request,
            list(state.get("say") or []),
            project=project_env,
            state_path=state_env,
        )
        return True
    request.result({"ok": True})
    return True


def _indicator_handler(request: _Request) -> bool:
    env = request.env
    name = request.name
    params = request.params
    state_env = env.get("INDICATOR_STUB_STATE") or ""
    project_env = env.get("INDICATOR_STUB_PROJECT") or ""
    _record(env.get("INDICATOR_STUB_LOG"), _argv(name, params))
    state = _read_json(state_env, {}) or {}
    if name == "project-for":
        request.result(
            {
                "ok": True,
                "kind": "project_for",
                "text": "folder",
                "folder": str(params.get("folder") or ""),
                "project": _project_ref(project_env),
            }
        )
        return True
    if name == "active":
        request.result({"ok": True, "text": "active", "project": None})
        return True
    if name == "projects":
        request.result({"ok": True, "kind": "projects", "text": "", "projects": []})
        return True
    if name == "session":
        request.result(
            {
                "ok": True,
                "kind": "session",
                "text": "session",
                "session": "local",
                "project": None,
                "questions": [],
            }
        )
        return True
    if name == "tasks":
        request.result({"ok": True, "tasks": state.get("tasks") or []})
        return True
    if name == "status":
        request.result(
            {"ok": True, "release": {"version": "0.10.0", "state": "running"}}
        )
        return True
    if name == "say":
        _say_steps(request, list(state.get("say") or []), project=project_env)
        return True
    request.result({"ok": True})
    return True


def _live_work_handler(request: _Request) -> bool:
    env = request.env
    name = request.name
    params = request.params
    state_env = env.get("LIVE_STUB_STATE") or ""
    open_marker = env.get("LIVE_STUB_OPEN") or ""
    project_env = env.get("LIVE_STUB_PROJECT") or ""
    project = str(params.get("project") or "")
    state = _read_json(state_env, {}) or {}
    if name == "project-for":
        request.result(
            {
                "ok": True,
                "kind": "project_for",
                "text": "folder",
                "folder": str(params.get("folder") or ""),
                "project": _project_ref(project_env),
            }
        )
        return True
    if name == "active":
        request.result({"ok": True, "text": "active", "project": None})
        return True
    if name == "projects":
        request.result(
            {
                "ok": True,
                "kind": "projects",
                "text": "",
                "projects": [{"id": "acme-1", "name": "acme"}],
            }
        )
        return True
    if name == "tasks":
        request.result(
            {
                "ok": True,
                "tasks": state.get("tasks")
                or [{"id": "t-9", "state": "ready", "title": "the queued work"}],
            }
        )
        return True
    if name == "status":
        release = {"version": "0.4.0", "state": "open"}
        if state.get("stage"):
            release["stage"] = state["stage"]
        request.result({"ok": True, "release": release})
        return True
    if name == "session":
        request.result({"ok": True, "project": project or None})
        return True
    if name != "say":
        request.result({"ok": True})
        return True
    text = str(params.get("text") or "")
    if open_marker:
        with open(open_marker, "w", encoding="utf-8") as handle:
            handle.write(text)
    def publish(tasks=(), stage=""):
        _publish_state(state_env, {"tasks": list(tasks), "stage": stage})
    def output_text(piece: str):
        payload = {"kind": "text", "text": piece}
        if project:
            payload["project"] = project
        request.output(payload)
    if text.startswith("watch the work"):
        publish([{"id": "t-1", "state": "running", "title": "open the entry point"},
                 {"id": "t-2", "state": "ready", "title": "record the decision"}])
        time.sleep(1.2)
        publish([{"id": "t-1", "state": "done", "title": "open the entry point"},
                 {"id": "t-2", "state": "running", "title": "record the decision"}])
        time.sleep(1.2)
        publish([{"id": "t-1", "state": "done", "title": "open the entry point"},
                 {"id": "t-2", "state": "done", "title": "record the decision"}])
        output_text("The work is done.")
    elif text.startswith("run the release"):
        publish((), "audit")
        time.sleep(1.2)
        output_text("\nThe release is being audited.")
        publish((), "finalize")
        time.sleep(1.2)
        output_text("\nThe release is being finalized.")
        publish(())
        output_text("\nThe release is published.")
    elif text.startswith("quiet work"):
        publish([{"id": "t-5", "state": "running", "title": "wait for the check"}])
        time.sleep(2.4)
        output_text("The quiet work ended.")
    elif text.startswith("fail the work"):
        publish([{"id": "t-3", "state": "running", "title": "publish the release"}])
        time.sleep(1.2)
        request.error("work_failed", "the work cannot be finished")
        if open_marker:
            try:
                os.unlink(open_marker)
            except OSError:
                pass
        return True
    elif text.startswith("hang on"):
        publish([{"id": "t-4", "state": "running", "title": "wait for the lock"}])
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline and not request.interrupted.is_set():
            time.sleep(0.02)
        if request.interrupted.is_set():
            # The stopped work is no longer being worked on, so the engine
            # stops reporting a running task.
            publish(())
    elif text.startswith("watch the locked task"):
        publish([{"id": "t-6", "state": "running", "title": "use password=hunter2"}])
        time.sleep(1.2)
    if open_marker:
        try:
            os.unlink(open_marker)
        except OSError:
            pass
    request.result({"ok": True, "reply": "done"})
    return True


def _moving_handler(request: _Request) -> bool:
    env = request.env
    name = request.name
    params = request.params
    state_env = env.get("MOVING_STUB_STATE") or ""
    project_env = env.get("MOVING_STUB_PROJECT") or ""
    _record(env.get("MOVING_STUB_LOG"), _argv(name, params))
    state = _read_json(state_env, {}) or {}
    project = str(params.get("project") or "")
    if name == "project-for":
        request.result(
            {
                "ok": True,
                "kind": "project_for",
                "text": "folder",
                "folder": str(params.get("folder") or ""),
                "project": _project_ref(project_env),
            }
        )
        return True
    if name == "tasks":
        work = state.get("work") or {}
        if project and project in work:
            request.result({"ok": True, "tasks": work[project]})
        else:
            request.result({"ok": True, "tasks": state.get("tasks") or []})
        return True
    if name == "status":
        release = {"version": "0.9.0", "state": "running"}
        if state.get("stage"):
            release["stage"] = state["stage"]
        request.result({"ok": True, "release": release})
        return True
    if name == "projects":
        request.result(
            {
                "ok": True,
                "projects": state.get("projects") or [],
                "text": state.get("projects_text") or "",
            }
        )
        return True
    if name == "session":
        request.result({"ok": True, "project": project or None})
        return True
    if name == "say":
        _say_steps(request, list(state.get("say") or []), project=project)
        return True
    request.result({"ok": True})
    return True


def _section_handler(request: _Request) -> bool:
    env = request.env
    name = request.name
    params = request.params
    state_env = env.get("SECTION_STUB_STATE") or ""
    project_env = env.get("SECTION_STUB_PROJECT") or ""
    _record(env.get("SECTION_STUB_LOG"), _argv(name, params))
    if name == "project-for":
        request.result(
            {
                "ok": True,
                "kind": "project_for",
                "text": "folder",
                "folder": str(params.get("folder") or ""),
                "project": _project_ref(project_env),
            }
        )
        return True
    if name == "active":
        request.result({"ok": True, "text": "active", "project": None})
        return True
    if name == "say":
        request.result({"ok": True, "reply": "the agent answered"})
        return True
    if name == "use":
        key = str(params.get("project") or "")
        request.result({"ok": True, "project": key})
        return True
    project = str(params.get("project") or "")
    state = _read_json(state_env, {}) or {}
    payload = (
        state.get(project)
        or state.get("*")
        or {"ok": True, "tasks": [], "release": {"version": "0.4.0", "state": "open"}}
    )
    _state_reply(request, payload if isinstance(payload, dict) else {"ok": True})
    return True


def _place_handler(request: _Request) -> bool:
    env = request.env
    name = request.name
    params = request.params
    _record(env.get("PLACE_STUB_LOG"), _argv(name, params))
    state = _read_json(env.get("PLACE_STUB_STATE") or "", {}) or {}
    down = env.get("PLACE_STUB_FAIL")
    if down and (down == "*" or down == name):
        request.error("operation_failed", "the engine is down")
        return True
    if name == "project-for":
        if env.get("PLACE_STUB_FAIL_PLACE"):
            request.error("operation_failed", "the folder cannot be read")
            return True
        folder = str(params.get("folder") or "")
        if not os.path.isdir(folder):
            request.error(
                "operation_failed",
                "the folder %s does not exist or cannot be read" % folder,
            )
            return True
        resolved = os.path.realpath(folder)
        owning = [
            (len(root), key)
            for root, key in state.get("attached", {}).items()
            if resolved == root or resolved.startswith(root.rstrip(os.sep) + os.sep)
        ]
        owning.sort(reverse=True)
        selected = owning[0][1] if owning else None
        request.result(
            {
                "ok": True,
                "kind": "project_for",
                "text": "folder %s" % folder,
                "folder": folder,
                "project": _project_ref(selected),
            }
        )
        return True
    if name == "active":
        selected = state.get("active")
        request.result(
            {
                "ok": True,
                "kind": "active",
                "text": "active",
                "project": _project_ref(selected),
            }
        )
        return True
    if name == "session":
        asked = str(params.get("session") or state.get("default", "local"))
        selected = state.get("sessions", {}).get(asked)
        request.result(
            {
                "ok": True,
                "kind": "session",
                "text": "session %s" % asked,
                "session": asked,
                "project": _project_ref(selected),
            }
        )
        return True
    if name == "use":
        session_name = str(params.get("session") or state.get("default", "local"))
        key = str(params.get("project") or "")
        sessions = state.setdefault("sessions", {})
        sessions[session_name] = key
        path = env.get("PLACE_STUB_STATE")
        if path:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(state, handle)
        request.result(
            {
                "ok": True,
                "kind": "use",
                "text": "selected %s" % key,
                "session": session_name,
                "project": _project_ref(key),
            }
        )
        return True
    asked = str(params.get("project") or "")
    if name == "tasks":
        request.result({"ok": True, "tasks": state.get("tasks", {}).get(asked, [])})
        return True
    if name == "status":
        request.result({"ok": True, "release": state.get("status", {})})
        return True
    if name == "say":
        messages = state.get("messages")
        if messages is None:
            request.result({"ok": True, "reply": "the agent answered"})
            return True
        for message in messages:
            payload = {"kind": "text", "text": message.get("text", "")}
            if message.get("project"):
                payload["project"] = message["project"]
            request.output(payload)
        request.result({"ok": True, "reply": "the agent answered"})
        return True
    if request.name == "command":
        argv = [str(item) for item in params.get("argv") or []]
        verb = argv[0] if argv else ""
        paused = verb == "pause"
        _command_answer(
            request,
            {
                "ok": True,
                "kind": "control",
                "text": "the work is paused" if paused else "the work is resumed",
                "paused": paused,
            },
        )
        return True
    request.result({"ok": True, "command": name})
    return True


def _session_handler(request: _Request) -> bool:
    env = request.env
    name = request.name
    params = request.params
    _record(env.get("SESSION_STUB_LOG"), _argv(name, params))
    try:
        payload = json.loads(env.get("SESSION_STUB_PAYLOAD") or "{}")
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    if name == "say":
        if env.get("SESSION_STUB_FAIL_SAY"):
            request.error("operation_failed", "the engine refused the request in its own words")
            return True
        if env.get("SESSION_STUB_ECHO"):
            request.result(
                {"ok": True, "reply": "echo: " + str(params.get("text") or "")}
            )
        else:
            request.result({"ok": True, "reply": "the agent answered"})
        return True
    if name == "project-for":
        selected = env.get("SESSION_STUB_PROJECT")
        request.result(
            {
                "ok": True,
                "kind": "project_for",
                "text": "folder",
                "folder": str(params.get("folder") or ""),
                "project": _project_ref(selected),
            }
        )
        return True
    if name == "active":
        request.result({"ok": True, "kind": "active", "text": "active", "project": None})
        return True
    if name == "use" and env.get("SESSION_STUB_REJECT_USE"):
        request.error("unknown_project", "no such project")
        return True
    if name == "resume" and env.get("SESSION_STUB_REJECT_RESUME"):
        request.error(
            "work_disabled",
            "the work cannot be resumed while the owner has stopped it",
        )
        return True
    if name == "resume":
        request.result(
            {"ok": True, "kind": "control", "text": "the work is resumed", "paused": False}
        )
        return True
    if name == "plan":
        request.result(
            {
                "ok": True,
                "plan": {
                    "tasks": [
                        {"id": "t-1", "state": "planned", "title": "first"},
                        {"id": "t-2", "state": "planned", "title": "second"},
                    ]
                },
            }
        )
        return True
    if name == "use":
        key = str(params.get("project") or "")
        request.result(
            {"ok": True, "kind": "use", "project": _project_ref(key)}
        )
        return True
    if name == "tasks":
        result = dict(payload)
        result.setdefault("ok", True)
        request.result(result)
        return True
    if name == "status":
        result = dict(payload)
        result.setdefault("ok", True)
        request.result(result)
        return True
    if name == "projects":
        request.result(
            {
                "ok": True,
                "kind": "projects",
                "text": payload.get("projects_text") or "",
                "projects": payload.get("projects") or [],
            }
        )
        return True
    if name == "session":
        request.result(
            {
                "ok": True,
                "kind": "session",
                "session": "local",
                "project": payload.get("project"),
                "questions": payload.get("questions") or [],
            }
        )
        return True
    if name == "command":
        argv = [str(item) for item in params.get("argv") or []]
        command = argv[0] if argv else ""
        if command == "resume":
            if env.get("SESSION_STUB_REJECT_RESUME"):
                request.error(
                    "work_disabled",
                    "the work cannot be resumed while the owner has stopped it",
                )
            else:
                _command_answer(
                    request,
                    {
                        "ok": True,
                        "kind": "control",
                        "text": "the work is resumed",
                        "paused": False,
                    },
                )
            return True
        if command == "status":
            result = dict(payload)
            result.setdefault("ok", True)
            result.setdefault("text", "")
            _command_answer(request, result)
            return True
        if command == "use" and env.get("SESSION_STUB_REJECT_USE"):
            request.error("unknown_project", "no such project")
            return True
        _command_answer(request, {"ok": True, "text": "done"})
        return True
    _state_reply(request, payload)
    return True


def _task_list_handler(request: _Request) -> bool:
    env = request.env
    name = request.name
    params = request.params
    _record(env.get("TASK_LIST_LOG"), _argv(name, params))
    if name == "tasks":
        try:
            payload = json.loads(env.get("TASK_LIST_TASKS") or "{}")
        except ValueError:
            payload = {}
        _state_reply(request, payload if isinstance(payload, dict) else {})
        return True
    if name == "status":
        try:
            payload = json.loads(env.get("TASK_LIST_STATUS") or "{}")
        except ValueError:
            payload = {}
        _state_reply(request, payload if isinstance(payload, dict) else {})
        return True
    if name == "project-for":
        request.result(
            {
                "ok": True,
                "folder": str(params.get("folder") or ""),
                "project": None,
            }
        )
        return True
    if name == "projects":
        request.result({"ok": True, "projects": [], "text": ""})
        return True
    if name == "session":
        request.result({"ok": True})
        return True
    if name == "use":
        key = str(params.get("project") or "")
        request.result({"ok": True, "project": _project_ref(key)})
        return True
    if name == "say":
        request.result({"ok": True, "reply": "done"})
        return True
    request.result({"ok": True})
    return True


def _startup_handler(request: _Request) -> bool:
    name = request.name
    params = request.params
    if name == "project-for":
        request.result(
            {
                "ok": True,
                "kind": "project_for",
                "folder": str(params.get("folder") or ""),
                "project": {"id": "acme", "name": "acme"},
            }
        )
        return True
    if name == "tasks":
        request.result({"ok": True, "tasks": []})
        return True
    if name == "status":
        request.result(
            {"ok": True, "release": {"version": "0.9.0", "state": "running"}}
        )
        return True
    if name == "projects":
        request.result({"ok": True, "projects": [], "text": ""})
        return True
    if name == "session":
        request.result({"ok": True, "project": "acme", "questions": []})
        return True
    if name == "say":
        answer = request.env.get("STARTUP_STUB_ANSWER") or "the answer arrived"
        for index in range(0, len(answer), 20):
            request.output(
                {"kind": "text", "text": answer[index:index + 20], "project": "acme"}
            )
        request.result({"ok": True, "reply": "done"})
        return True
    request.result({"ok": True})
    return True


def _redact_reply_handler(request: _Request) -> bool:
    name = request.name
    if name == "say":
        reply = request.env.get("REDACT_STUB_REPLY")
        if reply is None:
            reply = "'token': 'abc123' and the token: abc123 was stored"
        request.result({"ok": True, "reply": reply})
        return True
    if name == "tasks":
        request.result(
            {
                "ok": True,
                "tasks": [
                    {"id": "t-1", "state": "ready", "title": "use password=hunter2"}
                ],
            }
        )
        return True
    if name == "status":
        request.result({"ok": True, "release": {"version": "0.1.1", "state": "open"}})
        return True
    if name == "project-for":
        request.result({"ok": True, "project": None})
        return True
    if name == "projects":
        request.result({"ok": True, "projects": [], "text": ""})
        return True
    if name == "session":
        request.result({"ok": True, "project": None, "questions": []})
        return True
    request.result({"ok": True, "release": {"version": "0.1.1", "state": "open"}})
    return True


def _redact_error_handler(request: _Request) -> bool:
    if request.name in ("project-for", "projects", "session"):
        _redact_reply_handler(request)
        return True
    if request.name == "tasks":
        request.result({"ok": True, "tasks": []})
        return True
    if request.name == "status":
        request.result({"ok": True, "release": {"version": "0.1.1", "state": "open"}})
        return True
    request.error("operation_failed", "denied: password: hunter2")
    return True


# Named handlers a suite can attach explicitly to its daemon.
stream_handler = _stream_handler
stub_handler = _stub_handler
conversation_handler = _conversation_handler
idle_handler = _idle_handler
activity_handler = _activity_handler
indicator_handler = _indicator_handler
live_work_handler = _live_work_handler
moving_handler = _moving_handler
section_handler = _section_handler
place_handler = _place_handler
session_handler = _session_handler
task_list_handler = _task_list_handler
startup_handler = _startup_handler
redact_reply_handler = _redact_reply_handler
redact_error_handler = _redact_error_handler


def _env_handler(request: _Request) -> Optional[bool]:
    """Dispatch to the fixture model this daemon instance is bound to."""
    env = request.env
    if "STREAM_SCRIPT" in env or "STREAM_SAY_LOG" in env or "STREAM_QUESTIONS" in env:
        _stream_handler(request)
        return True
    if "CONVERSATION_LOG" in env or "CONVERSATION_REPLIES" in env:
        _conversation_handler(request)
        return True
    if "IDLE_STUB_STATE" in env:
        _idle_handler(request)
        return True
    if "ACTIVITY_STUB_STATE" in env or "LIVE_ORDER_STATE" in env:
        _activity_handler(request)
        return True
    if "INDICATOR_STUB_STATE" in env:
        _indicator_handler(request)
        return True
    if "LIVE_STUB_STATE" in env:
        _live_work_handler(request)
        return True
    if "MOVING_STUB_STATE" in env:
        _moving_handler(request)
        return True
    if "SECTION_STUB_STATE" in env:
        _section_handler(request)
        return True
    if "PLACE_STUB_STATE" in env:
        _place_handler(request)
        return True
    if "SESSION_STUB_PAYLOAD" in env:
        _session_handler(request)
        return True
    if "TASK_LIST_TASKS" in env or "TASK_LIST_STATUS" in env:
        _task_list_handler(request)
        return True
    if "STARTUP_STUB_ANSWER" in env:
        _startup_handler(request)
        return True
    if "FORGEL_STUB_STDOUT" in env or "FORGEL_STUB_MODE" in env or "FORGEL_STUB_LOG" in env:
        _stub_handler(request)
        return True
    return None


class DaemonServer:
    """A loopback daemon speaking the published API contract."""

    def __init__(
        self,
        home: Path,
        handler: Optional[Any] = None,
        env: Optional[Dict[str, str]] = None,
    ) -> None:
        self.home = Path(home).expanduser().resolve()
        self.handler = handler
        # The fixture environment belongs to this daemon instance alone; a
        # request never reads the ambient process environment.
        self.env: Dict[str, str] = env if env is not None else {}
        self.requests: List[Dict[str, Any]] = []
        self._active: Dict[str, _Request] = {}
        self._lock = threading.Lock()
        self._event_write_lock = threading.Lock()
        self._event_connections: set = set()
        self.input_ends: List[str] = []
        # A hook the fixture runs as a request stops must not fail unnoticed:
        # the failure is kept and surfaces when the daemon is closed, so the
        # stopped state a scenario asserts is known to have been produced.
        self.interrupt_failures: List[BaseException] = []
        self.api_version = API_VERSION
        self.event_subscriptions: List[Optional[str]] = []
        self._stop = threading.Event()
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(64)
        self._listener.settimeout(0.05)
        _host, port = self._listener.getsockname()[:2]
        self.port = int(port)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        self._write_home()

    def _write_home(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        endpoint = self.home / "daemon.endpoint"
        endpoint.write_text(
            json.dumps({"address": "127.0.0.1", "port": self.port}) + "\n",
            encoding="utf-8",
        )
        os.chmod(endpoint, 0o600)
        token = self.home / "daemon.token"
        token.write_text(LOCAL_CREDENTIAL + "\n", encoding="utf-8")
        os.chmod(token, 0o600)
        try:
            os.chmod(self.home, 0o700)
        except OSError:
            pass

    def close(self) -> None:
        self._stop.set()
        try:
            self._listener.close()
        except OSError:
            pass
        self.drop_event_connections()
        self._thread.join(2.0)
        if self.interrupt_failures:
            failure = self.interrupt_failures.pop(0)
            self.interrupt_failures.clear()
            raise failure

    def drop_event_connections(self) -> None:
        """Close the open work-event subscriptions, as a lost connection does."""
        with self._lock:
            connections = list(self._event_connections)
        for connection in connections:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                connection.close()
            except OSError:
                pass

    # -- work-event feed -------------------------------------------------

    def _capture_operation(
        self, name: str, params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Ask the fixture for one operation's answer without any side effect."""
        request = _CaptureRequest(name, params, _event_env(self.env))
        handled = False
        try:
            if self.handler is not None:
                handled = bool(self.handler(request))
            if not handled:
                handled = bool(_env_handler(request))
            if not handled:
                _stub_handler(request)
        except Exception:
            return None
        if request.result_payload is not None:
            return request.result_payload
        return None

    def _event_projects(self) -> Dict[str, str]:
        """The keys and readable names of every project the daemon holds."""
        payload = self._capture_operation("projects", {})
        found: Dict[str, str] = {}
        if not isinstance(payload, dict):
            return found
        entries = payload.get("projects")
        if not isinstance(entries, list):
            return found
        for entry in entries:
            if isinstance(entry, dict):
                key = entry.get("id") or entry.get("key") or entry.get("name")
                name = entry.get("name") or entry.get("title") or key
            elif isinstance(entry, str):
                key = entry.strip()
                name = key
            else:
                continue
            if isinstance(key, str) and key.strip():
                found[key.strip()] = str(name or key).strip() or key.strip()
        return found

    def _event_snapshot(
        self, key: str, params_key: str, name: str
    ) -> Optional[Dict[str, Any]]:
        """One project's snapshot in the released daemon's frame shape."""
        params = {"project": params_key} if params_key else {}
        tasks_payload = self._capture_operation("tasks", params)
        status_payload = self._capture_operation("status", params)
        if tasks_payload is None or status_payload is None:
            return None
        raw_tasks = tasks_payload.get("tasks")
        tasks: List[Dict[str, Any]] = []
        for entry in raw_tasks if isinstance(raw_tasks, list) else []:
            if not isinstance(entry, dict):
                continue
            item: Dict[str, Any] = {
                "id": str(entry.get("id") or entry.get("task_id") or ""),
                "title": str(entry.get("title") or entry.get("name") or ""),
                "status": str(
                    entry.get("status")
                    or entry.get("state")
                    or entry.get("phase")
                    or ""
                ),
                "release": str(
                    entry.get("release") or entry.get("release_id") or ""
                ),
            }
            stage = str(entry.get("stage") or entry.get("step") or "")
            if stage:
                item["task_stage"] = stage
            tasks.append(item)
        release = status_payload.get("release")
        raw_releases: List[Any] = []
        if isinstance(release, dict):
            raw_releases = [release]
        elif isinstance(release, list):
            raw_releases = [item for item in release if isinstance(item, dict)]
        releases: List[Dict[str, Any]] = []
        release_stage = ""
        status = ""
        active_release = ""
        for item in raw_releases:
            value = item.get("stage") or item.get("step") or ""
            if value:
                release_stage = str(value)
            state = str(item.get("status") or item.get("state") or "")
            if state and not status:
                status = state
            identifier = str(
                item.get("id") or item.get("version") or item.get("tag") or "release"
            )
            if not active_release:
                active_release = identifier
            record: Dict[str, Any] = {
                "id": identifier,
                "title": str(item.get("title") or item.get("name") or ""),
                "status": state,
            }
            for field in ("finished", "total", "tasks_finished", "tasks_total"):
                if field in item:
                    record[field] = item[field]
            releases.append(record)
        active = next(
            (
                entry
                for entry in tasks
                if entry["status"].lower()
                in ("running", "review", "working", "active", "in_progress")
            ),
            None,
        )
        if active is not None:
            work = "task"
            task_id = active["id"]
            release_id = active["release"] or active_release
        elif releases:
            work = "release"
            task_id = ""
            release_id = active_release
        else:
            work = ""
            task_id = ""
            release_id = ""
        snapshot = {
            "project": key,
            "name": name,
            "release": release_id,
            "task": task_id,
            # The recorded status of the work is not the release's stage; the
            # concrete stage the release reached has a field of its own.
            "stage": status,
            "release_stage": release_stage,
            "work": work,
            "tasks": tasks,
            "releases": releases,
            "at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
        }
        for field in ("tasks_finished", "tasks_total"):
            if field in status_payload:
                snapshot[field] = status_payload[field]
        return snapshot

    def _event_snapshots(
        self, project: Optional[str]
    ) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
        names = self._event_projects()
        if project is not None:
            keys = [project]
            names.setdefault(project, project)
        elif names:
            keys = list(names.keys())
        elif "DELIVERY_PROJECTS" in self.env:
            # The delivery fixture reports the work it holds only for the
            # projects it lists: while it lists none there is no project work
            # to snapshot for a subscription that names no project.
            return [], {}
        else:
            keys = ["local"]
            names["local"] = "local"
        snapshots: List[Dict[str, Any]] = []
        for key in keys:
            params_key = key if project is not None or names.keys() - {"local"} else ""
            snapshot = self._event_snapshot(key, params_key, names.get(key, key))
            if snapshot is not None:
                snapshots.append(snapshot)
        return snapshots, names

    def _write_event_frame(
        self, connection: socket.socket, payload: Dict[str, Any]
    ) -> None:
        data = _json_bytes(payload) + b"\n"
        connection.sendall(("%X\r\n" % len(data)).encode("ascii") + data + b"\r\n")

    def push_event(self, event: str, **fields: Any) -> None:
        """Deliver one work-event frame to every open subscription."""
        frame = _work_event_frame(self.api_version, event, **fields)
        with self._lock:
            connections = list(self._event_connections)
        with self._event_write_lock:
            for connection in connections:
                try:
                    self._write_event_frame(connection, frame)
                except OSError:
                    pass

    def _event_stream(self, connection: socket.socket, target: str) -> None:
        query = parse_qs(urlsplit(target).query)
        project_values = query.get("project") or []
        project = project_values[0] if project_values and project_values[0] else None
        with self._lock:
            self._event_connections.add(connection)
            self.event_subscriptions.append(project)
        try:
            connection.settimeout(None)
            connection.sendall(_http_headers(200, "application/x-ndjson", None))
            with self._event_write_lock:
                self._write_event_frame(
                    connection,
                    {
                        "api_version": self.api_version,
                        "type": "subscribed",
                        "ok": True,
                        "project": project,
                    },
                )
            previous: Dict[str, Dict[str, Any]] = {}
            snapshots, _names = self._event_snapshots(project)
            for snapshot in snapshots:
                frame = _work_event_frame(
                    self.api_version, "snapshot", **dict(snapshot)
                )
                with self._event_write_lock:
                    self._write_event_frame(connection, frame)
                previous[snapshot["project"]] = {
                    "tasks": snapshot.get("tasks") or [],
                    "stage": snapshot.get("stage") or "",
                    "release_stage": snapshot.get("release_stage") or "",
                    "releases": snapshot.get("releases") or [],
                    "release": snapshot.get("release") or "",
                }
            while not self._stop.is_set():
                time.sleep(0.05)
                current, _names = self._event_snapshots(project)
                for snapshot in current:
                    key = snapshot["project"]
                    if key not in previous:
                        frame = _work_event_frame(
                            self.api_version, "snapshot", **dict(snapshot)
                        )
                        with self._event_write_lock:
                            self._write_event_frame(connection, frame)
                        previous[key] = {
                            "tasks": snapshot.get("tasks") or [],
                            "stage": snapshot.get("stage") or "",
                            "release_stage": snapshot.get("release_stage") or "",
                            "releases": snapshot.get("releases") or [],
                            "release": snapshot.get("release") or "",
                        }
                        continue
                    old = previous[key]
                    tasks = snapshot.get("tasks") or []
                    status = snapshot.get("stage") or ""
                    release_stage = snapshot.get("release_stage") or ""
                    releases = snapshot.get("releases") or []
                    before: Dict[str, Any] = {}
                    for entry in old.get("tasks") or []:
                        if isinstance(entry, dict):
                            identity = str(
                                entry.get("id")
                                or entry.get("task_id")
                                or entry.get("title")
                                or entry.get("name")
                                or ""
                            )
                            before[identity] = entry
                    for entry in tasks:
                        if not isinstance(entry, dict):
                            continue
                        identity = str(
                            entry.get("id")
                            or entry.get("task_id")
                            or entry.get("title")
                            or entry.get("name")
                            or ""
                        )
                        if before.get(identity) == entry:
                            continue
                        status = str(
                            entry.get("status") or entry.get("state") or ""
                        )
                        title = str(entry.get("title") or "")
                        task_stage = str(entry.get("task_stage") or "")
                        with self._event_write_lock:
                            self._write_event_frame(
                                connection,
                                _work_event_frame(
                                    self.api_version,
                                    "progress",
                                    project=key,
                                    release=str(
                                        snapshot.get("release")
                                        or entry.get("release")
                                        or old.get("release")
                                        or ""
                                    ),
                                    task=identity,
                                    stage=status,
                                    task_stage=task_stage,
                                    work="task",
                                    id=identity,
                                    title=title,
                                    # The project's tasks as they are now, so a
                                    # report that moves the work on leaves no
                                    # task the project no longer reports.
                                    tasks=tasks,
                                    activity="task %s" % status,
                                    final=status.lower()
                                    in ("done", "failed", "cancelled"),
                                    text="%s: %s" % (title or identity, status),
                                ),
                            )
                    if release_stage != old.get("release_stage"):
                        release = releases[0] if releases else {}
                        release_id = str(
                            snapshot.get("release")
                            or old.get("release")
                            or (release.get("id") if isinstance(release, dict) else "")
                            or ""
                        )
                        with self._event_write_lock:
                            self._write_event_frame(
                                connection,
                                _work_event_frame(
                                    self.api_version,
                                    "progress",
                                    project=key,
                                    release=release_id,
                                    task="",
                                    stage=status,
                                    release_stage=release_stage,
                                    work="release",
                                    id=release_id,
                                    title=str(
                                        release.get("title")
                                        if isinstance(release, dict)
                                        else ""
                                    ),
                                    activity=(
                                        "release stage %s" % release_stage
                                        if release_stage
                                        else ""
                                    ),
                                    final=False,
                                    text=str(release_stage),
                                ),
                            )
                    previous[key] = {
                        "tasks": tasks,
                        "stage": status,
                        "release_stage": release_stage,
                        "releases": releases,
                        "release": snapshot.get("release") or "",
                    }
        except (OSError, socket.timeout):
            pass
        finally:
            with self._lock:
                self._event_connections.discard(connection)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                raw, _address = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(raw,), daemon=True).start()

    def _handle(self, connection: socket.socket) -> None:
        try:
            connection.settimeout(10.0)
            head = bytearray()
            while b"\r\n\r\n" not in head:
                chunk = connection.recv(65536)
                if not chunk:
                    return
                head.extend(chunk)
                if len(head) > 65536:
                    return
            raw_head, _sep, rest = bytes(head).partition(b"\r\n\r\n")
            lines = raw_head.decode("iso-8859-1").split("\r\n")
            method, target, _protocol = lines[0].split(" ", 2)
            headers: Dict[str, str] = {}
            for line in lines[1:]:
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                headers[key.strip().lower()] = value.strip()
            length = int(headers.get("content-length", "0") or "0")
            body = bytearray(rest)
            while len(body) < length:
                chunk = connection.recv(65536)
                if not chunk:
                    break
                body.extend(chunk)
            raw_body = bytes(body[:length]) if length else b""
            payload: Any = None
            if raw_body:
                try:
                    payload = json.loads(raw_body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    payload = None
            self._dispatch(connection, method, target, payload or {})
        except (OSError, ValueError, TimeoutError):
            pass
        finally:
            try:
                connection.close()
            except OSError:
                pass

    def _dispatch(
        self,
        connection: socket.socket,
        method: str,
        target: str,
        payload: Dict[str, Any],
    ) -> None:
        path = target.split("?", 1)[0]
        if path == "/v1/events":
            self._event_stream(connection, target)
            return
        if path == "/v1/handshake":
            _send_json(
                connection,
                200,
                {
                    "api_version": self.api_version,
                    "type": "daemon",
                    "ok": True,
                    "instance": _home_instance(self.home),
                },
            )
            return
        match = re.match(r"^/v1/requests/([^/]+)/input$", path)
        if match:
            request_id = unquote(match.group(1))
            self._deliver_input(connection, request_id, payload)
            return
        if path.startswith("/v1/operations/"):
            name = unquote(path[len("/v1/operations/"):])
            params = payload.get("params")
            if not isinstance(params, dict):
                params = {}
            request_id = str(payload.get("request_id") or "")
            context = payload.get("context")
            answerable = bool(
                isinstance(context, dict)
                and isinstance(context.get("stdin"), dict)
                and context["stdin"].get("answerable")
            )
            request = _Request(
                name,
                request_id,
                params,
                answerable=answerable or isinstance(context, dict),
                env=self.env,
                api_version=self.api_version,
            )
            streamed = isinstance(context, dict)
            request.reply = _Reply(connection, streamed=streamed)
            with self._lock:
                self._active[request_id] = request
                self.requests.append(
                    {"operation": name, "params": dict(params), "request_id": request_id}
                )
            try:
                if name == "interrupt":
                    self._interrupt(request)
                    return
                handled = False
                try:
                    if self.handler is not None:
                        handled = bool(self.handler(request))
                    if not handled:
                        handled = bool(_env_handler(request))
                    if not handled:
                        _stub_handler(request)
                except Exception as exc:
                    if not getattr(request.reply, "started", False) or not any(
                        getattr(request.reply, "frame_bytes", b"")
                    ):
                        request.error("internal_error", str(exc))
            finally:
                with self._lock:
                    self._active.pop(request_id, None)
                    request.active = False
                try:
                    request.reply.finish()
                except OSError:
                    pass
            return
        _send_json(
            connection,
            404,
            {
                "api_version": self.api_version,
                "type": "error",
                "ok": False,
                "error": {"code": "unsupported_operation", "message": "not found"},
            },
        )

    def _deliver_input(
        self, connection: socket.socket, request_id: str, payload: Dict[str, Any]
    ) -> None:
        kind = payload.get("type")
        if kind == "stdin_eof":
            with self._lock:
                self.input_ends.append(request_id)
        with self._lock:
            request = self._active.get(request_id)
        if request is None:
            _send_json(
                connection,
                200,
                {
                    "api_version": self.api_version,
                    "type": "error",
                    "ok": False,
                    "error": {
                        "code": "operation_failed",
                        "message": "no running request %s" % request_id,
                    },
                },
            )
            return
        kind = payload.get("type")
        if kind == "stdin":
            request.inputs.put(str(payload.get("data") or ""))
        elif kind == "stdin_eof":
            request.inputs.put("\x00EOF\x00")
        else:
            _send_json(
                connection,
                200,
                {
                    "api_version": self.api_version,
                    "type": "error",
                    "ok": False,
                    "error": {
                        "code": "malformed_request",
                        "message": "unknown input frame",
                    },
                },
            )
            return
        _send_json(
            connection,
            200,
            {
                "api_version": self.api_version,
                "type": "input",
                "ok": True,
                "text": "input accepted",
                "error": "",
            },
        )

    def _interrupt(self, request: _Request) -> None:
        target_id = str(request.params.get("request_id") or "")
        with self._lock:
            target = self._active.get(target_id)
        if target is None:
            request.result(
                {
                    "ok": True,
                    "request_id": target_id,
                    "interrupted": False,
                    "reason": "unknown",
                    "operation": "",
                    "project": None,
                }
            )
            return
        target.interrupted.set()
        target.inputs.put("\x00EOF\x00")
        failure: Optional[BaseException] = None
        for callback in list(target.on_interrupt):
            try:
                callback()
            except BaseException as exc:
                failure = exc
                with self._lock:
                    self.interrupt_failures.append(exc)
                break
        if failure is not None:
            request.error(
                "internal_error",
                "the interrupt hook failed: %s" % failure,
            )
            return
        request.result(
            {
                "ok": True,
                "request_id": target_id,
                "interrupted": True,
                "reason": "interrupted",
                "operation": target.name,
                "project": target.params.get("project"),
            }
        )


def response_handler(responses: Dict[str, Any]) -> Any:
    """A handler answering operations from one fixed response per operation."""

    def handler(request: _Request) -> bool:
        spec = responses.get(request.name)
        if spec is None:
            spec = responses.get("*")
        if spec is None:
            return False
        if isinstance(spec, dict) and "__error__" in spec:
            code, message = spec["__error__"]
            request.error(str(code), str(message))
            return True
        if isinstance(spec, dict):
            request.result(dict(spec))
            return True
        if callable(spec):
            spec(request)
            return True
        return False

    return handler


def close_session(session: Any, timeout: float = 5.0) -> None:
    """End a session a test opened so no request or read outlives the test."""
    session.stopped = True
    runner = getattr(session, "worker", None)
    if runner is not None and runner.running():
        try:
            runner.interrupt()
        except Exception:
            pass
    try:
        session.end_requests(timeout=timeout)
    except Exception:
        pass
    try:
        session.join_state_reader()
    except Exception:
        pass
    threads = [
        getattr(session, "worker_thread", None),
        getattr(runner, "thread", None),
    ]
    for thread in threads:
        if (
            thread is not None
            and thread is not threading.current_thread()
            and thread.is_alive()
        ):
            thread.join(timeout)


def start_daemon(
    testcase: Any,
    home: Path,
    handler: Optional[Any] = None,
    env: Optional[Dict[str, str]] = None,
) -> DaemonServer:
    """Start a stand-in daemon and point the SDK's engine home at it."""
    engine_home = Path(home)
    previous_home = os.environ.get("FORGEL_HOME")
    server = DaemonServer(engine_home, handler=handler, env=env)
    testcase.addCleanup(server.close)

    def restore_home() -> None:
        if previous_home is None:
            os.environ.pop("FORGEL_HOME", None)
        else:
            os.environ["FORGEL_HOME"] = previous_home

    testcase.addCleanup(restore_home)
    os.environ["FORGEL_HOME"] = str(server.home)
    return server
