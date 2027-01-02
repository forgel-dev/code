"""The engine's runtime settings as the client presents and changes them.

Every read and write goes through the engine's own runtime settings operations
through the SDK; the client reads or writes no configuration file, sets nothing
in its own process environment for the engine and keeps no copy of the settings
it shows. The engine owns the catalog, the validation, the precedence, the
restart requirement and the secret store, so the client parses only the command
the owner typed, shows the engine's decision and never decides a value itself.

Secrets are never disclosed here: a secret setting is displayed only as the
mask the engine reports, a secret value supplied for a setting is sent to the
engine and never repeated, and everything shown after a refusal is scrubbed of
the value that was supplied.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple, TextIO

# The mask a secret setting is shown with wherever settings are displayed. The
# engine reports it as the setting's value; the client never shows any other
# value of a secret setting.
MASK = "********"

# The configuration command the session and the one-shot command line share.
NAME = "config"
SLASH = "/" + NAME

# The catalog setting whose presence makes the engine configured: a model key.
MODEL_KEY = "model.api_key"

# The four operations the owner can perform, and the daemon operation each one
# reaches. The two surfaces are built from the same table so they can never ask
# the engine for different things.
OPERATIONS = {
    "list": "settings-list",
    "get": "settings-get",
    "set": "settings-set",
    "unset": "settings-unset",
}

# The daemon operation through which the engine reports whether it is
# configured and what it still needs.
STATE_OPERATION = "settings-state"

ACTIONS = ("list", "get", "set", "unset")

# The wording of the configuration surface. The session supplies its own
# language for these keys; the one-shot command line uses the English ones.
LABEL_KEYS = (
    "config_value_unset",
    "config_setting_line",
    "config_description",
    "config_meta",
    "config_yes",
    "config_no",
    "config_override",
    "config_stored",
    "config_restart_required",
    "config_list_title",
    "config_group",
    "config_group_engine",
    "config_group_project",
    "config_group_secret",
    "config_empty",
    "config_changed",
    "config_removed",
)

DEFAULT_LABELS: Dict[str, str] = {
    "config_value_unset": "(not set)",
    "config_setting_line": "%s = %s (source: %s)",
    "config_description": "description: %s",
    "config_meta": "scope: %s; secret: %s; restart: %s",
    "config_yes": "yes",
    "config_no": "no",
    "config_override": "overridden from the environment",
    "config_stored": "stored value: %s",
    "config_restart_required": (
        "this change takes effect only after the engine restarts"
    ),
    "config_list_title": "settings:",
    "config_group": "%s:",
    "config_group_engine": "engine",
    "config_group_project": "project",
    "config_group_secret": "secret",
    "config_empty": "(no settings)",
    "config_changed": "the setting was changed",
    "config_removed": "the stored value was removed",
}


# -- parsing ---------------------------------------------------------------


def is_command(text: str) -> bool:
    """Whether a message is the client's configuration command."""
    stripped = text.lstrip()
    if not stripped.startswith(SLASH):
        return False
    rest = stripped[len(SLASH):]
    return rest == "" or rest[:1].isspace()


def parse_command(text: str) -> Dict[str, Any]:
    """The configuration command one message names, or why it is unusable.

    Only the command syntax is decided here: whether a setting exists and
    whether a value is acceptable is the engine's answer, never the client's.
    """
    body = text.strip()[len(SLASH):].strip()
    if not body:
        return {"action": "panel"}
    parts = body.split(None, 1)
    action = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""
    if action not in ACTIONS:
        return {"action": "invalid", "problem": "unknown_action", "detail": action}
    if action == "list":
        if rest:
            return {
                "action": "invalid",
                "problem": "extra",
                "detail": "list",
            }
        return {"action": "list"}
    if not rest:
        return {"action": "invalid", "problem": "missing_key", "detail": action}
    if action in ("get", "unset"):
        words = rest.split()
        if len(words) > 1:
            return {"action": "invalid", "problem": "extra", "detail": action}
        return {"action": action, "key": words[0]}
    pieces = rest.split(None, 1)
    key = pieces[0]
    value = pieces[1].strip() if len(pieces) > 1 else ""
    if not value:
        return {"action": "set", "key": key, "value": None}
    return {"action": "set", "key": key, "value": value}


