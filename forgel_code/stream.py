"""Read one engine request as it happens, instead of only when it ends.

The client's channel is the engine's standard output. That output is read as it
arrives: every JSON object the engine prints is one event, and the object that
closes the request is the answer. An event that carries output text appends it
to the answer while the answer is still being produced.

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
from .project import project_names
from .render import render_human
from .screen import ACTION_DONE, ACTION_FAILED, ACTION_STARTED

# What one event of the stream is.
TEXT = "text"
ACTION = "action"
PROPOSAL = "proposal"
QUESTION = "question"

# The kinds a text event names itself with.
TEXT_KINDS = frozenset(["text", "delta", "reply", "chunk", "token", "message", "output"])

# The fields an event may use for the text it carries.
TEXT_FIELDS = ("delta", "chunk", "content", "text", "reply")

# The kinds an action event names itself with.
ACTION_KINDS = frozenset(
    [
        "tool",
        "tool_call",
        "tool_use",
        "tool_result",
        "tool_output",
        "action",
        "step",
        "call",
    ]
)

# The fields an action event may use for the action, its target, its state,
# the reason it gives and the identifier that ties a start to its outcome.
ACTION_NAME_FIELDS = ("tool", "tool_name", "action", "name", "operation")
ACTION_TARGET_FIELDS = (
    "target",
    "path",
    "file",
    "input",
    "argument",
    "arguments",
    "subject",
)
ACTION_STATE_FIELDS = ("state", "status", "phase", "outcome")
ACTION_REASON_FIELDS = ("reason", "error", "message", "detail", "explanation")
ACTION_ID_FIELDS = ("id", "call_id", "tool_call_id", "action_id", "step_id")

# The kinds a proposal event names itself with: the agent proposes changes to
# files and waits for the owner's answer before any of them is applied.
PROPOSAL_KINDS = frozenset(
    ["proposal", "file_changes", "file-changes", "changes", "patch", "diff"]
)

# The fields a proposal event may use for its identifier and for its files.
PROPOSAL_ID_FIELDS = (
    "id",
    "proposal_id",
    "call_id",
    "tool_call_id",
    "action_id",
    "step_id",
)
PROPOSAL_FILE_FIELDS = ("files", "changes", "edits", "patch", "diff")

# The fields of one file of a proposal: the file it concerns, the lines it adds
# and removes, a unified diff of them, and the reason they are unavailable.
FILE_NAME_FIELDS = ("file", "path", "name", "filename", "target")
FILE_ADDED_FIELDS = ("added", "additions", "add", "insertions")
FILE_REMOVED_FIELDS = ("removed", "deletions", "delete", "removals")
FILE_DIFF_FIELDS = ("diff", "patch", "unified", "hunks")
FILE_REASON_FIELDS = ("reason", "error", "message", "detail", "explanation")

# The marker a line of a proposal carries when it is added or removed.
ADDED_MARKER = "+"
REMOVED_MARKER = "-"

# The kinds a question event names itself with: the agent needs a decision from
# the owner and waits for the answer before it continues.
QUESTION_KINDS = frozenset(["question", "ask", "questions", "input_request", "elicit"])

# The fields a question event may carry a whole question's own report under,
# and a set of questions asked together.
QUESTION_OWN_FIELDS = ("question", "ask", "prompt")
QUESTION_LIST_FIELDS = ("questions", "asks", "items")

# The fields a question event may use for its identifier, its own text, its
# ready-made options, whether it accepts several answers, and its state.
QUESTION_ID_FIELDS = (
    "id",
    "question_id",
    "call_id",
    "tool_call_id",
    "action_id",
    "step_id",
)
QUESTION_TEXT_FIELDS = ("question", "prompt", "ask", "text", "message", "title")
QUESTION_OPTION_FIELDS = ("options", "choices", "answers", "variants")
QUESTION_MULTIPLE_FIELDS = ("multiple", "multi", "multi_select", "multiselect", "several")
QUESTION_STATE_FIELDS = ("state", "status", "phase", "outcome")

# The fields of one ready-made option: the answer it stands for, the label the
# owner reads and the short description that explains it.
OPTION_ID_FIELDS = ("id", "key", "value")
OPTION_LABEL_FIELDS = ("label", "title", "name", "text", "option", "value")
OPTION_DESCRIPTION_FIELDS = ("description", "detail", "hint", "help", "note")

# The states a question reports. Only a question that is still pending is shown;
# an answered or a withdrawn one is no longer the owner's to answer.
QUESTION_PENDING = "pending"
QUESTION_ANSWERED = "answered"
QUESTION_WITHDRAWN = "withdrawn"
PENDING_STATES = frozenset(["", "pending", "ask", "asked", "open", "waiting"])
ANSWERED_STATES = frozenset(
    ["answered", "answer", "taken", "accepted", "resolved", "done", "completed"]
)
WITHDRAWN_STATES = frozenset(
    [
        "withdrawn",
        "withdraw",
        "cancel",
        "cancelled",
        "canceled",
        "closed",
        "dropped",
        "abandoned",
        "expired",
        "gone",
    ]
)

# The values a question uses to say that several answers are accepted at once.
MULTIPLE_VALUES = frozenset(
    ["1", "true", "yes", "y", "on", "multiple", "multi", "many", "several"]
)

# The states an action reports: a started one is shown as it begins, a failing
# one with its reason, and any other state it names is its final outcome.
STARTED_STATES = frozenset(
    [
        "start",
        "started",
        "starting",
        "run",
        "running",
        "in_progress",
        "in-progress",
        "pending",
        "calling",
    ]
)
FAILED_STATES = frozenset(
    [
        "fail",
        "failed",
        "failure",
        "error",
        "errored",
        "refused",
        "refuse",
        "rejected",
        "denied",
        "blocked",
        "timeout",
        "timed_out",
    ]
)

# How long a killed engine may take to end before it is killed outright.
KILL_GRACE = 0.5

# How long one read waits before the loop looks at the clock again.
READ_SLICE = 0.2


class Event:
    """One thing the engine reported while it worked."""

    __slots__ = ("kind", "data", "projects")

    def __init__(
        self, kind: str, data: Dict[str, Any], projects: Sequence[str] = ()
    ) -> None:
        self.kind = kind
        self.data = data
        # The names the message gives the project it belongs to; empty when it
        # names no project at all.
        self.projects = tuple(projects)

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


def _file_lines(value: Any) -> Optional[List[str]]:
    """The lines one field of a file carries, or ``None`` when it carries none."""
    if isinstance(value, str):
        return value.split("\n")
    if isinstance(value, (list, tuple)):
        return [_text_of(item) for item in value]
    return None


def _diff_rows(text: str) -> List[List[str]]:
    """The added and removed lines of a unified diff, in the order written.

    The content of a line is kept exactly as it stands after its marker, so the
    session shows the agent's own lines and never rewrites them.
    """
    rows: List[List[str]] = []
    for line in text.split("\n"):
        if line.startswith("+++") or line.startswith("---") or line.startswith("@@"):
            continue
        marker = line[:1]
        if marker == ADDED_MARKER:
            rows.append([ADDED_MARKER, line[1:]])
        elif marker == REMOVED_MARKER:
            rows.append([REMOVED_MARKER, line[1:]])
    return rows


def _proposal_file(entry: Any) -> Dict[str, Any]:
    """One file of a proposal, as the session shows it.

    ``rows`` keeps the added and removed lines in the order the agent gave
    them. ``missing`` is present only when the entry names no lines the session
    can display, so an incomplete diff is never presented as a complete one.
    """
    if isinstance(entry, str):
        return {"name": entry, "rows": [], "missing": ""}
    if not isinstance(entry, dict):
        return {"name": "", "rows": [], "missing": ""}
    name = _first(entry, FILE_NAME_FIELDS)
    file_data: Dict[str, Any] = {
        "name": _text_of(name) if name is not None else "",
        "rows": [],
    }
    added = _file_lines(_first(entry, FILE_ADDED_FIELDS))
    removed = _file_lines(_first(entry, FILE_REMOVED_FIELDS))
    if added is not None or removed is not None:
        file_data["rows"] = [[ADDED_MARKER, line] for line in added or []]
        file_data["rows"].extend([REMOVED_MARKER, line] for line in removed or [])
        return file_data
    diff = _first(entry, FILE_DIFF_FIELDS)
    if isinstance(diff, (list, tuple)):
        diff = "\n".join(_text_of(item) for item in diff)
    if isinstance(diff, str):
        rows = _diff_rows(diff)
        if rows or not diff.strip():
            file_data["rows"] = rows
            return file_data
    # The entry names no lines that can be read: the session keeps the file and
    # states that its part of the proposal could not be shown.
    reason = _first(entry, FILE_REASON_FIELDS)
    file_data["missing"] = _text_of(reason) if reason is not None else ""
    return file_data


def _proposal_files(entries: Any) -> List[Dict[str, Any]]:
    """The files one proposal carries, in the order the agent presented them."""
    if isinstance(entries, str):
        # One change given as its own diff, without a name of its own.
        entries = [{"diff": entries}]
    if isinstance(entries, dict):
        items: List[Any] = []
        for name, value in entries.items():
            if isinstance(value, dict):
                item = dict(value)
                item.setdefault("file", name)
            else:
                item = {"file": name, "diff": value}
            items.append(item)
        entries = items
    if not isinstance(entries, (list, tuple)):
        return []
    return [_proposal_file(entry) for entry in entries]


def _proposal_event(payload: Dict[str, Any]) -> Optional[Event]:
    """One proposal of file changes the agent is waiting to hear about."""
    files = _proposal_files(_first(payload, PROPOSAL_FILE_FIELDS))
    if not files:
        # A proposal that names no file changes shows no diff and asks nothing.
        return None
    identifier = _first(payload, PROPOSAL_ID_FIELDS)
    return Event(
        PROPOSAL,
        {
            "id": _text_of(identifier) if identifier is not None else "",
            "files": files,
        },
    )


def _question_state(payload: Dict[str, Any]) -> str:
    """Whether the question still waits for the owner, or is over."""
    raw = _first(payload, QUESTION_STATE_FIELDS)
    state = str(raw).strip().lower() if raw is not None else ""
    if state in ANSWERED_STATES:
        return QUESTION_ANSWERED
    if state in WITHDRAWN_STATES:
        return QUESTION_WITHDRAWN
    return QUESTION_PENDING


def _question_multiple(payload: Dict[str, Any]) -> bool:
    """Whether the question accepts several answers at once."""
    value = _first(payload, QUESTION_MULTIPLE_FIELDS)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in MULTIPLE_VALUES
    return False


def _question_option(entry: Any) -> Optional[Dict[str, str]]:
    """One ready-made option: the answer it stands for, its label and a hint."""
    if isinstance(entry, str):
        label = entry.strip()
        return {"id": label, "label": label, "description": ""} if label else None
    if not isinstance(entry, dict):
        return None
    label = _text_of(_first(entry, OPTION_LABEL_FIELDS))
    identifier = _text_of(_first(entry, OPTION_ID_FIELDS))
    description = _text_of(_first(entry, OPTION_DESCRIPTION_FIELDS))
    # An option that names only one of its answer and its label carries both.
    label = label or identifier
    identifier = identifier or label
    if not label:
        return None
    return {"id": identifier, "label": label, "description": description}


def _question_options(entries: Any) -> List[Dict[str, str]]:
    """The ready-made options of one question, in the order given."""
    if isinstance(entries, (str, dict)):
        entries = [entries]
    if not isinstance(entries, (list, tuple)):
        return []
    options = [_question_option(entry) for entry in entries]
    return [option for option in options if option is not None]


def _question_own(payload: Dict[str, Any]) -> Dict[str, Any]:
    """The question's own report, when the event carries it as one object.

    A question event may carry the question itself in `question`, `ask` or
    `prompt` and its own fields inside it; the report around it still names
    what that question report does not.
    """
    for name in QUESTION_OWN_FIELDS:
        value = payload.get(name)
        if isinstance(value, dict):
            own = dict(value)
            for key, item in payload.items():
                if key not in QUESTION_OWN_FIELDS and key not in own:
                    own[key] = item
            return own
    return payload


def _question_data(payload: Dict[str, Any], state: str = "") -> Optional[Dict[str, Any]]:
    """One question as the session keeps it, or ``None`` when nothing asks."""
    state = state or _question_state(payload)
    identifier = _first(payload, QUESTION_ID_FIELDS)
    text = _text_of(_first(payload, QUESTION_TEXT_FIELDS))
    options = _question_options(_first(payload, QUESTION_OPTION_FIELDS))
    if state == QUESTION_PENDING and not text and not options:
        # Nothing asks the owner anything, so there is no question to show.
        return None
    return {
        "id": _text_of(identifier) if identifier is not None else "",
        "text": text,
        "options": options,
        "multiple": _question_multiple(payload),
        "state": state,
        # The project the question belongs to, so the answer given to it reaches
        # the work that waits for it; empty when it names none.
        "project": (project_names(payload) or ("",))[0],
    }


def _question_set(entries: Any, state: str = "") -> List[Dict[str, Any]]:
    """The questions one event reports together, in the order it gives them."""
    if not isinstance(entries, (list, tuple)):
        return []
    questions = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        own = _question_own(entry)
        own_state = _question_state(own)
        if own_state == QUESTION_PENDING and state != QUESTION_PENDING:
            # A set that reports what became of the questions it asked applies
            # to every question that names no state of its own.
            own_state = state
        data = _question_data(own, own_state)
        if data is not None:
            questions.append(data)
    return questions


# The fields that make an object a question rather than any other report that
# carries an identifier and some text: its own asked words, or its ready-made
# answers.
QUESTION_MARKS = ("question", "prompt", "ask")


def _question_marked(payload: Dict[str, Any]) -> bool:
    """Whether an object of an engine answer reports a question at all."""
    for name in QUESTION_MARKS:
        value = payload.get(name)
        if isinstance(value, str) and value.strip():
            return True
    return bool(_question_options(_first(payload, QUESTION_OPTION_FIELDS)))


def questions_in(answer: Any) -> List[Dict[str, Any]]:
    """The pending questions one engine answer reports, wherever it carries them.

    The engine keeps the questions it waits for in the state it reports, so the
    client reads them from that state as well as from the events of a request.
    An object of the answer is a question when it carries either the words it
    asks or its ready-made answers together with its own state: nothing else an
    answer holds is taken for one.
    """
    found: List[Dict[str, Any]] = []
    seen = set()

    def keep(payload: Dict[str, Any]) -> bool:
        if not _question_marked(payload):
            return False
        data = _question_data(_question_own(payload))
        if data is None:
            return True
        if data.get("state") != QUESTION_PENDING:
            # An answered or a withdrawn question is not one the owner can
            # still decide, so it is not read from the state.
            return True
        identity = (data.get("id"), data.get("text"), tuple(
            option.get("id") for option in data.get("options") or []
        ))
        if identity not in seen:
            seen.add(identity)
            found.append(data)
        return True

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            if keep(value):
                return
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)

    walk(answer)
    return found


def _question_event(payload: Dict[str, Any]) -> Optional[Event]:
    """The question, or the questions, the agent puts to the owner."""
    asked = _question_set(
        _first(payload, QUESTION_LIST_FIELDS), _question_state(payload)
    )
    if asked:
        # Several questions asked together are shown as one list in the order
        # they were asked.
        return Event(QUESTION, {"questions": asked})
    data = _question_data(_question_own(payload))
    if data is None:
        return None
    return Event(QUESTION, data)


def classify(payload: Dict[str, Any]) -> Optional[Event]:
    """The event one JSON object of the stream is, if it is one."""
    if "ok" in payload:
        # The engine's own envelope closes the request; it is not an event.
        return None
    event = _event_of(payload)
    if event is not None:
        # The project the message belongs to travels with it, so the session
        # shows the messages of the project it is on and no other project's.
        event.projects = project_names(payload)
    return event


def _event_of(payload: Dict[str, Any]) -> Optional[Event]:
    kind = str(payload.get("kind") or payload.get("type") or "").lower()
    if kind in QUESTION_KINDS:
        return _question_event(payload)
    if kind in PROPOSAL_KINDS or (
        kind not in TEXT_KINDS
        and kind not in ACTION_KINDS
        and _first(payload, ACTION_NAME_FIELDS) is None
        and "files" in payload
    ):
        return _proposal_event(payload)
    if kind in ACTION_KINDS or (
        kind not in TEXT_KINDS and _first(payload, ACTION_NAME_FIELDS) is not None
    ):
        return _action_event(payload)
    if kind in TEXT_KINDS or any(field in payload for field in TEXT_FIELDS):
        text = _first(payload, TEXT_FIELDS)
        if text is None:
            return None
        return Event(TEXT, {"text": _text_of(text)})
    return None


def _action_outcome(payload: Dict[str, Any]) -> str:
    """How one action ended, from the state its event reports.

    A report that names no state at all is the action's one and only report, so
    it is shown as its final outcome; so is a state that names an end.
    """
    raw = _first(payload, ACTION_STATE_FIELDS)
    state = str(raw).strip().lower() if raw is not None else ""
    if state in STARTED_STATES:
        return ACTION_STARTED
    if state in FAILED_STATES:
        return ACTION_FAILED
    return ACTION_DONE


def _action_event(payload: Dict[str, Any]) -> Optional[Event]:
    """One report of an action the agent performed, as the session shows it."""
    data: Dict[str, Any] = {"outcome": _action_outcome(payload)}
    for field, names in (
        ("name", ACTION_NAME_FIELDS),
        ("target", ACTION_TARGET_FIELDS),
        ("reason", ACTION_REASON_FIELDS),
        ("id", ACTION_ID_FIELDS),
    ):
        value = _first(payload, names)
        if value is not None:
            data[field] = _text_of(value)
    if not any(data.get(field) for field in ("name", "target", "id")):
        # Nothing names the action, so there is no entry to show.
        return None
    return Event(ACTION, data)


class Runner:
    """One engine request read as a stream, with interruption."""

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
        # Whether a question this request asked is still waiting for the owner:
        # such a request is not over even after it printed its answer, because
        # the engine is still listening for the decision on its input.
        self.waiting_for_answer: Optional[Callable[[], bool]] = None

    # -- lifecycle ------------------------------------------------------

    def start(self) -> None:
        """Start the engine and begin reading what it prints."""
        if self.interrupted:
            # The owner interrupted the request before its engine process
            # existed: no work is started and the answer is reported as cut
            # short, exactly as one interrupted while it ran.
            self._report(Result(interrupted=True, returncode=1))
            return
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

    def waits_for_answer(self) -> bool:
        """Whether a question this request asked still waits for the owner."""
        if self.waiting_for_answer is None:
            return False
        try:
            return bool(self.waiting_for_answer())
        except Exception:  # pragma: no cover - a listener never holds a request
            return False

    def answer(self, payload: Dict[str, Any]) -> bool:
        """Deliver one answer on the input of the request that is waiting for it.

        The answer travels on that request's own input as one JSON object on one
        line. It is the owner's decision and nothing else: the client adds no
        field of its own. A request whose answer has already arrived may still be
        listening on its input, so the decision is written while the input is
        open and never withheld because the reading side settled; a write that
        cannot be delivered reports ``False``, so nothing is treated as taken.
        """
        process = self.process
        if process is None or process.stdin is None:
            return False
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with self.lock:
            try:
                process.stdin.write(line.encode("utf-8"))
                process.stdin.flush()
            except (AttributeError, OSError, ValueError):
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
        while True:
            if self.interrupted:
                break
            try:
                ready, _writable, _failed = select.select(
                    [descriptor], [], [], READ_SLICE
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
        if self.interrupted:
            # An interrupted request's engine is stopped at once instead of
            # being given the grace a finished one would get.
            self._kill()
        while True:
            try:
                returncode = process.wait(timeout=KILL_GRACE)
            except Exception:  # pragma: no cover - the engine ignored the end
                if not self.interrupted and self.waits_for_answer():
                    # The engine already printed its answer and is still
                    # listening for the owner's decision on a question it asked:
                    # that request is not over, so it is neither killed nor
                    # closed while its question waits.
                    continue
                self._kill()
                returncode = process.poll() or 1
            break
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
