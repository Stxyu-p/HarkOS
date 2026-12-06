"""Thread-safe ProgressBus with ring buffer, monotonic seq, and sync/async SSE push.

Designed for zero-polling real-time progress delivery:
- Ring buffer (default 200 events) with monotonically increasing `seq`.
- `poll(since)` for simple REST catch-up.
- `wait_for_events(since, timeout)` for sync WSGI/thread SSE streams via `threading.Condition`.
- `subscribe()` returning a dual sync/async `ProgressSubscription` with instant wake via
  `queue.Queue` (sync) and `asyncio.Queue` + `loop.call_soon_threadsafe` (async).
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
import queue
import threading
import time
from typing import Any, AsyncIterator, Callable, Iterator, Optional


@dataclass(frozen=True)
class ProgressEvent:
    """Immutable progress event emitted onto a ProgressBus."""

    seq: int
    ts: float
    kind: str
    step: str
    detail: str = ""
    pct: Optional[float] = None
    status: str = "working"
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "ts": self.ts,
            "kind": self.kind,
            "step": self.step,
            "detail": self.detail,
            "pct": self.pct,
            "status": self.status,
            "meta": dict(self.meta),
        }


def _put_drop_oldest_sync(q: queue.Queue[dict[str, Any]], item: dict[str, Any]) -> None:
    try:
        q.put_nowait(item)
    except queue.Full:
        try:
            q.get_nowait()
        except queue.Empty:
            pass
        try:
            q.put_nowait(item)
        except queue.Full:
            pass


def _put_drop_oldest_async(q: asyncio.Queue[dict[str, Any]], item: dict[str, Any]) -> None:
    try:
        q.put_nowait(item)
    except asyncio.QueueFull:
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            pass
        try:
            q.put_nowait(item)
        except asyncio.QueueFull:
            pass


class ProgressSubscription:
    """Live subscription handle supporting both sync `.get()` and async `await .aget()`."""

    def __init__(
        self,
        bus: "ProgressBus",
        *,
        maxsize: int = 200,
        loop: Optional[asyncio.AbstractEventLoop] = None,
    ) -> None:
        self._bus = bus
        self._maxsize = max(1, int(maxsize))
        self._sync_q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=self._maxsize)
        self._loop: Optional[asyncio.AbstractEventLoop] = loop
        self._async_q: Optional[asyncio.Queue[dict[str, Any]]] = (
            asyncio.Queue(maxsize=self._maxsize) if loop is not None else None
        )
        self._closed = False

    def _ensure_async_queue(self) -> asyncio.Queue[dict[str, Any]]:
        running = asyncio.get_running_loop()
        if self._async_q is None:
            self._loop = running
            self._async_q = asyncio.Queue(maxsize=self._maxsize)
            # Drain any already-buffered items from the sync queue into the async queue.
            while True:
                try:
                    item = self._sync_q.get_nowait()
                except queue.Empty:
                    break
                _put_drop_oldest_async(self._async_q, item)
        return self._async_q

    def _deliver(self, event: dict[str, Any]) -> None:
        if self._closed:
            return
        _put_drop_oldest_sync(self._sync_q, event)
        aq = self._async_q
        loop = self._loop
        if aq is not None and loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(_put_drop_oldest_async, aq, event)
            except RuntimeError:
                pass

    def get(self, timeout: Optional[float] = None) -> dict[str, Any]:
        """Block synchronously until the next event arrives (raises queue.Empty on timeout)."""
        return self._sync_q.get(timeout=timeout)

    async def aget(self, timeout: Optional[float] = None) -> dict[str, Any]:
        """Await the next event without polling (raises asyncio.TimeoutError on timeout)."""
        aq = self._ensure_async_queue()
        if timeout is None:
            return await aq.get()
        return await asyncio.wait_for(aq.get(), timeout=timeout)

    def iter_sync(self, timeout: Optional[float] = None) -> Iterator[dict[str, Any]]:
        """Yield events synchronously until closed or timeout expires."""
        while not self._closed:
            try:
                yield self.get(timeout=timeout)
            except queue.Empty:
                break

    def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        return self._aiter_impl()

    async def _aiter_impl(self) -> AsyncIterator[dict[str, Any]]:
        while not self._closed:
            yield await self.aget()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._bus._remove_subscription(self)

    unsubscribe = close

    def __enter__(self) -> "ProgressSubscription":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    async def __aenter__(self) -> "ProgressSubscription":
        self._ensure_async_queue()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


class ProgressBus:
    """Thread-safe monotonic progress event bus with bounded ring buffer and live subscribers."""

    def __init__(self, max_events: int = 200) -> None:
        self._max_events = max(1, int(max_events))
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._events: deque[ProgressEvent] = deque(maxlen=self._max_events)
        self._seq: int = 0
        self._subscriptions: list[ProgressSubscription] = []
        self._callbacks: list[Callable[[dict[str, Any]], None]] = []

    @property
    def latest_seq(self) -> int:
        with self._lock:
            return self._seq

    @property
    def max_events(self) -> int:
        return self._max_events

    def emit(
        self,
        kind: str,
        step: str,
        detail: str = "",
        pct: Optional[float] = None,
        status: str = "working",
        meta: Optional[dict[str, Any]] = None,
    ) -> ProgressEvent:
        """Append a new progress event and wake all sync/async listeners immediately."""
        clamped_pct: Optional[float] = None
        if pct is not None:
            clamped_pct = max(0.0, min(100.0, float(pct)))

        with self._cond:
            self._seq += 1
            ev = ProgressEvent(
                seq=self._seq,
                ts=time.time(),
                kind=str(kind or "info"),
                step=str(step or ""),
                detail=str(detail or ""),
                pct=clamped_pct,
                status=str(status or "working"),
                meta=dict(meta) if isinstance(meta, dict) else {},
            )
            self._events.append(ev)
            payload = ev.to_dict()
            subs = list(self._subscriptions)
            callbacks = list(self._callbacks)
            self._cond.notify_all()

        for sub in subs:
            sub._deliver(payload)
        for cb in callbacks:
            try:
                cb(payload)
            except Exception:
                pass
        return ev

    def poll(self, since: int = 0, limit: Optional[int] = None) -> list[dict[str, Any]]:
        """Return buffered events with `seq > since` in ascending order."""
        since_int = int(since or 0)
        with self._lock:
            out = [ev.to_dict() for ev in self._events if ev.seq > since_int]
        if limit is not None and limit >= 0:
            return out[: int(limit)]
        return out

    def wait_for_events(self, since: int = 0, timeout: float = 15.0) -> list[dict[str, Any]]:
        """Block until at least one event with `seq > since` exists or *timeout* elapses."""
        since_int = int(since or 0)
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._cond:
            while True:
                ready = [ev.to_dict() for ev in self._events if ev.seq > since_int]
                if ready:
                    return ready
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return []
                self._cond.wait(timeout=remaining)

    def subscribe(
        self,
        callback: Optional[Callable[[dict[str, Any]], None]] = None,
        *,
        since: Optional[int] = None,
        maxsize: int = 200,
    ) -> ProgressSubscription | Callable[[], None]:
        """Subscribe to live events.

        - With *callback*: registers a sync callback and returns an `unsubscribe()` function.
        - Without *callback*: returns a `ProgressSubscription` supporting `.get()` and `await .aget()`.
        """
        if callback is not None:
            replay: list[dict[str, Any]] = []
            with self._lock:
                if since is not None:
                    replay = [ev.to_dict() for ev in self._events if ev.seq > int(since)]
                self._callbacks.append(callback)
            for item in replay:
                try:
                    callback(item)
                except Exception:
                    pass

            def _unsub() -> None:
                with self._lock:
                    try:
                        self._callbacks.remove(callback)
                    except ValueError:
                        pass

            return _unsub

        loop: Optional[asyncio.AbstractEventLoop]
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        sub = ProgressSubscription(self, maxsize=maxsize, loop=loop)
        with self._lock:
            replay = [ev.to_dict() for ev in self._events if ev.seq > int(since)] if since is not None else []
            self._subscriptions.append(sub)
        for item in replay:
            sub._deliver(item)
        return sub

    def _remove_subscription(self, sub: ProgressSubscription) -> None:
        with self._lock:
            try:
                self._subscriptions.remove(sub)
            except ValueError:
                pass

    def clear(self) -> None:
        """Clear buffered events (keeps monotonic seq counter intact)."""
        with self._lock:
            self._events.clear()


PROGRESS_BUS = ProgressBus()