def display_text(text: str) -> str:
    """The message as the conversation and the input history keep it.

    A value given after a setting name is never kept: a secret value must not
    reach the conversation or the input history, and the answer always states
    the effective value the engine reports.
    """
    intent = parse_command(text)
    if intent.get("action") == "set":
        return "%s set %s" % (SLASH, intent.get("key"))
    return text.strip()


def request(
    action: str,
    key: Optional[str] = None,
    value: Optional[str] = None,
) -> Tuple[str, Dict[str, Any]]:
    """The daemon operation and parameters for one configuration action."""
    if action == "list":
        return OPERATIONS["list"], {}
    if action in ("get", "unset"):
        if not key:
            raise ValueError("%s needs a setting name" % action)
        return OPERATIONS[action], {"key": key}
    if action == "set":
        if not key:
            raise ValueError("set needs a setting name")
        if value is None:
            raise ValueError("set needs a value")
        return OPERATIONS["set"], {"key": key, "value": value}
    raise ValueError("unknown configuration action %s" % action)


def state_request() -> Tuple[str, Dict[str, Any]]:
    """The daemon operation that reports the engine's configuration state."""
    return STATE_OPERATION, {}


# -- settings data ---------------------------------------------------------


def settings_of(payload: Any) -> List[Dict[str, Any]]:
    """The catalog entries of a settings listing, in the engine's order."""
    if isinstance(payload, dict):
        entries = payload.get("settings")
    else:
        entries = None
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries if isinstance(entry, dict)]


def is_secret(setting: Dict[str, Any]) -> bool:
    """Whether the engine marks a setting as secret."""
    return bool(setting.get("secret")) or str(setting.get("scope") or "") == "secret"


def model_key_present(setting: Any) -> bool:
    """Whether a model key setting entry reports a value in effect."""
    if not isinstance(setting, dict):
        return False
    present = setting.get("present")
    if isinstance(present, bool):
        return present
    value = setting.get("value")
    if value is not None and value != "":
        return True
    return bool(setting.get("stored"))


def model_key_report(setting: Any) -> Optional[bool]:
    """The model key's presence as one setting entry reports it.

    ``None`` means the entry carries no report of the key's presence at all: it
    states none of ``present``, ``value``, ``stored`` or ``source``. An answer
    that carries no such report is never read as a missing model key.
    """
    if not isinstance(setting, dict):
        return None
    present = setting.get("present")
    if isinstance(present, bool):
        return present
    if any(field in setting for field in ("value", "stored", "source")):
        return model_key_present(setting)
    return None


@dataclass(frozen=True)
class ConfigurationState:
    """The configuration state the running engine reported for itself.

    ``missing`` holds the canonical setting names the engine reports as still
    needed, and ``requirements`` holds the engine's own explanation of what it
    requires, shown as the engine wrote it.
    """

    configured: bool
    missing: Tuple[str, ...] = ()
    requirements: Tuple[str, ...] = ()


def _setting_name(entry: Any) -> str:
    if isinstance(entry, str):
        return entry.strip()
    if isinstance(entry, dict):
        for field in ("key", "setting", "name"):
            value = entry.get(field)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _explanation_text(entry: Any) -> str:
    if isinstance(entry, str):
        return entry.strip()
    if isinstance(entry, dict):
        for field in (
            "text",
            "message",
            "explanation",
            "description",
            "requirement",
            "detail",
            "hint",
            "problem",
        ):
            value = entry.get(field)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _entry_satisfaction(entry: Any) -> Optional[bool]:
    """Whether one requirement entry states its setting is satisfied.

    ``None`` means the entry carries no satisfaction state at all, so a report
    written without one keeps its earlier reading. A satisfied entry is never
    taken as missing or unusable.
    """
    if not isinstance(entry, dict):
        return None
    for field in ("satisfied", "is_satisfied", "usable", "met"):
        value = entry.get(field)
        if isinstance(value, bool):
            return value
    for field in ("missing", "is_missing"):
        value = entry.get(field)
        if isinstance(value, bool):
            return not value
    for field in ("status", "state"):
        value = entry.get(field)
        if isinstance(value, str):
            word = value.strip().lower()
            if word in ("satisfied", "usable", "ok"):
                return True
            if word in ("missing", "unusable", "unsatisfied"):
                return False
    return None


