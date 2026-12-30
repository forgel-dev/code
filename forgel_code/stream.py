"""Read one daemon request as it happens, instead of only when it ends.

The client's channel is the daemon's published API through the client library.
A streamed operation delivers its output pieces and its terminal outcome as
they arrive: a piece carrying a structured progress record is one event of the
run, and the terminal structured result closes the request. An event that
carries output text appends it to the answer while the answer is still being
produced.

Nothing else is read: no event the daemon does not report is invented, the
model and the sandbox stay where they are, and a daemon that reports only the
terminal outcome still works, its answer simply arrives whole.
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any, Callable, Dict, List, Optional, Sequence

import sdk

from .daemon import Daemon
from .engine import EngineError
from .project import project_names
from .render import render_human
from .screen import ACTION_DONE, ACTION_FAILED, ACTION_STARTED

# What one event of the stream is.
TEXT = "text"
ACTION = "action"
PROPOSAL = "proposal"
QUESTION = "question"
WORK = "work"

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
ACTION_RESULT_FIELDS = ("detail", "result", "output", "summary")
ACTION_PROGRESS_FIELDS = (
    "progress",
    "detail",
    "message",
    "current",
    "percent",
    "elapsed",
)
ACTION_RETRY_FIELDS = (
    "retry_of",
    "retry",
    "retries",
    "repeats",
    "replaces",
    "previous_id",
    "previous",
    "original_id",
)
ACTION_ID_FIELDS = (
    "id",
    "call_id",
    "tool_call_id",
    "action_id",
    "step_id",
    "step",
)
ACTION_ACTOR_FIELDS = ("actor", "role", "agent", "worker", "by")
ACTION_STAGE_FIELDS = ("stage", "work_stage")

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

class Event:
    """One thing the daemon reported while it worked."""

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


class Result:
    """How one daemon request ended."""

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
    if "ok" in payload and not _carries_event(payload):
        # The engine's own envelope closes the request; it is not an event. A
        # step report carries its own success flag beside its action, so it is
        # still an event of the run.
        return None
    event = _event_of(payload)
    if event is not None:
        # The project the message belongs to travels with it, so the session
        # shows the messages of the project it is on and no other project's.
        event.projects = project_names(payload)
    return event


def _carries_event(payload: Dict[str, Any]) -> bool:
    """Whether an object with an ``ok`` field still names one event of the run."""
    kind = str(payload.get("kind") or payload.get("type") or "").lower()
    if kind in (
        QUESTION_KINDS
        | PROPOSAL_KINDS
        | ACTION_KINDS
        | TEXT_KINDS
    ):
        return True
    return _first(payload, ACTION_NAME_FIELDS) is not None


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
    if (
        kind not in TEXT_KINDS
        and kind not in PROPOSAL_KINDS
        and kind not in QUESTION_KINDS
        and not any(field in payload for field in TEXT_FIELDS)
        and "work" not in payload
        and _first(payload, ACTION_ID_FIELDS) is not None
        and any(
            field in payload
            for field in (
                "state",
                "status",
                "phase",
                "outcome",
                "ok",
                "result",
                "detail",
                "error",
                "reason",
                "progress",
                "elapsed",
            )
        )
    ):
        # A progress record that settles or advances an action already named
        # by its identifier is that action's later report.
        return _action_event(payload)
    if (
        kind not in TEXT_KINDS
        and str(payload.get("work") or "").strip().lower() in ("task", "release")
        and any(
            field in payload
            for field in ("stage", "task_stage", "release_stage", "activity", "final")
        )
    ):
        # A progress report of the work itself — a task's status or stage, a
        # release's stage — names the work it moves in its own fields.
        return Event(WORK, dict(payload))
    if kind in TEXT_KINDS or any(field in payload for field in TEXT_FIELDS):
        text = _first(payload, TEXT_FIELDS)
        if text is None:
            return None
        return Event(TEXT, {"text": _text_of(text)})
    return None


def _reason_text(value: Any) -> str:
    """A reported failure cause as readable text."""
    if isinstance(value, dict):
        for name in ("message", "reason", "detail", "error", "text"):
            found = value.get(name)
            if isinstance(found, str) and found.strip():
                return found.strip()
    return _text_of(value)


def _action_outcome(payload: Dict[str, Any]) -> str:
    """How one action ended, from the state its event reports.

    A report that names no state at all is the action's one and only report, so
    it is shown as its final outcome; so is a state that names an end. A report
    carrying an error object names a failed action even when its state says
    only that the step ended.
    """
    raw = _first(payload, ACTION_STATE_FIELDS)
    state = str(raw).strip().lower() if raw is not None else ""
    if state in STARTED_STATES:
        return ACTION_STARTED
    if state in FAILED_STATES:
        return ACTION_FAILED
    if payload.get("error") not in (None, "", {}, []):
        return ACTION_FAILED
    if not state and payload.get("ok") is False:
        # A report that failed its own success flag names no other state.
        return ACTION_FAILED
    return ACTION_DONE


def _action_event(payload: Dict[str, Any]) -> Optional[Event]:
    """One report of an action the agent performed, as the session shows it."""
    outcome = _action_outcome(payload)
    data: Dict[str, Any] = {"outcome": outcome}
    for field, names in (
        ("name", ACTION_NAME_FIELDS),
        ("target", ACTION_TARGET_FIELDS),
        ("id", ACTION_ID_FIELDS),
        ("actor", ACTION_ACTOR_FIELDS),
        ("stage", ACTION_STAGE_FIELDS),
    ):
        value = _first(payload, names)
        if value is not None:
            data[field] = _text_of(value)
    detail = _first(payload, ACTION_REASON_FIELDS)
    result = _first(payload, ACTION_RESULT_FIELDS)
    if outcome == ACTION_FAILED:
        reason = detail if detail is not None else result
        if reason is not None:
            data["reason"] = _reason_text(reason)
    elif outcome == ACTION_DONE:
        # A finished action carries what it produced, not a failure reason.
        if result is not None:
            data["result"] = _text_of(result)
    else:
        # What an action reports while it runs is its latest progress.
        progress = _first(payload, ACTION_PROGRESS_FIELDS)
        if progress is not None:
            data["progress"] = _text_of(progress)
    retry = _first(payload, ACTION_RETRY_FIELDS)
    if retry is not None and not isinstance(retry, bool):
        data["retry_of"] = _text_of(retry)
    if not any(data.get(field) for field in ("name", "target", "id")):
        # Nothing names the action, so there is no entry to show.
        return None
    return Event(ACTION, data)


class Runner:
    """One daemon request read as a stream, with interruption."""

    def __init__(
        self,
        daemon: Daemon,
        operation: str,
        params: Optional[Dict[str, Any]],
        on_event: Callable[[Event], None],
        on_finish: Callable[[Result], None],
    ) -> None:
        self.daemon = daemon
        self.operation = operation
        self.params = dict(params or {})
        self.on_event = on_event
        self.on_finish = on_finish
        self.stream: Optional[Any] = None
        # The request names itself before the daemon starts answering it, so a
        # stop asked for while the answer has not started arriving yet reaches
        # the request that is running instead of finding no request to stop.
        self.request_id: Optional[str] = os.urandom(16).hex()
        self.awaiting_input = False
        self.stderr: List[str] = []
        self.interrupted = False
        self.completed = False
        self.timed_out = False
        self.started = False
        self.finished = False
        self.input_ended = False
        self.streamed_text = False
        self.payload: Optional[Dict[str, Any]] = None
        self.lock = threading.Lock()
        self.thread: Optional[threading.Thread] = None
        self.waiting_for_answer: Optional[Callable[[], bool]] = None

    # -- lifecycle ------------------------------------------------------

    def start(self) -> None:
        """Start the daemon request and begin reading its stream."""
        with self.lock:
            if self.finished:
                return
            if self.interrupted:
                interrupted = True
            else:
                interrupted = False
                self.started = True
        if interrupted:
            self._report(Result(interrupted=True, returncode=1))
            return
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def join(self, timeout: Optional[float] = None) -> None:
        if self.thread is not None:
            self.thread.join(timeout)

    def running(self) -> bool:
        return self.started and not self.finished

    def interrupt(self) -> None:
        """Stop the answer that is arriving, keeping what was already shown.

        A request whose outcome has already arrived has completed: it is never
        reported as interrupted, however late the interrupt reaches it.
        """
        with self.lock:
            if self.finished or self.completed:
                return
            self.interrupted = True
            request_id = self.request_id
            stream = self.stream
        if request_id:
            try:
                self.daemon.interrupt(request_id)
            except Exception:  # pragma: no cover - the stream still closes
                pass
        if stream is not None:
            try:
                stream.close()
            except Exception:  # pragma: no cover - already closed
                pass
        self.end_input()

    def end_input(self) -> None:
        """State that no more answer input follows for this request."""
        with self.lock:
            if self.input_ended:
                return
            request_id = self.request_id
            if not request_id:
                return
            self.input_ended = True
        end = getattr(self.daemon, "end_answer_input", None)
        if not callable(end):
            return
        try:
            end(request_id)
        except Exception:  # pragma: no cover - the request may already be over
            pass

    def waits_for_answer(self) -> bool:
        """Whether a question this request asked still waits for the owner."""
        if self.waiting_for_answer is None:
            return False
        try:
            return bool(self.waiting_for_answer())
        except Exception:  # pragma: no cover - a listener never holds a request
            return False

    def answer(self, payload: Dict[str, Any]) -> bool:
        """Deliver one answer on the input of the request that is waiting for it."""
        request_id = self.request_id
        if not request_id:
            return False
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        try:
            self.daemon.answer_input(request_id, line)
        except Exception:  # a refusal leaves the decision undelivered
            return False
        if self.finished and not self.waits_for_answer():
            self.end_input()
        return True

    # -- reading --------------------------------------------------------

    def _piece(self, piece: Any) -> None:
        if piece.progress is not None:
            self._dispatch(dict(piece.progress))
            return
        if piece.channel == "stderr":
            if piece.text:
                self.stderr.append(piece.text)
            return
        if piece.text:
            self._dispatch({"kind": "text", "text": piece.text})

    def _read(self) -> None:
        stream: Optional[Any] = None
        payload: Optional[Dict[str, Any]] = None
        error_message = ""
        fields: Optional[Dict[str, Any]] = None
        interrupted = False
        try:
            stream = self.daemon.stream(
                self.operation, self.params, request_id=self.request_id
            )
            self.stream = stream
            if getattr(stream, "request_id", None):
                self.request_id = stream.request_id
            if self.interrupted:
                interrupted = True
            else:
                for item in stream:
                    if self.interrupted:
                        interrupted = True
                        break
                    if isinstance(item, sdk.OutputPiece):
                        self._piece(item)
                    elif isinstance(item, sdk.AnswerInputRequest):
                        self.awaiting_input = True
                        if item.request_id:
                            self.request_id = item.request_id
                    elif isinstance(item, sdk.OperationResult):
                        payload = item.to_dict()
                        with self.lock:
                            self.completed = True
                        break
                else:
                    if not self.interrupted:
                        mapped = self.daemon.failure(
                            "the request ended without a structured outcome",
                            {"code": "malformed_reply"},
                        )
                        error_message = mapped.message
                        fields = mapped.payload
                        payload = mapped.payload
        except sdk.OperationError as exc:
            if self.interrupted or isinstance(exc, sdk.OperationInterruptedError):
                interrupted = True
            else:
                mapped = self.daemon.operation_error(self.operation, exc)
                error_message = mapped.message
                fields = mapped.payload
                payload = mapped.payload
        except sdk.ConnectionFailure as exc:
            if self.interrupted:
                interrupted = True
            else:
                mapped = self.daemon.connection_error(exc)
                error_message = mapped.message
                fields = mapped.payload
                payload = mapped.payload
        except EngineError as exc:
            if self.interrupted:
                interrupted = True
            else:
                error_message = exc.message
                fields = exc.payload
                payload = exc.payload
        except Exception as exc:  # pragma: no cover - defensive boundary
            if self.interrupted:
                interrupted = True
            else:
                mapped = self.daemon.failure(
                    "the request failed: %s" % exc, {"code": "operation_error"}
                )
                error_message = mapped.message
                fields = mapped.payload
                payload = mapped.payload
        finally:
            if stream is not None:
                try:
                    stream.close()
                except Exception:  # pragma: no cover - already closed
                    pass
            with self.lock:
                completed = self.completed
                stopped = interrupted or self.interrupted
            if completed:
                # The outcome arrived before the interrupt: it completed.
                stopped = False
            self._settle(
                payload=payload,
                error_message=error_message,
                fields=fields,
                interrupted=stopped,
            )
            if not self.waits_for_answer():
                self.end_input()

    # -- ending ---------------------------------------------------------

    def _settle(
        self,
        *,
        payload: Optional[Dict[str, Any]],
        error_message: str,
        fields: Optional[Dict[str, Any]],
        interrupted: bool,
    ) -> None:
        if interrupted:
            self._report(Result(payload=payload, interrupted=True, returncode=1))
            return
        if error_message:
            self._report(
                Result(
                    payload=payload,
                    error=error_message,
                    returncode=1,
                    fields=fields,
                )
            )
            return
        if payload is None:
            mapped = self.daemon.failure(
                "the request ended without a structured outcome",
                {"code": "malformed_reply"},
            )
            self._report(
                Result(error=mapped.message, returncode=1, fields=mapped.payload)
            )
            return
        if payload.get("ok") is False:
            mapped = self.daemon.failure(
                str(payload.get("error") or "the daemon reported failure"), payload
            )
            self._report(
                Result(
                    payload=payload,
                    error=mapped.message,
                    returncode=1,
                    fields=payload,
                )
            )
            return
        self._report(
            Result(
                payload=payload,
                returncode=0,
                streamed=self.streamed_text,
            )
        )

    def _dispatch(self, payload: Dict[str, Any]) -> None:
        event = classify(payload)
        if event is None:
            return
        if event.kind == TEXT:
            self.streamed_text = True
        try:
            self.on_event(event)
        except Exception:  # pragma: no cover - a listener never stops the request
            pass

    def _report(self, result: Result) -> None:
        with self.lock:
            if self.finished:
                return
            self.finished = True
        try:
            self.on_finish(result)
        except Exception:  # pragma: no cover - a listener never breaks the session
            pass


def run(
    daemon: Daemon,
    operation: str,
    params: Optional[Dict[str, Any]],
    on_event: Callable[[Event], None],
    on_finish: Callable[[Result], None],
    background: bool = True,
) -> Runner:
    """Start one daemon request; the answer arrives event by event."""
    runner = Runner(daemon, operation, params, on_event, on_finish)
    if background:
        runner.start()
    return runner


