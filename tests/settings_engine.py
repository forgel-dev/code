"""A stand-in engine daemon speaking the runtime settings operations contract.

The engine owns the catalog, the validation, the precedence (environment over
stored over default), the restart requirement and the secret store. This
stand-in answers the operations exactly as the published daemon API records
them: a secret is never returned, an unknown setting and an invalid value are
refused with the engine's message and structured fields, and removing a value
that is not stored is the engine's own refusal.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Mapping, Optional

MASK = "********"

# The canonical setting whose presence makes the engine configured: a model
# key, as the engine's own catalog declares it.
MODEL_KEY = "model.api_key"

DEFAULT_CATALOG: List[Dict[str, Any]] = [
    {
        "key": "models.default",
        "kind": "string",
        "validation": "a non-empty model name",
        "scope": "engine",
        "description": "The model the engine uses for its requests.",
        "secret": False,
        "restart": False,
        "aliases": ["FORGEL_MODEL"],
        "default": "gpt-4o-mini",
        "has_default": True,
    },
    {
        "key": "models.base_url",
        "kind": "string",
        "validation": "an https address",
        "scope": "engine",
        "description": "The address requests are sent to.",
        "secret": False,
        "restart": False,
        "aliases": ["FORGEL_BASE_URL"],
        "default": "https://api.example/v1",
        "has_default": True,
    },
    {
        "key": MODEL_KEY,
        "kind": "string",
        "validation": "a non-empty key",
        "scope": "secret",
        "description": "The key that authenticates requests to the model.",
        "secret": True,
        "restart": False,
        "aliases": ["FORGEL_API_KEY"],
        "default": None,
        "has_default": False,
    },
    {
        "key": "engine.log_level",
        "kind": "choice",
        "validation": "one of: debug, info, warning",
        "scope": "engine",
        "description": "How much the engine writes to its log.",
        "secret": False,
        "restart": True,
        "aliases": ["FORGEL_LOG_LEVEL"],
        "default": "info",
        "has_default": True,
        "choices": ["debug", "info", "warning"],
    },
    {
        "key": "project.label",
        "kind": "string",
        "validation": "a short label",
        "scope": "project",
        "description": "A label shown beside the project's work.",
        "secret": False,
        "restart": False,
        "aliases": [],
        "default": "main",
        "has_default": True,
    },
]


class SettingsState:
    """The engine's catalog, its stored values and its outside overrides."""

    def __init__(
        self,
        catalog: Optional[List[Dict[str, Any]]] = None,
        stored: Optional[Mapping[str, Any]] = None,
        outside: Optional[Mapping[str, Any]] = None,
    ) -> None:
        self.catalog = [dict(entry) for entry in (catalog or DEFAULT_CATALOG)]
        self.stored: Dict[str, Any] = dict(stored or {})
        self.outside: Dict[str, Any] = dict(outside or {})
        self.by_key = {entry["key"]: entry for entry in self.catalog}

    # -- reading one setting -------------------------------------------

    def report(self, key: str) -> Dict[str, Any]:
        entry = self.by_key[key]
        secret = bool(entry.get("secret"))
        outside = key in self.outside
        stored_here = key in self.stored
        if outside:
            raw = self.outside[key]
            source = "environment"
        elif stored_here:
            raw = self.stored[key]
            source = "stored"
        elif entry.get("has_default"):
            raw = entry.get("default")
            source = "default"
        else:
            raw = None
            source = "none"
        present = raw is not None
        stored_value: Any = None
        if stored_here:
            stored_value = MASK if secret else self.stored[key]
        if secret:
            value: Any = MASK if present else None
        else:
            value = raw
        report = {
            "key": key,
            "kind": entry.get("kind"),
            "validation": entry.get("validation"),
            "scope": entry.get("scope"),
            "description": entry.get("description"),
            "secret": secret,
            "restart": bool(entry.get("restart")),
            "aliases": list(entry.get("aliases") or []),
            "default": None if secret else entry.get("default"),
            "has_default": bool(entry.get("has_default")),
            "value": value,
            "source": source,
            "stored": stored_here,
            "stored_value": stored_value,
            "override": bool(outside and stored_here),
            "present": present,
        }
        return report

    def listing(self) -> List[Dict[str, Any]]:
        return [self.report(entry["key"]) for entry in self.catalog]

    def configured(self) -> bool:
        """Whether the model key is present, as the engine's state report says."""
        return bool(self.report(MODEL_KEY)["present"]) if MODEL_KEY in self.by_key else False

    def state_report(self) -> Dict[str, Any]:
        """The engine's own configuration state report."""
        configured = self.configured()
        return {
            "ok": True,
            "kind": "settings_state",
            "project": None,
            "configured": configured,
            "missing": [] if configured else [MODEL_KEY],
            "requirements": [],
        }

    # -- refusals -------------------------------------------------------

    @staticmethod
    def refuse(request: Any, message: str, reason: str, key: str = "") -> None:
        error: Dict[str, Any] = {"code": "invalid_params", "message": message}
        if key:
            error["setting"] = key
        error["reason"] = reason
        if reason in ("unknown_setting", "not_stored"):
            error["parameter"] = "key"
        else:
            error["parameter"] = "value"
        request.send_frame({"type": "error", "ok": False, "error": error})

    # -- operations -----------------------------------------------------

    def handle(self, request: Any) -> bool:
        name = request.name
        if not name.startswith("settings-"):
            return False
        params = request.params
        action = name[len("settings-"):]
        if action == "list":
            request.result(
                {"ok": True, "kind": "settings", "project": None, "settings": self.listing()}
            )
            return True
        if action == "state":
            request.result(self.state_report())
            return True
        key = params.get("key")
        if action in ("get", "set", "unset"):
            if not isinstance(key, str) or key not in self.by_key:
                self.refuse(
                    request,
                    "the setting %r is not in the engine's catalog" % key,
                    "unknown_setting",
                    str(key or ""),
                )
                return True
        if action == "get":
            request.result(
                {
                    "ok": True,
                    "kind": "setting",
                    "project": None,
                    "setting": self.report(key),
                }
            )
            return True
        if action == "set":
            value = params.get("value")
            if not isinstance(value, str):
                self.refuse(request, "a setting value must be text", "invalid_value", key)
                return True
            problem = self.validate(key, value)
            if problem is not None:
                self.refuse(request, problem, "invalid_value", key)
                return True
            before = self.stored.get(key)
            self.stored[key] = value
            changed = before != value
            setting = self.report(key)
            request.result(
                {
                    "ok": True,
                    "kind": "setting",
                    "project": None,
                    "changed": changed,
                    "removed": False,
                    "restart_required": bool(self.by_key[key].get("restart") and changed),
                    "text": "the setting was changed",
                    "setting": setting,
                }
            )
            return True
        if action == "unset":
            if key not in self.stored:
                self.refuse(
                    request,
                    "no stored value is kept for %s" % key,
                    "not_stored",
                    key,
                )
                return True
            del self.stored[key]
            setting = self.report(key)
            request.result(
                {
                    "ok": True,
                    "kind": "setting",
                    "project": None,
                    "changed": True,
                    "removed": True,
                    "restart_required": bool(self.by_key[key].get("restart")),
                    "text": "the stored value was removed",
                    "setting": setting,
                }
            )
            return True
        return False

    def validate(self, key: str, value: str) -> Optional[str]:
        entry = self.by_key[key]
        if not value.strip() and entry.get("scope") == "secret":
            return "the value of %s must not be empty" % key
        if entry.get("secret") and value == "invalid-secret":
            return "the provider refused the key for %s" % key
        choices = entry.get("choices")
        if choices is not None and value not in choices:
            return "the value of %s must be one of: %s" % (
                key,
                ", ".join(choices),
            )
        if entry.get("kind") == "boolean" and value not in ("true", "false"):
            return "the value of %s must be true or false" % key
        if entry.get("kind") == "integer":
            try:
                int(value)
            except ValueError:
                return "the value of %s must be an integer" % key
        return None


def settings_handler(state: SettingsState) -> Callable[[Any], bool]:
    """The fake daemon handler that serves one settings state."""

    def handler(request: Any) -> bool:
        return state.handle(request)

    return handler