def configuration_report(payload: Any) -> Optional[ConfigurationState]:
    """The engine's own configuration report, when the answer carries one.

    The report's ``missing`` names every setting the engine reports as missing
    or unusable and its ``requirements`` carry the engine's own explanation,
    both kept for the session to show. A requirement the engine marks as
    satisfied is never named as missing or unusable and contributes no missing
    explanation; a report that names no missing setting names none, because the
    client never invents a missing setting.
    """
    if not isinstance(payload, dict):
        return None
    configured = payload.get("configured")
    if not isinstance(configured, bool):
        return None
    if configured:
        return ConfigurationState(configured=True)
    missing: List[str] = []
    requirements: List[str] = []
    entries = payload.get("missing")
    if isinstance(entries, str):
        entries = [entries]
    if isinstance(entries, dict):
        entries = [
            {"key": name, "text": detail} for name, detail in entries.items()
        ]
    if isinstance(entries, list):
        for entry in entries:
            name = _setting_name(entry)
            if name and name not in missing:
                missing.append(name)
            if isinstance(entry, dict):
                text = _explanation_text(entry)
                if text and text not in requirements:
                    requirements.append(text)
    entries = payload.get("requirements")
    if isinstance(entries, str):
        entries = [entries]
    if isinstance(entries, dict):
        converted = []
        for name, value in entries.items():
            if isinstance(value, dict):
                entry = dict(value)
                entry.setdefault("key", name)
                converted.append(entry)
            else:
                converted.append({"key": name, "text": value})
        entries = converted
    if isinstance(entries, list):
        for entry in entries:
            if _entry_satisfaction(entry) is True:
                continue
            if isinstance(entry, dict):
                name = _setting_name(entry)
                if name and name not in missing:
                    missing.append(name)
            text = _explanation_text(entry)
            if text and text not in requirements:
                requirements.append(text)
    for field in ("text", "message", "explanation", "detail"):
        text = payload.get(field)
        if isinstance(text, str) and text.strip() and text.strip() not in requirements:
            requirements.append(text.strip())
    return ConfigurationState(
        configured=False,
        missing=tuple(missing),
        requirements=tuple(requirements),
    )


