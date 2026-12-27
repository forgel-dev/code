"""Reach the Forgel daemon through its published API by means of the SDK.

Every client operation travels over the daemon's HTTP API through the project's
client library. Same-machine access needs no configuration: the library uses the
daemon recorded for the current user's engine home. When no daemon answers, the
client's one local life-cycle call brings one up and the request is tried once
more; when none can be made available the failure is reported promptly with what
failed and what to do next.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Mapping, Optional, Sequence

import sdk

from .engine import Engine, EngineError, _structured_message

# How many times a request is tried when the daemon stopped answering. One
# retry after bringing the local daemon up is enough to cover a daemon that was
# not running when the request began.
CONNECT_ATTEMPTS = 2


def _truthy(value: Optional[str]) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


class Daemon:
    """The daemon channel: every client operation through the SDK."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._connection: Optional[Any] = None
        self._client: Optional[Any] = None

    def label(self) -> str:
        """How the daemon is named in a failure."""
        return "daemon"

    def failure(
        self,
        detail: str,
        payload: Optional[Dict[str, Any]] = None,
        returncode: int = 1,
    ) -> EngineError:
        return EngineError(
            "%s: %s" % (self.label(), detail),
            returncode,
            payload,
            code=(payload or {}).get("code") if isinstance(payload, dict) else None,
        )

    # -- connection -----------------------------------------------------

    def _unavailable(self, failure: "sdk.ConnectionFailure") -> EngineError:
        detail = str(failure)
        return EngineError(
            "the Forgel daemon is unavailable: %s\n"
            "Start the local daemon with `forgel daemon --ensure` and try again."
            % detail,
            1,
            {"code": getattr(failure, "category", "daemon_unavailable"),
             "message": detail},
        )

    def _connect(self) -> Any:
        if self._client is not None:
            return self._client
        last: Optional[BaseException] = None
        for attempt in range(CONNECT_ATTEMPTS):
            try:
                connection = sdk.connect()
            except sdk.ConnectionFailure as exc:
                last = exc
                if attempt + 1 < CONNECT_ATTEMPTS and not _truthy(
                    os.environ.get("FORGEL_CODE_NO_DAEMON")
                ):
                    # A local daemon that is not running is brought up through
                    # the engine's own life-cycle operation and tried once more.
                    self.engine.ensure_daemon()
                    continue
                raise self._unavailable(exc) from None
            self._connection = connection
            self._client = sdk.Client(connection)
            return self._client
        assert last is not None
        raise self._unavailable(last)  # pragma: no cover - loop always raises

    def _reset(self) -> None:
        connection = self._connection
        self._connection = None
        self._client = None
        if connection is not None:
            close = getattr(connection, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # pragma: no cover - connection already gone
                    pass

    def _reconnect(self) -> Any:
        self._reset()
        return self._connect()

    # -- failures -------------------------------------------------------

    def operation_error(self, operation: str, exc: "sdk.OperationError") -> EngineError:
        code = getattr(exc, "code", None) or "operation_error"
        details = getattr(exc, "details", None)
        payload: Dict[str, Any] = {"code": code}
        if isinstance(details, Mapping):
            payload.update(details)
        message = getattr(exc, "message", "") or str(exc)
        if message:
            payload["message"] = message
        result = getattr(exc, "result", None)
        if result is not None:
            to_dict = getattr(result, "to_dict", None)
            payload["result"] = to_dict() if callable(to_dict) else dict(result)
        if isinstance(exc, sdk.VersionMismatchError):
            text = exc.incompatibility_text()
            payload["message"] = text
        else:
            text = _structured_message(payload) or message or (
                "the daemon reported %s" % code
            )
        return self.failure(text, payload, 1)

    def connection_error(self, exc: BaseException) -> EngineError:
        if isinstance(exc, sdk.ConnectionFailure):
            return self._unavailable(exc)
        return self.failure(str(exc), {"code": "operation_error", "message": str(exc)}, 1)

    # -- operations -----------------------------------------------------

    def call(
        self, operation: str, params: Optional[Mapping[str, Any]] = None
    ) -> Dict[str, Any]:
        """Invoke one documented daemon operation and return its result object."""
        clean = {
            name: value for name, value in (params or {}).items() if value is not None
        }
        last: Optional[BaseException] = None
        for attempt in range(CONNECT_ATTEMPTS):
            client = self._reconnect() if attempt else self._connect()
            try:
                result = client.call(operation, clean)
            except sdk.OperationError as exc:
                raise self.operation_error(operation, exc) from None
            except sdk.DaemonUnavailableFailure as exc:
                last = exc
                if attempt + 1 < CONNECT_ATTEMPTS and not _truthy(
                    os.environ.get("FORGEL_CODE_NO_DAEMON")
                ):
                    self.engine.ensure_daemon()
                    continue
                raise self.connection_error(exc) from None
            except sdk.ConnectionFailure as exc:
                raise self.connection_error(exc) from None
            return result.to_dict()
        assert last is not None
        raise self.connection_error(last)  # pragma: no cover

    def stream(
        self,
        operation: str,
        params: Optional[Mapping[str, Any]] = None,
        *,
        request_id: Optional[str] = None,
        answer_input: bool = True,
    ) -> "sdk.OperationStream":
        """Open one streamed daemon operation."""
        clean = {
            name: value for name, value in (params or {}).items() if value is not None
        }
        last: Optional[BaseException] = None
        for attempt in range(CONNECT_ATTEMPTS):
            client = self._reconnect() if attempt else self._connect()
            try:
                return client.stream(
                    operation,
                    clean,
                    request_id=request_id,
                    answer_input=answer_input,
                )
            except sdk.OperationError as exc:
                raise self.operation_error(operation, exc) from None
            except sdk.DaemonUnavailableFailure as exc:
                last = exc
                if attempt + 1 < CONNECT_ATTEMPTS and not _truthy(
                    os.environ.get("FORGEL_CODE_NO_DAEMON")
                ):
                    self.engine.ensure_daemon()
                    continue
                raise self.connection_error(exc) from None
            except sdk.ConnectionFailure as exc:
                raise self.connection_error(exc) from None
        assert last is not None
        raise self.connection_error(last)  # pragma: no cover

    def answer_input(self, request_id: str, data: str) -> Dict[str, Any]:
        """Deliver one piece of answer input to a running request."""
        client = self._connect()
        try:
            result = client.answer_input(request_id=request_id, data=data)
        except sdk.OperationError as exc:
            raise self.operation_error("answer_input", exc) from None
        except sdk.ConnectionFailure as exc:
            raise self.connection_error(exc) from None
        return result.to_dict()

    def end_answer_input(self, request_id: str) -> None:
        client = self._connect()
        try:
            client.end_answer_input(request_id=request_id)
        except (sdk.OperationError, sdk.ConnectionFailure):
            return

    def interrupt(self, request_id: str, project: Optional[str] = None) -> Dict[str, Any]:
        params: Dict[str, Any] = {"request_id": request_id}
        if project:
            params["project"] = project
        return self.call("interrupt", params)

    def command(self, argv: Sequence[str]) -> Dict[str, Any]:
        """Forward one daemon command operation with its own argument list."""
        return self.call("command", {"argv": [str(argument) for argument in argv]})
