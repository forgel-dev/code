"""Resolve the client's active project when a session starts.

The active project comes from the startup folder alone: the project whose
attached repository contains that folder, at the repository root or anywhere
below it, which is the answer the daemon reports for that folder through its
published API. A place the client was never used in resolves the same way as one
it was used in, and a project selected earlier never decides it. The project the
daemon is working on is never the client's project, neither at start nor later.

Three outcomes are possible and they are kept apart: a project derived from the
folder, no project at all when no attached repository contains the folder, and a
project that could not be determined because the folder could not be consulted.
The last one is stated instead of being presented as no project being set.
"""

from __future__ import annotations

import os
from typing import Any, NamedTuple, Optional, Tuple

from .engine import EngineError

# How the session's project was determined. ``SELECTION`` is the owner's own
# switch during the session, which only that session keeps.
SELECTION = "selection"
FOLDER = "folder"
# No project is set: the startup folder belongs to no attached repository.
NONE = "none"
# The startup folder could not be consulted, so no project could be determined.
UNKNOWN = "unknown"

# The fields of the project object a daemon answer may use to name it.
PROJECT_FIELDS = ("id", "key", "name")


class Resolution(NamedTuple):
    """The project of one session, how it was found and what could not be asked."""

    project: Optional[str]
    origin: str
    # The startup folder could not be consulted: reported instead of presenting
    # the session as having no project.
    folder_failure: Optional[str] = None


def project_names(answer: Any) -> Tuple[str, ...]:
    """The names a daemon answer gives the project it names, key first.

    An answer may name the project as a string or as an object carrying a key
    and a name; both name the same project, so every name it gives is kept for
    comparing it with the project the session is on.
    """
    if not isinstance(answer, dict):
        return ()
    value = answer.get("project")
    if isinstance(value, str):
        return (value.strip(),) if value.strip() else ()
    if isinstance(value, dict):
        names = []
        for field in PROJECT_FIELDS:
            candidate = value.get(field)
            if isinstance(candidate, str) and candidate.strip():
                names.append(candidate.strip())
        return tuple(names)
    return ()


def project_key(answer: Any) -> Optional[str]:
    """The project a daemon answer names, or ``None`` when it names none."""
    names = project_names(answer)
    return names[0] if names else None


def resolve(daemon: Any, place: str) -> Resolution:
    """The project of the session that starts in ``place``.

    The daemon is asked which project owns the startup folder, and its answer
    depends only on the repositories attached to projects. A folder that no
    attached repository contains leaves the session with no project at all, and
    a folder that cannot be consulted leaves the project undetermined: neither
    is filled in from the project the daemon is working on.
    """
    try:
        answer = daemon.call("project-for", {"folder": os.path.abspath(place)})
    except EngineError as exc:
        return Resolution(None, UNKNOWN, exc.message)
    found = project_key(answer)
    if found:
        return Resolution(found, FOLDER)
    return Resolution(None, NONE)