def configuration_report_from_listing(payload: Any) -> Optional[ConfigurationState]:
    """The configuration state read from a settings listing.

    Used only when the engine answers no separate configuration report: a
    listing that reports the model key's presence answers the question. A
    listing that carries no such report — no model key entry, or an entry that
    states no presence — carries no configuration state and is never read as an
    unconfigured engine with a missing model key.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("settings"), list):
        return None
    for entry in settings_of(payload):
        if str(entry.get("key") or "") != MODEL_KEY:
            continue
        present = model_key_report(entry)
        if present is None:
            return None
        if present:
            return ConfigurationState(configured=True)
        return ConfigurationState(configured=False, missing=(MODEL_KEY,))
    return None


def configuration_report_from_setting(payload: Any) -> Optional[ConfigurationState]:
    """The configuration state read from one setting outcome, if it is the key."""
    setting = one_setting(payload)
    if setting is None or str(setting.get("key") or "") != MODEL_KEY:
        return None
    present = model_key_report(setting)
    if present is None:
        return None
    if present:
        return ConfigurationState(configured=True)
    return ConfigurationState(configured=False, missing=(MODEL_KEY,))


def configuration_state(payload: Any) -> Optional[bool]:
    """Whether the engine reports itself configured, as the engine reported it.

    The engine's own configuration report decides through its ``configured``
    flag; a settings listing answers the same question through the engine's
    report of the model key when no separate report is present. ``None`` means
    the answer carries neither.
    """
    report = configuration_report(payload)
    if report is None:
        report = configuration_report_from_listing(payload)
    return None if report is None else report.configured


def configuration_state_from_setting(payload: Any) -> Optional[bool]:
    """Whether one setting outcome reports the model key present, if it is it."""
    report = configuration_report_from_setting(payload)
    return None if report is None else report.configured


def group_title(scope: str, labels: Dict[str, str]) -> str:
    """The heading of one group of settings."""
    known = {
        "engine": "config_group_engine",
        "project": "config_group_project",
        "secret": "config_group_secret",
    }
    key = known.get(scope)
    if key is not None:
        return labels.get(key, scope)
    return scope or labels.get("config_group_engine", "engine")


def grouped(settings: Sequence[Dict[str, Any]]) -> List[Tuple[str, List[Dict[str, Any]]]]:
    """The settings grouped by the scope the engine reports.

    The engine, project and secret scopes stand in that order; any other scope
    the engine reports follows in the order it first appears. Within a group
    the engine's own catalog order is kept.
    """
    groups: Dict[str, List[Dict[str, Any]]] = {}
    seen: List[str] = []
    for setting in settings:
        scope = str(setting.get("scope") or "")
        if scope not in groups:
            groups[scope] = []
            seen.append(scope)
        groups[scope].append(setting)
    known = [scope for scope in ("engine", "project", "secret") if scope in groups]
    order = known + [scope for scope in seen if scope not in known]
    return [(scope, groups[scope]) for scope in order]


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def shown_value(setting: Dict[str, Any], labels: Dict[str, str]) -> str:
    """The effective value of a setting as the owner may see it."""
    if is_secret(setting):
        if setting.get("present") or setting.get("value") is not None:
            return MASK
        return labels.get("config_value_unset", "(not set)")
    value = setting.get("value")
    if value is None:
        return labels.get("config_value_unset", "(not set)")
    if isinstance(value, (list, tuple)):
        return ", ".join(_scalar(item) for item in value)
    return _scalar(value)


def setting_lines(
    setting: Dict[str, Any], labels: Dict[str, str]
) -> List[str]:
    """One setting as the owner reads it: value, origin, description, kind."""
    key = str(setting.get("key") or "")
    source = setting.get("source")
    source_text = str(source) if source is not None else "none"
    lines = [
        labels.get("config_setting_line", "%s = %s (source: %s)")
        % (key, shown_value(setting, labels), source_text),
        labels.get("config_description", "description: %s")
        % str(setting.get("description") or ""),
        labels.get("config_meta", "scope: %s; secret: %s; restart: %s")
        % (
            str(setting.get("scope") or ""),
            labels.get("config_yes", "yes")
            if is_secret(setting)
            else labels.get("config_no", "no"),
            labels.get("config_yes", "yes")
            if setting.get("restart")
            else labels.get("config_no", "no"),
        ),
    ]
    if setting.get("override"):
        lines.append(labels.get("config_override", "overridden from the environment"))
        stored = setting.get("stored_value")
        if is_secret(setting):
            if setting.get("stored"):
                lines.append(
                    labels.get("config_stored", "stored value: %s") % MASK
                )
        elif stored is not None:
            lines.append(
                labels.get("config_stored", "stored value: %s") % _scalar(stored)
            )
    return lines


def list_lines(payload: Any, labels: Dict[str, str]) -> List[str]:
    """Every setting the engine knows, grouped by the scope it reports."""
    settings = settings_of(payload)
    if not settings:
        return [labels.get("config_empty", "(no settings)")]
    lines = [labels.get("config_list_title", "settings:")]
    group_format = labels.get("config_group", "%s:")
    for scope, entries in grouped(settings):
        lines.append(group_format % group_title(scope, labels))
        for setting in entries:
            for row in setting_lines(setting, labels):
                lines.append("  " + row)
    return lines


def outcome_lines(payload: Any, labels: Dict[str, str]) -> List[str]:
    """The engine's answer to a change or a removal, as the owner reads it."""
    if not isinstance(payload, dict):
        return []
    lines: List[str] = []
    setting = payload.get("setting")
    if isinstance(setting, dict):
        lines.extend(setting_lines(setting, labels))
    text = payload.get("text")
    if isinstance(text, str) and text.strip():
        lines.append(text.strip())
    if payload.get("removed"):
        removed = labels.get("config_removed", "the stored value was removed")
        if removed not in lines:
            lines.append(removed)
    elif payload.get("changed"):
        changed = labels.get("config_changed", "the setting was changed")
        if changed not in lines:
            lines.append(changed)
    if payload.get("restart_required"):
        notice = labels.get(
            "config_restart_required",
            "this change takes effect only after the engine restarts",
        )
        if notice not in lines:
            lines.append(notice)
    return lines


