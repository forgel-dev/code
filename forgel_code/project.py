"""Resolve the client's active project when a session starts.

The project of a session is decided once, when the session opens, from what the
engine reports and in a fixed order, so exactly one project is chosen rather
than whichever source answers first:

1. the project of the working place the client starts in — the project that has
   attached the repository containing the startup folder, which is the answer
   the engine reports for that place. A place the client was never used in
   resolves the same way as one it was used in, and a project selected earlier
   never decides it;
2. the project the engine is currently working on.

A source that names no project is passed over. A source that cannot be asked at
all is reported instead of being guessed, so the session can say plainly that
the project could not be determined.
"""

from __future__ import annotations

import os
from typing import Any, List, NamedTuple, Optional

from .engine import Engine, EngineError

# How the session's project was determined. ``SELECTION`` is the owner's own
# switch during the session, which only that session keeps.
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
    # The working place could not be consulted: reported instead of presenting
    # the project as folder-derived.
    folder_failure: Optional[str] = None
    # The project the engine is working on could not be established: reported
    # instead of presenting a guessed project.
    engine_failure: Optional[str] = None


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


def readable(place: str) -> bool:
    """Whether the startup folder itself can be consulted at all."""
    try:
        return os.path.isdir(place) and os.access(place, os.R_OK | os.X_OK)
    except OSError:
        return False


def resolve(engine: Engine, place: str) -> Resolution:
    """The project of the session that starts in ``place``.

    The engine is asked about the working place first, so a project taken from
    the startup folder wins over a project inherited from the engine. Its answer
    is the project that owns the place, never a project selected earlier. A
    startup folder that cannot be consulted is reported and the engine's own
    project is used instead of presenting that result as folder-derived.
    """
    failure: Optional[str] = None
    if not readable(place):
        # The folder itself cannot be read; the engine's own project is still
        # asked for, and this is reported.
        failure = "the folder is not readable"
    else:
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
                return Resolution(found, FOLDER)
    try:
        answer = engine.run(["session"])
    except EngineError as exc:
        return Resolution(None, UNKNOWN, failure, exc.message)
    found = project_key(answer)
    if found:
        return Resolution(found, ENGINE, failure)
    return Resolution(None, UNKNOWN, failure)
