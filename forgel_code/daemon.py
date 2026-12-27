"""Reach the Forgel daemon through its published API by means of the SDK.

Every client operation travels over the daemon's HTTP API through the project's
client library. Same-machine access needs no configuration: the library uses the
daemon recorded for the current user's engine home. When no daemon answers, the
client's one local life-cycle call brings one up and the request is tried once
more; when none can be made available the failure is reported promptly with what
failed and what to do next.
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any, Dict, List, Mapping, Optional, Sequence

import sdk

from .engine import Engine, EngineError, _structured_message, parse_json_object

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
        self._connect_lock = threading.RLock()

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
        with self._connect_lock:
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
        with self._connect_lock:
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
        with self._connect_lock:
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

    def work_events(self, project: Optional[str] = None) -> "sdk.WorkEventStream":
        """Open the daemon's live work-event feed for one project or all."""
        client = self._connect()
        return client.work_events(project=project)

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
        """Run one forwarded daemon command operation and return its answer.

        The daemon's command operation streams the command's own output and
        closes with a result carrying only its exit code. The answer the owner
        saw before is that output, and a command that reports failure through
        its exit code or its answer envelope is reported as the same structured
        failure the engine gave before.
        """
        params = {"argv": [str(argument) for argument in argv]}
        stream = self.stream("command", params)
        stdout: List[str] = []
        stderr: List[str] = []
        records: List[Dict[str, Any]] = []
        result: Optional[Dict[str, Any]] = None
        try:
            for item in stream:
                if isinstance(item, sdk.OutputPiece):
                    if item.channel == "stderr":
                        if item.progress is not None:
                            stderr.append(
                                json.dumps(item.progress, ensure_ascii=False)
                            )
                        elif item.text:
                            stderr.append(item.text)
                        continue
                    if item.progress is not None:
                        records.append(dict(item.progress))
                    elif item.text:
                        stdout.append(item.text)
                    continue
                if isinstance(item, sdk.OperationResult):
                    result = item.to_dict()
                    break
            else:
                raise self.failure(
                    "the command ended without a structured outcome",
                    {"code": "malformed_reply"},
                    1,
                )
        except sdk.OperationError as exc:
            raise self.operation_error("command", exc) from None
        except sdk.ConnectionFailure as exc:
            raise self.connection_error(exc) from None
        finally:
            try:
                stream.close()
            except Exception:  # pragma: no cover - stream already closed
                pass
        return self._command_answer(
            records, "".join(stdout), "".join(stderr), result
        )

    def _command_answer(
        self,
        records: List[Dict[str, Any]],
        stdout: str,
        stderr: str,
        result: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """The command's own answer envelope from its streamed output."""
        envelope: Optional[Dict[str, Any]] = None
        for record in records:
            if "ok" in record:
                envelope = record
                break
        if envelope is None and records:
            envelope = records[0]
        unreadable: Optional[EngineError] = None
        if envelope is None and stdout.strip():
            try:
                envelope = parse_json_object(stdout)
            except EngineError as exc:
                unreadable = exc
        exit_code = 0
        if isinstance(result, dict):
            raw_code = result.get("exit_code")
            if isinstance(raw_code, int):
                exit_code = raw_code
            elif isinstance(raw_code, str) and raw_code.strip().lstrip("-").isdigit():
                exit_code = int(raw_code.strip())
        if exit_code != 0:
            error = envelope.get("error") if isinstance(envelope, dict) else None
            if error is not None:
                message = _structured_message(error)
                fields: Optional[Dict[str, Any]] = (
                    error if isinstance(error, dict) else None
                )
            else:
                message = (
                    stderr.strip()
                    or stdout.strip()
                    or "command exited with code %d" % exit_code
                )
                fields = None
            raise self.failure(message, fields, exit_code)
        if envelope is None:
            message = (
                unreadable.message
                if unreadable is not None
                else "the command printed no output"
            )
            raise self.failure(message, None, 1)
        if envelope.get("ok") is False:
            error = envelope.get("error")
            if error is not None:
                message = _structured_message(error)
            else:
                message = (
                    stderr.strip()
                    or stdout.strip()
                    or "the command reported ok=false"
                )
            raise self.failure(
                message, error if isinstance(error, dict) else None, 1
            )
        return envelope