def one_setting(payload: Any) -> Optional[Dict[str, Any]]:
    """The setting object of a settings read, when the engine sent one."""
    if not isinstance(payload, dict):
        return None
    setting = payload.get("setting")
    return setting if isinstance(setting, dict) else None


# -- refusals and secrets --------------------------------------------------


def scrub_text(text: str, secret: Optional[str]) -> str:
    """A statement with a supplied secret value replaced by the mask."""
    if not secret:
        return text
    return text.replace(secret, MASK)


def scrub_value(value: Any, secret: Optional[str]) -> Any:
    """A structured report with a supplied secret value replaced by the mask."""
    if not secret:
        return value
    if isinstance(value, str):
        return value.replace(secret, MASK)
    if isinstance(value, dict):
        return {key: scrub_value(item, secret) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub_value(item, secret) for item in value]
    return value


def refusal_text(exc: Any, hint: str = "") -> str:
    """The engine's own reason for a refusal, ready for the owner to read."""
    payload = exc.payload if isinstance(getattr(exc, "payload", None), dict) else {}
    message = ""
    for candidate in (payload.get("message"), payload.get("error")):
        if isinstance(candidate, str) and candidate.strip():
            message = candidate.strip()
            break
        if isinstance(candidate, dict):
            inner = candidate.get("message")
            if isinstance(inner, str) and inner.strip():
                message = inner.strip()
                break
    if not message:
        message = str(getattr(exc, "message", "") or "").strip()
    reason = payload.get("reason")
    if isinstance(reason, str) and reason.strip():
        reason = reason.strip()
        if reason not in message:
            message = "%s (%s)" % (message, reason) if message else reason
    setting = payload.get("setting")
    if isinstance(setting, str) and setting.strip() and setting not in message:
        message = "setting %s: %s" % (setting, message) if message else setting
    if not message:
        message = str(getattr(exc, "code", "") or "the engine refused the request")
    if hint:
        message = "%s\n%s" % (message, hint)
    return message


def read_secret(
    prompt: str,
    inp: Optional[TextIO] = None,
    out: Optional[TextIO] = None,
) -> Optional[str]:
    """Ask for a secret value without echo, on a terminal or a plain stream.

    The prompt is written to ``out``; no character of the value is ever written
    anywhere. ``None`` is returned when no value arrived at all.
    """
    source = sys.stdin if inp is None else inp
    sink = sys.stderr if out is None else out
    saved = None
    descriptor = None
    try:
        if source.isatty():
            import termios

            descriptor = source.fileno()
            saved = termios.tcgetattr(descriptor)
            attributes = list(saved)
            attributes[3] &= ~termios.ECHO
            termios.tcsetattr(descriptor, termios.TCSADRAIN, attributes)
    except (AttributeError, ImportError, OSError, ValueError):
        saved = None
        descriptor = None
    sink.write(prompt)
    sink.flush()
    try:
        line = source.readline()
    except (OSError, ValueError):
        line = ""
    finally:
        if saved is not None and descriptor is not None:
            try:
                import termios

                termios.tcsetattr(descriptor, termios.TCSADRAIN, saved)
            except (ImportError, OSError, ValueError):
                pass
        sink.write("\n")
        sink.flush()
    if not line:
        return None
    return line.rstrip("\r\n")
