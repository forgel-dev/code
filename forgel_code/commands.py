"""Translate a client intent into one daemon API operation and its parameters.

The one-shot commands and the interactive session share this table, so the two
surfaces can never ask the daemon for different things. No client operation is
built as an engine command line: each intent names one documented operation of
the daemon's published API and the parameters the client library sends for it.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

# Operations that take the active project's key. The names are the daemon API's
# own operations. The operations that act on the installation rather than on a
# project — ``resume``, ``pause``, ``history``, ``projects`` — take no project
# key, so the client never sends one there.
PROJECT_SCOPED = frozenset(
    [
        "say",
        "status",
        "tasks",
        "task",
        "plan",
        "session",
        "answer",
    ]
)

# The task action names the daemon's ``task`` operation takes for a client
# intent.
TASK_ACTIONS = {"accept": "accept", "rework": "reject", "retry": "retry"}

# The daemon commands the client forwards as the owner enters them after a
# slash, in alphabetical order so the order is stable between keystrokes. Each
# one reaches the daemon through its documented ``command`` operation with the
# project key only for the commands that declare it, so a command picked out of
# a list and the same command typed by hand reach the daemon alike. The
# free-text entry point is not here: a message is free text already.
FORWARDED = ("pause", "plan", "resume", "status", "task", "tasks", "use")


def _scoped(command: str, argv: List[str], project: Optional[str]) -> List[str]:
    if command in PROJECT_SCOPED and project:
        return argv + ["--project", project]
    return argv


def _with_project(params: Dict[str, Any], project: Optional[str]) -> Dict[str, Any]:
    if project:
        params["project"] = project
    return params


def request(
    command: str,
    project: Optional[str] = None,
    text: Optional[str] = None,
    task_id: Optional[str] = None,
    notes: Optional[str] = None,
    goal: Optional[str] = None,
    key: Optional[str] = None,
    question: Optional[str] = None,
    options: Optional[List[str]] = None,
) -> Tuple[str, Dict[str, Any]]:
    """The daemon operation and parameters for one client intent.

    Raises ``ValueError`` when the intent is missing something the daemon needs.
    """
    if command == "say":
        return "say", _with_project({"text": text or ""}, project)
    if command == "answer":
        params: Dict[str, Any] = {"question_id": str(question or "")}
        picked = [str(option) for option in options or [] if str(option)]
        if picked:
            params["options"] = picked
        answer_text = (text or "").strip()
        if answer_text:
            params["text"] = answer_text
        return "answer", _with_project(params, project)
    if command == "task":
        # The daemon reads tasks through its list operation; the client picks
        # the requested one out of that structured answer.
        return "tasks", _with_project({}, project)
    if command in ("accept", "retry"):
        params = {
            "action": TASK_ACTIONS[command],
            "task_id": str(task_id),
        }
        return "task", _with_project(params, project)
    if command == "rework":
        remarks = (notes or "").strip()
        if not remarks:
            raise ValueError("rework needs remarks")
        params = {
            "action": "reject",
            "task_id": str(task_id),
            "notes": remarks,
        }
        return "task", _with_project(params, project)
    if command == "plan":
        params = {}
        target = (goal or "").strip()
        if target:
            params["goal"] = target
        return "plan", _with_project(params, project)
    if command == "use":
        return "use", {"project": str(key)}
    return command, _with_project({}, project)


def forward(name: str, project: Optional[str] = None) -> List[str]:
    """The daemon command argument list for one of its own commands.

    Only the commands of :data:`FORWARDED` are forwarded this way, so no
    command the client does not carry out for the owner is ever invented.
    """
    if name not in FORWARDED:
        raise ValueError("the client does not forward %s" % name)
    return _scoped(name, [name], project)


def listing_entries(payload: Any) -> List[Any]:
    """The top-level entries of a daemon listing answer."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for name in ("tasks", "items", "result"):
            value = payload.get(name)
            if isinstance(value, list):
                return value
    return []
