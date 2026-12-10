"""Translate a client intent into the engine's own argv.

The one-shot commands and the interactive session share this table, so the two
surfaces can never ask the engine for different things.
"""

from __future__ import annotations

from typing import Any, List, Optional

# Engine commands that operate on the active project and take its key as
# ``--project <key>``. The names are the engine's own, not the client's: a
# client intent such as ``accept`` reaches the engine as ``task accept`` and
# is scoped through the engine's ``task`` command. The engine has commands
# that act on the installation instead of on a project — ``resume``,
# ``pause``, ``history`` and ``projects`` — and it refuses a project key for
# them as a usage error, so the client never sends one there.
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

# The action positional the engine's ``task`` command takes for a client action.
TASK_ACTIONS = {"accept": "accept", "rework": "reject", "retry": "retry"}

# The engine's own commands the client forwards exactly as the engine names
# them, in alphabetical order so the order is stable between keystrokes. Each
# one is sent as ``forgel <command>`` with the project key only for the
# commands that declare it, so a command picked out of a list and the same
# command typed by hand reach the engine alike. The free-text entry point is
# not here: a message is free text already.
FORWARDED = ("pause", "plan", "resume", "status", "task", "tasks", "use")


def _scoped(command: str, argv: List[str], project: Optional[str]) -> List[str]:
    if command in PROJECT_SCOPED and project:
        return argv + ["--project", project]
    return argv


def build(
    command: str,
    project: Optional[str] = None,
    text: Optional[str] = None,
    task_id: Optional[str] = None,
    notes: Optional[str] = None,
    goal: Optional[str] = None,
    milestone: Optional[str] = None,
    key: Optional[str] = None,
    question: Optional[str] = None,
    options: Optional[List[str]] = None,
) -> List[str]:
    """The engine argv for one client intent.

    Raises ``ValueError`` when the intent is missing something the engine needs.
    """
    if command == "say":
        # The engine reserves its positional for the project key; the phrase
        # travels in --text so the two cannot consume each other.
        return _scoped("say", ["say", "--text", text or ""], project)
    if command == "answer":
        # One answer, on the engine's own record: the question it belongs to,
        # the options picked out of the ones it offered, and the owner's words.
        argv = ["answer"]
        if question:
            argv.extend(["--question", str(question)])
        for option in options or []:
            argv.extend(["--option", str(option)])
        answer_text = (text or "").strip()
        if answer_text:
            argv.extend(["--text", answer_text])
        return _scoped("answer", argv, project)
    if command == "task":
        # The engine reads tasks through its list command; the client picks the
        # requested one out of that machine-readable answer.
        return _scoped("tasks", ["tasks"], project)
    if command in ("accept", "retry"):
        return _scoped(
            "task",
            ["task", TASK_ACTIONS[command], "--task", str(task_id)],
            project,
        )
    if command == "rework":
        remarks = (notes or "").strip()
        if not remarks:
            raise ValueError("rework needs remarks")
        return _scoped(
            "task",
            ["task", "reject", "--task", str(task_id), "--notes", remarks],
            project,
        )
    if command == "plan":
        # The free text is the goal; the milestone is an explicit option.
        argv = ["plan"]
        if milestone:
            argv.append(milestone)
        target = (goal or "").strip()
        if target:
            argv.extend(["--goal", target])
        return _scoped("plan", argv, project)
    if command == "use":
        return ["use", str(key)]
    return _scoped(command, [command], project)


def forward(name: str, project: Optional[str] = None) -> List[str]:
    """The engine argv for one of its own commands, forwarded as it is named.

    Only the commands of :data:`FORWARDED` are forwarded this way, so no
    command the client does not carry out for the owner is ever invented.
    """
    if name not in FORWARDED:
        raise ValueError("the client does not forward %s" % name)
    return _scoped(name, [name], project)


def listing_entries(payload: Any) -> List[Any]:
    """The top-level entries of an engine listing answer."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for name in ("tasks", "items", "result"):
            value = payload.get(name)
            if isinstance(value, list):
                return value
    return []
