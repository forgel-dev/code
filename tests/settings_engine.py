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

# The canonical setting of the model key, as the engine's own catalog declares
# it.
MODEL_KEY = "model.api_key"

# The catalog settings the engine needs to run its model: its key, its endpoint
# and the model name. A missing or empty effective value for any of them leaves
# the engine unconfigured, and the state report names which.
REQUIRED_SETTINGS = (MODEL_KEY, "models.base_url", "models.default")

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

    def usable(self, key: str) -> bool:
        """Whether the setting has an effective value the engine can use."""
        if key not in self.by_key:
            return False
        report = self.report(key)
        if not report["present"]:
            return False
        if self.by_key[key].get("secret"):
            return True
        value = report.get("value")
        return isinstance(value, str) and bool(value.strip())

    def missing_settings(self) -> List[str]:
        """The required settings whose effective value is absent or empty."""
        return [
            entry["key"]
            for entry in self.catalog
            if entry["key"] in REQUIRED_SETTINGS and not self.usable(entry["key"])
        ]

    def configured(self) -> bool:
        """Whether the engine has every setting it needs to run its model."""
        return not self.missing_settings()

    def requirement_text(self, key: str) -> str:
        """The engine's own explanation of one setting it still requires."""
        entry = self.by_key.get(key) or {}
        description = str(entry.get("description") or key).strip()
        return "the engine needs %s: %s (set it with /config set %s)" % (
            key,
            description,
            key,
        )

    def requirement_entries(self) -> List[Dict[str, Any]]:
        """Every setting the engine requires, each with its satisfaction state."""
        entries: List[Dict[str, Any]] = []
        for key in REQUIRED_SETTINGS:
            satisfied = self.usable(key)
            entry: Dict[str, Any] = {"key": key, "satisfied": satisfied}
            if not satisfied:
                entry["text"] = self.requirement_text(key)
            entries.append(entry)
        return entries

    def state_report(self) -> Dict[str, Any]:
        """The engine's own configuration state report."""
        missing = self.missing_settings()
        return {
            "ok": True,
            "kind": "settings_state",
            "project": None,
            "configured": not missing,
            "missing": missing,
            "requirements": self.requirement_entries(),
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
