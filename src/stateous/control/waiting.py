"""`WaitingClaims`: claims that wait for a task, woken by "task ready".

The control plane calls `ready(state)` after the commit that makes a task of `state`
claimable, on any thread. Each claim that waits for that state wakes in its own event
loop and claims again. A task reserved for a holder wakes only the claims of that holder.
`close()` wakes them all, for a server that stops."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Callable, Collection, Generator, Mapping
from contextlib import contextmanager


class WaitingClaims:
    """The claims that wait now, by the states they claim."""

    def __init__(
        self,
        subscribe: Callable[
            [Callable[[str, Mapping[str, str], str | None], None]], Callable[[], None]
        ]
        | None = None,
    ) -> None:
        """`subscribe` is a control plane's `on_task_ready` with `reserved=True`. The set
        hears "ready" only while a claim waits, so an app that is made and dropped leaves nothing
        behind."""
        self.subscribe = subscribe
        self._unsubscribe: Callable[[], None] | None = None
        # Reentrant: a signal handler can call `close` on the thread that is inside
        # `waiting` now.
        self._lock = threading.RLock()
        self._waiting: list[
            tuple[
                frozenset[str],
                dict[str, str],
                str | None,
                asyncio.AbstractEventLoop,
                asyncio.Event,
            ]
        ] = []
        self.closed = False
        """True after `close()`: a new wait ends at once."""

    def ready(self, state: str, labels: Mapping[str, str], reserved_for: str | None = None) -> None:
        """A task of `state`, of a token with `labels`, can be claimed: wake each claim
        that waits for that state with labels that the token has. A task reserved for a
        holder (`reserved_for`) wakes only the claims of that holder."""
        with self._lock:
            woken = [
                (loop, event)
                for states, wanted, holder, loop, event in self._waiting
                if state in states
                and all(labels.get(k) == v for k, v in wanted.items())
                and (reserved_for is None or reserved_for == holder)
            ]
        for loop, event in woken:
            _wake(loop, event)

    def close(self) -> None:
        """Wake every claim that waits, and end each later wait at once."""
        with self._lock:
            self.closed = True
            woken = [(loop, event) for _, _, _, loop, event in self._waiting]
        for loop, event in woken:
            _wake(loop, event)

    @contextmanager
    def waiting(
        self,
        states: Collection[str],
        labels: Mapping[str, str] | None = None,
        *,
        holder: str | None = None,
    ) -> Generator[asyncio.Event]:
        """An event that a "ready" of one of `states`, with each of `labels`, sets,
        while the block runs; a task reserved for another holder than `holder` does not
        set it. Enter it before the claim, so a task that comes between
        the claim and the wait is not missed."""
        event = asyncio.Event()
        entry = (frozenset(states), dict(labels or {}), holder, asyncio.get_running_loop(), event)
        with self._lock:
            self._waiting.append(entry)
            if self.subscribe is not None and self._unsubscribe is None:
                self._unsubscribe = self.subscribe(self.ready)
            if self.closed:
                event.set()
        try:
            yield event
        finally:
            with self._lock:
                self._waiting.remove(entry)
                if not self._waiting and self._unsubscribe is not None:
                    self._unsubscribe()
                    self._unsubscribe = None


def _wake(loop: asyncio.AbstractEventLoop, event: asyncio.Event) -> None:
    with contextlib.suppress(RuntimeError):  # a closed loop: no one waits there any more
        loop.call_soon_threadsafe(event.set)
