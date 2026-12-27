"""The explicit remote daemon target and its owner-facing failures.

A remote target is supplied when the client starts: a protected address naming
a host with an optional port and no path, query or credentials, together with
an access token. The settings come from the client's explicit options or, when
an option is not given, from the environment; a value given directly wins.
Incomplete or unusable settings are refused before any connection, operation
or local action. The access token is never part of anything the client states.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Tuple
from urllib.parse import urlsplit

# The names under which the client accepts a remote target on its start line.
ADDRESS_OPTION = "--remote"
TOKEN_OPTION = "--token"

# The environment that supplies either setting when the option does not.
ADDRESS_ENV = "FORGEL_CODE_REMOTE"
TOKEN_ENV = "FORGEL_CODE_TOKEN"

DEFAULT_HTTPS_PORT = 443

# Stable codes reported in the structured failure of a refused target.
MISSING_REMOTE_SETTING = "missing_remote_setting"
INVALID_REMOTE_ADDRESS = "invalid_remote_address"
INVALID_REMOTE_TOKEN = "invalid_remote_token"
UNVERIFIED_PEER = "unverified_peer"
DAEMON_UNAVAILABLE = "daemon_unavailable"
DAEMON_REFUSED = "daemon_refused"
UNAUTHORIZED = "unauthorized"
UNPROTECTED_CHANNEL = "unprotected_channel"
REMOTE_ACCESS_DISABLED = "remote_access_disabled"
UNTRUSTED_PEER = "untrusted_peer"
VERSION_MISMATCH = "version_mismatch"
OPERATION_ERROR = "operation_error"

# Daemon refusal codes that mean the access token was refused.
TOKEN_REFUSAL_CODES = frozenset(
    [
        "unauthorized",
        "unauthenticated",
        "invalid_token",
        "invalid_access_token",
        "invalid_remote_token",
        "token_invalid",
        "token_refused",
        "token_revoked",
        "access_token_invalid",
        "access_token_revoked",
        "access_denied",
        "authentication_failed",
        "forbidden",
    ]
)
UNPROTECTED_CODES = frozenset(["unprotected_channel"])
REMOTE_DISABLED_CODES = frozenset(["remote_access_disabled"])
UNTRUSTED_PEER_CODES = frozenset(["untrusted_peer"])

REDACTED = "[redacted]"


@dataclass(frozen=True)
class Settings:
    """The effective target the client was started with.

    ``remote`` is true whenever either setting was supplied, even an empty one:
    a supplied setting is validated and refused when unusable instead of
    falling back to the same-machine daemon.
    """

    remote: bool
    address: Optional[str] = None
    token: Optional[str] = None
    error: Optional[str] = None
    code: Optional[str] = None


def resolve(
    remote_address: Optional[str] = None,
    token: Optional[str] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> Settings:
    """The effective remote target from the start line and the environment.

    A value given directly on the start line wins over the environment. With
    neither supplied the client uses the same-machine daemon, exactly as before.
    """
    env = os.environ if environ is None else environ
    address = remote_address if remote_address is not None else env.get(ADDRESS_ENV)
    secret = token if token is not None else env.get(TOKEN_ENV)
    if address is None and secret is None:
        return Settings(remote=False)
    message, code = validate(address, secret)
    return Settings(
        remote=True, address=address, token=secret, error=message, code=code
    )


def validate(
    address: Optional[str], token: Optional[str]
) -> Tuple[Optional[str], Optional[str]]:
    """The refusal statement and its code for a remote target, or ``None``.

    The whole check is local: no connection is attempted and no local action is
    taken. Neither statement ever carries the access token.
    """
    address_missing = not isinstance(address, str) or not address.strip()
    token_missing = not isinstance(token, str) or token == ""
    if address_missing or token_missing:
        if address_missing and token_missing:
            return (
                "the remote address and the remote access token are missing or "
                "empty: supply both a protected https address and an access "
                "token, or supply neither for the local daemon",
                MISSING_REMOTE_SETTING,
            )
        if address_missing:
            return (
                "the remote address is missing or empty: a remote access token "
                "was supplied without a usable remote address",
                MISSING_REMOTE_SETTING,
            )
        return (
            "the remote access token is missing or empty: a remote address was "
            "supplied without a usable access token",
            MISSING_REMOTE_SETTING,
        )
    problem = address_error(address)
    if problem is not None:
        return problem, INVALID_REMOTE_ADDRESS
    if not isinstance(token, str):
        return (
            "the remote access token is invalid: it cannot be used as an "
            "access token because it is not a text value",
            INVALID_REMOTE_TOKEN,
        )
    if any(
        character.isspace()
        or ord(character) < 32
        or ord(character) >= 127
        for character in token
    ):
        return (
            "the remote access token is invalid: it cannot be used as an "
            "access token because it contains whitespace, control or "
            "non-ASCII characters",
            INVALID_REMOTE_TOKEN,
        )
    return None, None


def address_error(address: str) -> Optional[str]:
    """Why an address is not a usable protected host address, or ``None``."""
    text = address.strip()
    if not text:
        return (
            "the remote address is missing or empty: it must name an "
            "https:// host with an optional port"
        )
    try:
        parts = urlsplit(text)
    except ValueError:
        return (
            "the remote address is invalid: it is not an https://host[:port] "
            "address"
        )
    scheme = parts.scheme.lower()
    if scheme != "https":
        if not scheme:
            return (
                "the remote address is not protected: it must be an "
                "https://host[:port] address"
            )
        return (
            "the remote address is not protected: it must use an https "
            "address, not the %r scheme" % parts.scheme
        )
    if not parts.netloc:
        return "the remote address is invalid: it names no usable host"
    if parts.username is not None or parts.password is not None:
        return (
            "the remote address is invalid: it must not carry a user name or "
            "password"
        )
    if parts.path != "":
        return "the remote address is invalid: it must not contain a path"
    if parts.query or parts.fragment or "?" in text or "#" in text:
        if "?" in text or parts.query:
            return "the remote address is invalid: it must not contain a query"
        return (
            "the remote address is invalid: it must not contain a fragment"
        )
    host = parts.hostname
    if not host:
        return "the remote address is invalid: it names no usable host"
    if any(
        character.isspace()
        or ord(character) < 32
        or ord(character) == 127
        or character in "/\\"
        for character in host
    ):
        return "the remote address is invalid: its host is not usable"
    authority = parts.netloc
    if authority.endswith(":"):
        return "the remote address is invalid: its port is not usable"
    try:
        port = parts.port
    except ValueError:
        return "the remote address is invalid: its port is not usable"
    if port is None:
        port = DEFAULT_HTTPS_PORT
    if not 0 < port < 65536:
        return "the remote address is invalid: its port is not usable"
    port_text = None
    if ":" in authority:
        if authority.startswith("["):
            closing = authority.find("]")
            if closing >= 0 and authority[closing + 1 :].startswith(":"):
                port_text = authority[closing + 2 :]
        else:
            port_text = authority.rsplit(":", 1)[1]
    if port_text is not None and (
        not port_text or not port_text.isascii() or not port_text.isdigit()
    ):
        return "the remote address is invalid: its port is not usable"
    return None


def scrub(text: Any, token: Optional[str]) -> str:
    """A statement with the access token removed."""
    value = "" if text is None else str(text)
    if token:
        value = value.replace(token, REDACTED)
    return value


def scrub_value(value: Any, token: Optional[str]) -> Any:
    """A structured value with the access token removed from every string."""
    if not token:
        return value
    if isinstance(value, str):
        return value.replace(token, REDACTED)
    if isinstance(value, dict):
        return {
            scrub_value(key, token): scrub_value(item, token)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [scrub_value(item, token) for item in value]
    if isinstance(value, tuple):
        return tuple(scrub_value(item, token) for item in value)
    return value


def refusal_statement(
    code: Any, reason: Any = "", token: Optional[str] = None
) -> str:
    """The owner-facing statement for one refusal the daemon reported."""
    key = str(code or "").strip().lower()
    detail = scrub(reason, token).strip()
    if key in TOKEN_REFUSAL_CODES:
        base = "the remote daemon refused access"
        return "%s: %s" % (base, detail) if detail else (
            "%s: the daemon gave no reason" % base
        )
    if key in UNPROTECTED_CODES:
        base = (
            "the remote daemon refused the request because the channel is not "
            "protected"
        )
        return "%s: %s" % (base, detail) if detail else base
    if key in REMOTE_DISABLED_CODES:
        base = (
            "the remote daemon refused the request because remote access is "
            "disabled"
        )
        return "%s: %s" % (base, detail) if detail else base
    if key in UNTRUSTED_PEER_CODES:
        base = (
            "the remote daemon refused the request because the connection did "
            "not come from its own machine"
        )
        return "%s: %s" % (base, detail) if detail else base
    base = "the remote daemon refused the request"
    if detail:
        return "%s: %s" % (base, detail)
    if key:
        return "%s (error code: %s)" % (base, key)
    return base


def unverified_statement(detail: Any = "", token: Optional[str] = None) -> str:
    """The statement for a daemon whose identity could not be verified."""
    base = (
        "the remote daemon was not verified and the access token was not sent"
    )
    clean = scrub(detail, token).strip()
    return "%s: %s" % (base, clean) if clean else base


def unavailable_statement(
    address: Optional[str], detail: Any = "", token: Optional[str] = None
) -> str:
    """The statement for a daemon that did not answer at the supplied address."""
    named = (address or "").strip() or "the supplied address"
    message = "the remote daemon at %s did not answer" % named
    clean = scrub(detail, token).strip()
    if clean:
        separator = "" if clean.endswith(".") else "."
        message += ": %s%s" % (clean, separator)
    else:
        message += "."
    return (
        "%s No local daemon is started for a remote target." % message
    )


def version_statement(detail: Any = "", token: Optional[str] = None) -> str:
    """The statement for a daemon interface version this client cannot use."""
    base = "the remote daemon's interface version is incompatible with this client"
    clean = scrub(detail, token).strip()
    return "%s: %s" % (base, clean) if clean else base
