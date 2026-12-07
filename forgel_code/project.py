"""Resolve the client's active project when a session starts.

The project of a session is decided once, when the session opens, from what the
engine already keeps and in a fixed order, so exactly one project is chosen
rather than whichever source answers first:

1. a project the owner selected explicitly;
2. the project of the working place the client starts in — the startup folder
   and every enclosing directory, the closest one first — which is how a folder
   inside a repository attached to a project names that project;
3. the project the engine is currently working on.

A source that names no project is passed over. A source that cannot be asked at
all is reported instead of being guessed, so the session can say plainly that
the project could not be determined.
"""

from __future__ import annotations

import os
from typing import Any, List, NamedTuple, Optional

from .engine import Engine, EngineError

# How the session's project was determined.
SELECTION = "selection"
FOLDER = "folder"
ENGINE = "engine"
UNKNOWN = "unknown"

# How many enclosing directories above the startup folder are asked about. The
# deepest place still reaches the filesystem root long before this, so the limit
# only keeps a pathological path from asking without end.
MAX_ENCLOSING_PLACES = 32

# The fields an engine answer may use to name the project it acted on: the
# top-level ``project`` field, either as the key itself or as the object the
# engine reports for it.
PROJECT_FIELDS = ("id", "key", "name")


class Resolution(NamedTuple):
    """The project of one session, how it was found and what could not be asked."""

    project: Optional[str]
    origin: str
    failure: Optional[str] = None


def places(place: str) -> List[str]:
    """The startup folder and its enclosing directories, the closest first.

    Every name is canonical, so one folder reached through several equivalent
    locations is asked about once. The list is the startup folder first, then
    its parent, and so on up to the filesystem root.
    """
    names: List[str] = []
    current = os.path.realpath(os.path.abspath(place))
    for _ in range(MAX_ENCLOSING_PLACES):
        names.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return names


def project_key(answer: Any) -> Optional[str]:
    """The project an engine answer names, or ``None`` when it names none."""
    if not isinstance(answer, dict):
        return None
    value = answer.get("project")
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        for field in PROJECT_FIELDS:
            candidate = value.get(field)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()
    return None


def resolve(
    engine: Engine, place: str, selected: Optional[str] = None
) -> Resolution:
    """The project of the session that starts in ``place``.

    ``selected`` is a project the owner selected explicitly; it wins over both
    automatic sources, so an owner's own choice is never overwritten. The folder
    is asked about before the engine, so a project taken from the startup folder
    wins over a project inherited from the engine.
    """
    if selected:
        return Resolution(selected, SELECTION)
    failure: Optional[str] = None
    for name in places(place):
        try:
            answer = engine.run(["session", "--session", name])
        except EngineError as exc:
            # The folder cannot be related to an attached repository; the
            # engine's own project is still asked for, and this is reported.
            failure = exc.message
            break
        found = project_key(answer)
        if found:
            return Resolution(found, FOLDER, failure)
    try:
        answer = engine.run(["session"])
    except EngineError as exc:
        return Resolution(None, UNKNOWN, failure or exc.message)
    found = project_key(answer)
    if found:
        return Resolution(found, ENGINE, failure)
    return Resolution(None, UNKNOWN, failure)


def remember_place(engine: Engine, place: str, key: str) -> bool:
    """Tell the engine which project this working place is on.

    A working place the owner put in a project names that project from then on,
    so the next session started there — or in a folder below it — finds it as
    the folder's project. The folder is recorded only for a project the engine
    accepted; a failure here leaves the selection the owner just made as it is.
    """
    try:
        engine.run(["use", key, "--session", os.path.realpath(place)])
    except EngineError:
        return False
    return True
