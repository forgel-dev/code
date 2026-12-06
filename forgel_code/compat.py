"""Confirm the engine before the client uses it.

The client declares one minimum supported engine version, asks the engine for
its own version once per invocation, and refuses to use an engine that is
missing, older than that minimum, or unable to confirm its version. The version
is read only from the report form the engine publishes, as recorded in
``docs/engine-contract.md``.
"""

from __future__ import annotations

import re
from typing import Any, Optional, Tuple

from . import MIN_ENGINE_VERSION
from .engine import Engine, EngineError

# The engine command that reports which version the engine runs.
CONFIRM_ARGUMENTS = ("version",)

# The exit codes ``Engine.run`` uses when the engine process could not be
# started at all, rather than answering with something the client cannot read.
NOT_STARTED_EXIT_CODES = frozenset([126, 127])

# One runnable line that installs the client together with the engine it needs.
# It names no version of its own: the installer it runs installs the published
# release the client repository names, whose source declares the version, so this
# line cannot point at a release other than the one that gets installed.
INSTALL_INSTRUCTION = (
    "curl -fsSL https://raw.githubusercontent.com/forgel-dev/code/main/install.sh"
    " | sh"
)


def numeric_version(version: Any) -> Optional[Tuple[int, ...]]:
    """The ordered version a permitted report carries, or ``None``.

    A permitted version is an optional leading marker followed by
    dot-separated numeric components; trailing zero components are dropped, so
    a version with fewer components equals the same version with them and a
    leading marker changes nothing. Any other text carries no usable version.
    """
    if not isinstance(version, str):
        return None
    text = version.strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    if not text:
        return None
    components = []
    for part in text.split("."):
        if not part or not part.isdigit() or not part.isascii():
            return None
        components.append(int(part))
    while len(components) > 1 and components[-1] == 0:
        components.pop()
    return tuple(components)


PRERELEASE = re.compile(
    r"^(?P<base>\d+(?:\.\d+)*)"
    r"(?:-(?P<kind>alpha|beta|rc)\.?(?P<num>\d+)"
    r"|(?P<pep>a|b|rc)(?P<pep_num>\d+))?$"
)
# The stage of a pre-release. A final release sorts above every pre-release
# with the same components; alpha sorts below beta, and beta below rc.
STAGES = {"alpha": 0, "a": 0, "beta": 1, "b": 1, "rc": 2}
FINAL_STAGE = 3


def version_key(value: Any) -> Optional[Tuple[int, ...]]:
    """An ordered key for a final or internal pre-release version.

    The engine may report an internal alpha while a release is being built.
    An alpha sorts below beta, beta below rc, and every pre-release below the
    final release with the same base version; the key also accepts the PEP 440
    form of the same pre-release.
    """

    if not isinstance(value, str):
        return None
    text = value.strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    match = PRERELEASE.match(text)
    if match is None:
        return None
    parts = [int(part) for part in match.group("base").split(".")]
    while len(parts) < 3:
        parts.append(0)
    kind = match.group("kind") or match.group("pep")
    number = match.group("num") or match.group("pep_num")
    if kind is None:
        return (parts[0], parts[1], parts[2], FINAL_STAGE, 0)
    return (parts[0], parts[1], parts[2], STAGES[kind], int(number or 0))


def reported_version(payload: Any) -> Optional[str]:
    """The version the engine reports about itself, if its answer carries one.

    Only the engine's own version report is read: one JSON object that is not a
    refusal and whose top-level ``version`` field holds a string. No other
    location is a permitted form.
    """
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return None
    value = payload.get("version")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def supported(version: Any, minimum: str = MIN_ENGINE_VERSION) -> bool:
    """Whether ``version`` is at or above the declared minimum."""
    found = version_key(version)
    required = version_key(minimum)
    if found is None or required is None:
        return False
    return found >= required


def upgrade_instruction() -> str:
    """The line that installs a newer engine."""
    return "Upgrade the engine by running:\n  %s" % INSTALL_INSTRUCTION


def missing_message(detail: str) -> str:
    """The failure for an engine that cannot be found or cannot be started."""
    return (
        "forgel-code requires the `forgel` engine at version %s or newer, and it "
        "could not be started: %s\nInstall the engine by running:\n  %s"
        % (MIN_ENGINE_VERSION, detail, INSTALL_INSTRUCTION)
    )


def outdated_message(found: str) -> str:
    """The failure for an engine below the declared minimum."""
    return (
        "forgel-code requires engine version %s or newer, but the engine "
        "reports %s.\n%s" % (MIN_ENGINE_VERSION, found, upgrade_instruction())
    )


def unconfirmed_message(found: Optional[str] = None) -> str:
    """The failure for an answer that carries no usable version."""
    named = ""
    if found is not None:
        named = " The answer names %s." % found
    return (
        "forgel-code requires engine version %s or newer, and could not confirm "
        "the engine's version from its answer.%s\n%s"
        % (MIN_ENGINE_VERSION, named, upgrade_instruction())
    )


def unreadable_message(detail: str) -> str:
    """The failure for a version answer the client cannot read at all."""
    return (
        "forgel-code requires engine version %s or newer, and could not read the "
        "engine's version answer: %s\n%s"
        % (MIN_ENGINE_VERSION, detail, upgrade_instruction())
    )


def confirm(engine: Engine) -> str:
    """Ask the engine for its version once and refuse an unsupported engine.

    Returns the confirmed version. Raises ``EngineError`` whose message already
    names the engine and says what to install or upgrade.
    """
    try:
        payload = engine.run(CONFIRM_ARGUMENTS)
    except EngineError as exc:
        if exc.returncode in NOT_STARTED_EXIT_CODES:
            raise EngineError(
                missing_message(exc.message), exc.returncode or 1
            ) from None
        raise EngineError(
            unreadable_message(exc.message), exc.returncode or 1
        ) from None
    found = reported_version(payload)
    if found is None:
        raise EngineError(unconfirmed_message(), 1)
    if version_key(found) is None:
        raise EngineError(unconfirmed_message(found), 1)
    if not supported(found):
        # The engine did report this version; a caller that shows the running
        # engine's version states it beside the refusal.
        raise EngineError(outdated_message(found), 1, version=found)
    return found
