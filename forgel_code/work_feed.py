"""Subscribe to the daemon's live work-event feed.

The daemon's published API delivers the progress of running work as one live
subscription: an acknowledgement, one snapshot of every project in scope and
then the work events as they happen. The subscription is restored by the
client library after a lost connection, and each fresh subscription starts
again with its acknowledgement and a fresh snapshot, so this reader only turns
what the stream delivers into items the session applies on its own thread.

The feed never drives the UI itself: it queues what the daemon delivered and
the session applies the queue while it composes its screen, so the running
answer stream and the work-event feed never race for the session state.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, List, Optional, Tuple

import sdk

from .daemon import Daemon
from .engine import EngineError

# What one queued item of the feed is.
RESET = "reset"
SNAPSHOT = "snapshot"
EVENT = "event"
FAILURE = "failure"


class WorkFeed:
    """One live work-event subscription read on its own thread."""

    def __init__(
        self,
        daemon: Daemon,
        project: Optional[str] = None,
        stamp: Optional[Callable[[], int]] = None,
    ) -> None:
        self.daemon = daemon
        self.project = project
        self._stamp = stamp
        self._items: List[Tuple[str, Any, Optional[int]]] = []
        self._items_lock = threading.Lock()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._stream: Optional[Any] = None
        self._thread: Optional[threading.Thread] = None

    # -- lifecycle ------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            stream = self._stream
            self._stream = None
        if stream is not None:
            stop = getattr(stream, "stop", None) or getattr(stream, "close", None)
            if callable(stop):
                try:
                    stop()
                except Exception:  # pragma: no cover - the stream is already gone
                    pass

    def join(self, timeout: Optional[float] = None) -> None:
        thread = self._thread
        if (
            thread is not None
            and thread is not threading.current_thread()
            and thread.is_alive()
        ):
            thread.join(timeout)

    def drain(self) -> List[Tuple[str, Any, Optional[int]]]:
        """Every item the feed has delivered since the last drain.

        Each item carries the work position the session held when the daemon
        delivered it, so the session can tell a report observed before its
        work settled from one observed after the settle.
        """
        with self._items_lock:
            drained = list(self._items)
            self._items.clear()
        return drained

    # -- reading --------------------------------------------------------

    def _put(self, kind: str, payload: Any) -> None:
        if self._stop.is_set():
            return
        observed = self._stamp() if self._stamp is not None else None
        with self._items_lock:
            self._items.append((kind, payload, observed))

    def _run(self) -> None:
        stream: Optional[Any] = None
        try:
            stream = self.daemon.work_events(self.project)
            with self._lock:
                self._stream = stream
            if self._stop.is_set():
                return
            for item in stream:
                if self._stop.is_set():
                    break
                if isinstance(item, sdk.SubscriptionAcknowledgement):
                    # A fresh subscription starts a fresh state: nothing from
                    # an earlier subscription is carried over to it.
                    self._put(RESET, None)
                elif isinstance(item, sdk.ProjectState):
                    self._put(SNAPSHOT, item.to_dict())
                elif isinstance(item, sdk.WorkEvent):
                    self._put(EVENT, item.to_dict())
        except sdk.OperationError as exc:
            self._put(FAILURE, self.daemon.operation_error("events", exc))
        except sdk.ConnectionFailure as exc:
            self._put(FAILURE, self.daemon.connection_error(exc))
        except EngineError as exc:
            self._put(FAILURE, exc)
        except Exception as exc:  # pragma: no cover - defensive boundary
            self._put(
                FAILURE,
                self.daemon.failure(
                    "the work-event stream failed: %s" % exc,
                    {"code": "operation_error"},
                ),
            )
        finally:
            with self._lock:
                self._stream = None
            if stream is not None:
                stop = getattr(stream, "stop", None) or getattr(stream, "close", None)
                if callable(stop):
                    try:
                        stop()
                    except Exception:  # pragma: no cover - already closed
                        pass
