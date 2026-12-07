"""Resolve the client's active project when a session starts.

The project of a session is decided once, when the session opens, from what the
engine reports and in a fixed order, so exactly one project is chosen rather
than whichever source answers first:

1. the project of the startup folder — the project whose attached repository
   contains that folder, at the repository root or anywhere below it, which is
   the answer the engine reports for that folder. A place the client was never
   used in resolves the same way as one it was used in, and a project selected
   earlier never decides it;
2. the project the engine is currently working on.

A source that names no project is passed over. A source that cannot be asked at
all is reported instead of being guessed, so the session can say plainly that
the project could not be determined.
"""

from __future__ import annotations

import os
from typing import Any, NamedTuple, Optional

from .engine import Engine, EngineError

# How the session's project was determined. ``SELECTION`` is the owner's own
# switch during the session, which only that session keeps.
SELECTION = "selection"
FOLDER = "folder"
ENGINE = "engine"
UNKNOWN = "unknown"

# The fields of the project object an engine answer may use to name it.
PROJECT_FIELDS = ("id", "key", "name")


class Resolution(NamedTuple):
    """The project of one session, how it was found and what could not be asked."""

    project: Optional[str]
    origin: str
    # The startup folder could not be consulted: reported instead of presenting
    # the project as folder-derived.
    folder_failure: Optional[str] = None
    # The project the engine is working on could not be established: reported
    # instead of presenting a guessed project.
    engine_failure: Optional[str] = None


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


def resolve(engine: Engine, place: str) -> Resolution:
    """The project of the session that starts in ``place``.

    The engine is asked which project owns the startup folder first, so a
    project taken from the folder wins over a project inherited from the
    engine. Its answer depends only on the repositories attached to projects,
    never on a project selected earlier. A startup folder that cannot be
    consulted is reported and the engine's own project is used instead of
    presenting that result as folder-derived.
    """
    failure: Optional[str] = None
    try:
        answer = engine.run(["project-for", os.path.abspath(place)])
    except EngineError as exc:
        # The folder cannot be related to an attached repository; the engine's
        # own project is still asked for, and this is reported.
        failure = exc.message
    else:
        found = project_key(answer)
        if found:
            return Resolution(found, FOLDER)
    try:
        answer = engine.run(["active"])
    except EngineError as exc:
        return Resolution(None, UNKNOWN, failure, exc.message)
    found = project_key(answer)
    if found:
        return Resolution(found, ENGINE, failure)
    return Resolution(None, UNKNOWN, failure)
