"""The engine: tokens, events and tasks of one compiled workflow.

Each public call is one transaction. The ledger entries and the rows they explain
(the token, its tasks, its timers, its memory) commit together, or not at all. When
Postgres stops a call for a deadlock, the call runs once more (`_retried`).

How a call ends:
- A malformed request raises and records nothing: an unknown token or task, or a
  payload or a context that breaks its schema.
- An event that cannot move the token is recorded as `event_rejected`. Then the
  call raises `EventNotAllowed` or `TokenNotActive`.
- All else is recorded, and the call returns.

A token starts at START and leaves it at once, on `__started__`, along the one
transition whose guard holds on its starting context. When it enters END, it is
completed. It keeps the state it came from, so the history shows how it ended.

A parallel state's work is its child workflows (see the docs,
Concepts > Parallel and nested work). Entering it
starts one child token for each, in the same transaction. When a child ends, the
same transaction checks the parent's join, and fires `joined` on the parent when
the join is met. When the parent leaves the state, its live children are cancelled.
A child has the lock of its top token, so a parent and its children change together.
"""

from __future__ import annotations

import functools
import json
import logging
import re
from collections.abc import Callable, Collection, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, ParamSpec, TypeVar, cast, overload

from sqlalchemy.exc import DBAPIError, IntegrityError

from stateous.control.capacity import Limit, checked_limits
from stateous.control.errors import (
    AttemptOver,
    ChildToken,
    ControlPlaneError,
    EventNotAllowed,
    Forbidden,
    InvalidArgument,
    InvalidContext,
    InvalidPayload,
    InvalidTokenId,
    NoHolder,
    NoHolderLost,
    TaskNotFound,
    TaskNotHeld,
    TokenLive,
    TokenNotActive,
    TokenNotFound,
)
from stateous.control.graph import (
    END,
    ERROR,
    HOLDER_BACK,
    HOLDER_LOST,
    HOLDER_QUIET,
    JOINED,
    OWN_EVENTS,
    RUN_LIMIT,
    START,
    STARTED,
    TIMEOUT,
    Graph,
    TransitionSpec,
)
from stateous.control.scope import digest_of, public_id
from stateous.control.store import Store, Transaction, tables
from stateous.control.store.store import EVENT_CLAIM, has_labels
from stateous.control.views import LockState, ReleaseAll, TaskRef
from stateous.model.durations import duration_problem, parse_duration
from stateous.model.guards import GuardInput, evaluate
from stateous.model.lock_keys import MAX_LOCK_KEY, LockKeyError, render_key
from stateous.model.wire import EventRecord, Outcome, Schedule, TaskGrant
from stateous.model.workflow import MAX_TOKEN_ID

log = logging.getLogger("stateous.engine")

DEFAULT_LEASE = timedelta(minutes=2)
"""How long a claimed task stays with its supervisor without a heartbeat."""
DEFAULT_QUIET_AFTER = timedelta(minutes=15)
"""How long a holder may make no contact before its tokens get `holder_quiet`, when a
state sets no `quiet_after`."""

ENDED = ("completed", "failed", "cancelled")
"""A token in one of these statuses never moves again."""

TOKEN_ID_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}"
"""A token id: a letter or digit, then up to 127 letters, digits, `.`, `_` or `-`."""
KEY_LENGTH = 256
NOTE_LENGTH = 500
MEMORY_KEY_LENGTH = 128
MOST_RESET_EVENTS = 64
"""The most events that one `reset_counts` names."""
SUPERVISOR_LENGTH = 256
HOLDER_PATTERN = r"[A-Za-z0-9._:-]{1,128}"
"""A holder id that an app's `holder_of` returns: 1 to 128 letters, digits, `.`, `_`, `:` or `-`."""
MAX_HOLDER = 128
REQUEST_PATTERN = r"[A-Za-z0-9._-]{1,64}"
"""A claim's request id: 1 to 64 letters, digits, `.`, `_` or `-`."""
MOST_TOKENS = 1000
"""The most tokens that one listing returns."""
WORKED_ON = ("claimed", "waiting")
"""A task in one of these statuses is still worked on: by its supervisor, or outside."""
TRY_AGAIN = frozenset({"40P01", "40001"})
"""The SQLSTATEs of a deadlock and of a serialization failure. Postgres stops one
transaction of a deadlock; a public call that it stops runs once more."""

_P = ParamSpec("_P")
_R = TypeVar("_R")


def utcnow() -> datetime:
    return datetime.now(UTC)


def _retried(call: Callable[_P, _R]) -> Callable[_P, _R]:
    """Run a public call once more when the database stops it for a deadlock or a
    serialization failure. Its transaction rolled back, so nothing is applied twice.
    Any other error, and a second deadlock, go to the caller."""

    @functools.wraps(call)
    def once_more(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        try:
            return call(*args, **kwargs)
        except DBAPIError as error:
            if getattr(error.orig, "sqlstate", None) not in TRY_AGAIN:
                raise
            log.warning("the database stopped %s for a deadlock; trying once more", call.__name__)
        return call(*args, **kwargs)

    return once_more


@dataclass(frozen=True)
class Token:
    token: str
    state: str
    status: str
    visit: int
    context: dict[str, Any]
    entered_at: datetime
    parent: str | None = None
    """The token whose parallel state started this one; None for a top token."""
    labels: dict[str, str] = field(default_factory=dict[str, str])
    """The token's labels: fixed at start; a child token has its parent's."""
    holder: str | None = None
    """Who holds the token's task now (claimed or waiting); None when no one does."""
    locks: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    """The locks the token holds or waits for: `{name, key, position}`."""


@dataclass(frozen=True)
class HistoryEntry:
    seq: int
    at: datetime
    kind: str
    data: dict[str, Any]


@dataclass(frozen=True)
class TaskInfo:
    """What an authorizer needs to know of a task: its token (public id), the token's
    labels, the task's state as a claim names it (`@event:<name>` for a collector
    task), and the holder of that task (for a reserved task, the holder it is reserved
    for)."""

    token: str
    labels: dict[str, str]
    state: str
    holder: str | None


Check = Callable[[dict[str, str], str, str | None, str | None], None]
"""An authorizer's check of a token: `check(labels, token, state, holder)` raises
`Forbidden` to refuse. `state` is None for a purge."""


@dataclass(frozen=True)
class Fired:
    token: Token
    duplicate: bool = False


@dataclass(frozen=True)
class Purged:
    """What `purge` deleted."""

    token: str
    """The id that the purge named."""
    purged: int
    """How many tokens it deleted: the token and each of its children, of every visit.
    0 when there was no such token, for example because it was purged before."""


@dataclass(frozen=True)
class RecordedGraph:
    """The graph that the database has on record (`Engine.record_graph`)."""

    structure: str
    checksum: str


@dataclass(frozen=True)
class _Refusal:
    """Why an event cannot move a token."""

    reason: str
    fail: bool = False
    """True: the token cannot go on at all (two guards hold). It fails."""
    error: type[ControlPlaneError] = EventNotAllowed
    """What a caller's refused event raises: `InvalidContext` for a lock key."""


class Engine:
    """Routes the events of one compiled workflow, over one store."""

    def __init__(
        self,
        store: Store,
        graph: Graph,
        *,
        clock: Callable[[], datetime] = utcnow,
        lease: timedelta = DEFAULT_LEASE,
        quiet_after: timedelta = DEFAULT_QUIET_AFTER,
        scope_keys: Sequence[str] = (),
    ) -> None:
        self.store = store
        self.scope_keys = tuple(scope_keys)
        """The label keys of the plane's scope: the capacity locks are kept for each scope."""
        self.graph = graph
        self.clock = clock
        """The time of each transaction. Tests give a clock that they move by hand."""
        self.lease = lease
        self.quiet_after = quiet_after
        """How long a holder may make no contact when its state sets no `quiet_after`."""
        self.graphs: dict[str, Graph] = {graph.name: graph}
        """The main workflow and each child workflow, by name."""
        for name in graph.workflows:
            self.graphs[name] = graph.child(name)

    lost = False
    """The engine alone never loses its database: `ControlPlane.lost` tracks the hold."""

    @property
    def document(self) -> dict[str, Any]:
        """The graph document of the main workflow."""
        return self.graph.document

    @overload
    def on_task_ready(
        self, callback: Callable[[str, Mapping[str, str]], None], *, reserved: Literal[False] = ...
    ) -> Callable[[], None]: ...

    @overload
    def on_task_ready(
        self,
        callback: Callable[[str, Mapping[str, str], str | None], None],
        *,
        reserved: Literal[True],
    ) -> Callable[[], None]: ...

    def on_task_ready(
        self, callback: Callable[..., None], *, reserved: bool = False
    ) -> Callable[[], None]:
        """Call `callback(state, labels)` after each commit that makes a task of
        `state` claimable; with `reserved=True`, `callback(state, labels, reserved_for)`,
        where `reserved_for` is the holder that only may claim the task (None: any
        holder). Returns the function that removes it."""
        if reserved:
            return self.store.on_ready(callback)
        return self.store.on_ready(lambda state, labels, _holder: callback(state, labels))

    def health(self) -> dict[str, Any]:
        """The workflow's name and its checksum."""
        return {"workflow": self.graph.name, "checksum": self.graph.checksum}

    # ── tokens ──────────────────────────────────────────────────────────

    @_retried
    def start(
        self,
        token: str,
        context: dict[str, Any],
        *,
        labels: Mapping[str, str] | None = None,
        start_key: tuple[str, str] | None = None,
    ) -> Token:
        """Start a token: it leaves START for the state its context leads to. To
        start a token that exists returns it, unchanged (its first labels too)."""
        given = check_labels(labels)
        if not re.fullmatch(TOKEN_ID_PATTERN, public_id(token)):
            raise InvalidTokenId(
                "a token id is a letter or digit, then up to 127 letters, digits, '.', '_' or '-'"
            )
        try:
            return self._start(token, context, given, start_key)
        except IntegrityError as error:
            if start_key is None or "start_keys" not in str(error.orig):
                raise
            # Another start with the same key committed first: now its token is found.
            return self._start(token, context, given, start_key)

    def _start(
        self,
        token: str,
        context: dict[str, Any],
        labels: dict[str, str],
        start_key: tuple[str, str] | None,
    ) -> Token:
        with self._transaction() as tx:
            if start_key is not None and (made := tx.start_key_token(*start_key)) is not None:
                return _shown(tx, self._existing(tx, made))
            row = tx.token(token)
            if start_key is not None:
                tx.add_start_key(*start_key, token)
            if row is None:
                if (taken := tx.token_folded(token)) is not None:
                    raise InvalidTokenId(
                        f"a token {public_id(taken)!r} already exists; token ids are compared "
                        "without regard to case"
                    )
                row = self._create(tx, token, context, self.graph, labels=labels)
            return _shown(tx, row)

    @_retried
    def get(self, token: str) -> Token:
        with self._transaction() as tx:
            return _shown(tx, self._existing(tx, token))

    @_retried
    def tokens(
        self,
        *,
        status: str | None = None,
        limit: int = 100,
        parent: str | None = None,
        labels: Mapping[str, str] | None = None,
        after: Token | None = None,
    ) -> list[Token]:
        """Tokens, the most recently moved first. With `parent`: only its children.
        With `labels`: only the tokens that have each of them. With `after`: only the
        tokens after that one in this order (the next page)."""
        check_limit(limit)
        wanted = check_labels(labels)
        key = None if after is None else (after.entered_at, after.token)
        with self._transaction() as tx:
            found = tx.find_tokens(status, limit, parent=parent, labels=wanted, after=key)
            held = tx.current_holders([row.token for row in found])
            locked = tx.token_locks([row.token for row in found])
            return [_token(row, held.get(row.token), locked.get(row.token)) for row in found]

    @_retried
    def history(self, token: str) -> list[HistoryEntry]:
        with self._transaction() as tx:
            self._existing(tx, token)
            return [_entry(entry) for entry in tx.entries(token)]

    # ── steering ────────────────────────────────────────────────────────

    @_retried
    def pause(self, token: str) -> Token:
        """Stop a token: it does not move, its queued task is not handed out, its
        timers stand still. Events that arrive meanwhile are held, not lost. Its
        children are paused too."""
        with self._transaction() as tx:
            row = self._existing(tx, token)
            self._refuse_child(tx, row, "pause")
            if row.status != "active":
                raise TokenNotActive(
                    f"token {public_id(token)!r} is {row.status}; "
                    "only an active token can be paused"
                )
            self._pause(tx, row)
            return _shown(tx, row)

    def _pause(self, tx: Transaction, row: tables.Token) -> None:
        row.status = "paused"
        tx.append(row.token, "paused")
        for child in self._children(tx, row):
            if child.status == "active":
                self._pause(tx, child)

    @_retried
    def resume(self, token: str) -> Token:
        """Let a paused token move again, and its children too. Their timers get the
        paused time back. Then the events that the token and its children held apply
        in the order they arrived; those that no longer fit are dropped and recorded.
        A child's event can meet a join, and move the parent."""
        with self._transaction() as tx:
            row = self._existing(tx, token)
            self._refuse_child(tx, row, "resume")
            if row.status != "paused":
                raise TokenNotActive(
                    f"token {public_id(token)!r} is {row.status}; "
                    "only a paused token can be resumed"
                )
            self._resume(tx, row)
            return _shown(tx, row)

    def _resume(self, tx: Transaction, row: tables.Token) -> None:
        """Resume the token and each paused token below it. Then apply what they all
        held, as one list in the order of arrival (see the docs,
        Concepts > Pause, resume and cancel)."""
        held: list[tuple[_Held, tables.Token]] = []
        for member in self._family(tx, row):
            if member.status != "paused":
                continue
            entries = tx.entries(member.token)
            paused_at = max((e.at for e in entries if e.kind == "paused"), default=tx.now)
            for timer in tx.pending_timers(member.token):
                # Only the part of the pause after the timer was set.
                timer.due_at += tx.now - max(paused_at, timer.set_at)
            member.status = "active"
            tx.append(member.token, "resumed")
            # its queued or reserved task, if it has one; a task that waits for a lock
            # becomes claimable when the lock is granted
            open_tasks = tx.open_tasks(member.token, kind="state")
            reserved_for = next(
                (t.reserved_for for t in open_tasks if t.status == "reserved"), None
            )
            if not any(t.status == "lock_wait" for t in open_tasks):
                tx.ready(
                    _claim_name(member, member.state),
                    member.labels,
                    token=member.token,
                    reserved_for=reserved_for,
                )
            for collector in tx.open_tasks(member.token, kind="collect"):
                if collector.status == "queued":
                    tx.ready(_collector_name(member, collector), member.labels, token=member.token)
            held.extend((event, member) for event in _held_events(entries))
        for event, member in sorted(held, key=_arrival):
            self._replay(tx, member, event)

    def _family(self, tx: Transaction, row: tables.Token) -> list[tables.Token]:
        """The token, then each child of its current state, and their children, depth
        first."""
        found = [row]
        for child in self._children(tx, row):
            found.extend(self._family(tx, child))
        return found

    def _refuse_child(
        self,
        tx: Transaction,
        row: tables.Token,
        verb: Literal["pause", "resume", "cancel", "purge"],
    ) -> None:
        """A child is part of its parent's work (see the docs, Concepts > Parallel and nested work):
        steer the top token instead. `ChildToken` names it."""
        if row.parent is None:
            return
        top = row
        while top.parent is not None and (above := tx.token(top.parent)) is not None:
            top = above
        done = {
            "pause": "paused", "resume": "resumed", "cancel": "cancelled", "purge": "purged",
        }[verb]  # fmt: skip
        raise ChildToken(
            f"token {public_id(row.token)!r} is a child of {public_id(row.parent or '')!r}: "
            f"it is part of its parent's work, and cannot be {done} on its own; "
            f"{verb} {public_id(top.token)!r} instead"
        )

    @_retried
    def cancel(self, token: str) -> Token:
        """Stop a token for good: its tasks and timers are cancelled, its children too,
        its memory is deleted, and anything it held is dropped."""
        with self._transaction() as tx:
            row = self._existing(tx, token)
            self._refuse_child(tx, row, "cancel")
            if row.status not in ("active", "paused"):
                raise TokenNotActive(
                    f"token {public_id(token)!r} is {row.status}; only an active or paused token "
                    "can be cancelled"
                )
            self._cancel(tx, row)
            return _shown(tx, row)

    def _cancel(self, tx: Transaction, row: tables.Token, **data: Any) -> None:
        """End a live token as cancelled. A paused token drops what it held. All that
        its state started stops, its children too. `data` goes in the ledger entry."""
        if row.status == "paused":
            for held in _held_events(tx.entries(row.token)):
                reason = "the token was cancelled"
                tx.append(row.token, "event_dropped", event=held.event, reason=reason)
        self._leave(tx, row, via=None, why="the parent was cancelled")
        self._end(tx, row, "cancelled", **data)

    @_retried
    def reset_counts(self, token: str, events: Sequence[str], *, key: str | None = None) -> Token:
        """Start the count of each of `events` again: from now on `count('x')` in a guard
        counts only the events `x` accepted after this call. The history keeps every earlier
        event. Nothing moves; no timer or task changes. Allowed at an active or a paused
        token, and at a child. With `key`, a second call with the same key changes nothing.
        Refused: `InvalidArgument` (an empty list, more than `MOST_RESET_EVENTS` names, a
        repeated name, a name that is not an event of the workflow or one of Stateous's own),
        `TokenNotActive`."""
        if key is not None and not 0 < len(key) <= KEY_LENGTH:
            raise InvalidPayload(f"an idempotency key is 1 to {KEY_LENGTH} characters")
        with self._transaction() as tx:
            row = self._existing(tx, token)
            if key is not None and tx.find_key(row.token, key) is not None:
                return _shown(tx, row)
            names = self._resettable(row, events)
            if row.status in ENDED:
                raise TokenNotActive(
                    f"token {public_id(row.token)!r} is {row.status}; its counts cannot be reset"
                )
            tx.append(row.token, "counts_reset", key=key, events=names)
            return _shown(tx, row)

    def _resettable(self, row: tables.Token, events: Sequence[str]) -> list[str]:
        """The names to reset, checked: 1 to `MOST_RESET_EVENTS`, no repeats, each an event
        of the token's workflow or one of Stateous's own."""
        names = list(events)
        if not names:
            raise InvalidArgument("give at least one event name to reset")
        if len(names) > MOST_RESET_EVENTS:
            raise InvalidArgument(f"at most {MOST_RESET_EVENTS} event names can be reset at once")
        if len(set(names)) != len(names):
            raise InvalidArgument("each event name may be given once")
        graph = self._graph(row)
        for name in names:
            if name == STARTED or not (graph.declares(name) or name in OWN_EVENTS):
                raise InvalidArgument(
                    f"{name!r} is not an event of the workflow {graph.name!r} "
                    "or one of Stateous's own"
                )
        return names

    @_retried
    def purge(self, token: str, *, check: Check | None = None) -> Purged:
        """Delete a token that ended, and each of its children, for good: their rows
        in every table go in one transaction, and nothing records the purge. A live
        token is refused (`TokenLive`): cancel it first, so that no routine of it
        still runs. A child is refused (`ChildToken`): purge its top token. No such
        token: nothing is deleted, so a purge can be called again. `check(labels,
        token, state, holder)` runs under the family's lock, with the token's labels, its
        id, no state and the holder of its current task; it raises to refuse."""
        with self._transaction() as tx:
            row = tx.token(token)
            if row is None:
                return Purged(public_id(token), 0)
            if check is not None:
                check(
                    dict(row.labels),
                    public_id(row.token),
                    None,
                    tx.current_holders([row.token]).get(row.token),
                )
            self._refuse_child(tx, row, "purge")
            family = self._whole_family(tx, row)
            for member in family:
                if member.status not in ENDED:
                    raise TokenLive(
                        f"token {public_id(member.token)!r} is {member.status}; cancel it "
                        "first, then purge it"
                        if member is row
                        else f"token {public_id(row.token)!r} has the child "
                        f"{public_id(member.token)!r}, which is {member.status}; cancel "
                        f"{public_id(row.token)!r} first, then purge it"
                    )
            tx.purge([member.token for member in family], family=row.token)
            log.info("purged token %s and %d child token(s)", public_id(token), len(family) - 1)
            return Purged(public_id(token), len(family))

    def _whole_family(self, tx: Transaction, row: tables.Token) -> list[tables.Token]:
        """The token, and every token below it: the children of each visit of each
        parallel state, not only those of its state now."""
        found = [row]
        for child in tx.children(row.token):
            found.extend(self._whole_family(tx, child))
        return found

    def _replay(self, tx: Transaction, row: tables.Token, held: _Held) -> None:
        """Apply one held event, or drop it and say why. An event from a task applies
        only in the state and visit of that task, with its context changes and timers,
        in this transaction. A dropped event applies none of them. `error`, `timeout`
        and `joined` that cannot apply there fail the token: no task is left to move it.
        Any other Stateous event (`holder_lost`) is only dropped (3.5, R3-4)."""
        graph = self._graph(row)
        event, payload = held.event, held.payload
        if row.status != "active":
            reason = f"token {public_id(row.token)!r} is {row.status}; it takes no events"
            tx.append(row.token, "event_dropped", event=event, reason=reason)
            return
        if held.origin is not None and held.origin != (row.state, row.visit):
            reason = "the token left the state it came from"
            tx.append(row.token, "event_dropped", event=event, reason=reason)
            return
        if held.origin is None and self._collectable(graph, row, event):
            # An event from outside or Stateous's own, with no transition now: the collector's.
            self._collect(
                tx, row, event, payload, key=None
            )  # the deferred entry holds the key (unique per token)
            return
        context = {**row.context, **held.context}
        # Each held change was checked when it arrived.
        if held.context and (errors := graph.context_errors(context)):  # pragma: no cover
            reason = "the context changes break the schema: " + "; ".join(errors)
            tx.append(row.token, "event_dropped", event=event, reason=reason)
            return
        decision = self._decide(tx, row, event, payload, context)
        if isinstance(decision, _Refusal):
            tx.append(row.token, "event_dropped", event=event, reason=decision.reason)
            if event in (ERROR, TIMEOUT, JOINED) or (decision.fail and event not in OWN_EVENTS):
                self._fail(tx, row, decision.reason)
            return
        tx.append(row.token, "event_replayed", event=event)
        self._apply(tx, row, held.context, held.schedules, context)
        self._take(tx, row, decision, event, payload, key=None)

    # ── the graph on record, for serve ──────────────────────────────────

    @_retried
    def recorded_graph(self) -> RecordedGraph | None:
        """The structure and checksum on record; None for a new database."""
        with self._transaction() as tx:
            row = tx.control_plane()
            if row.structure is None or row.checksum is None:
                return None
            return RecordedGraph(row.structure, row.checksum)

    @_retried
    def live_tokens(self) -> int:
        """How many tokens are active or paused."""
        with self._transaction() as tx:
            return tx.count_live()

    @_retried
    def record_graph(self) -> None:
        """Put this engine's graph on record."""
        with self._transaction() as tx:
            row = tx.control_plane()
            row.structure, row.checksum = self.graph.structure, self.graph.checksum

    # ── events ──────────────────────────────────────────────────────────

    @_retried
    def fire(
        self, token: str, event: str, payload: dict[str, Any] | None, *, key: str | None = None
    ) -> Fired:
        """An event from outside: a person, a program, a webhook. With `key`, a second
        delivery of the same event is answered as a duplicate, and changes nothing."""
        if key is not None and not 0 < len(key) <= KEY_LENGTH:
            raise InvalidPayload(f"an idempotency key is 1 to {KEY_LENGTH} characters")
        if problem := _not_json(payload):
            raise InvalidPayload(f"the payload of {event!r} is not JSON: {problem}")
        with self._transaction() as tx:
            row = self._existing(tx, token)
            result = self._fire(tx, row, event, payload, key)
        return _settled(result)

    def _fire(
        self,
        tx: Transaction,
        row: tables.Token,
        event: str,
        payload: dict[str, Any] | None,
        key: str | None,
    ) -> Fired | Exception:
        graph = self._graph(row)
        if key is not None and tx.find_key(row.token, key) is not None:
            return Fired(_shown(tx, row), duplicate=True)
        if row.status in ENDED:
            reason = f"token {public_id(row.token)!r} is {row.status}; it takes no events"
            return self._reject(tx, row, event, reason, TokenNotActive)
        if event in OWN_EVENTS:
            reason = f"{event!r} is Stateous's own event; only Stateous fires it"
            return self._reject(tx, row, event, reason, EventNotAllowed)
        if not graph.declares(event):
            reason = f"the workflow {graph.name!r} has no event {event!r}"
            return self._reject(tx, row, event, reason, EventNotAllowed)
        if errors := graph.payload_errors(event, payload):
            raise InvalidPayload(f"{event}: " + "; ".join(errors))
        if self._collectable(graph, row, event):
            self._collect(tx, row, event, payload, key=key)  # at a paused token too: not held
            return Fired(_shown(tx, row))
        if (refusal := self._route(tx, row, event, payload, key=key)) is not None:
            return self._reject(tx, row, event, refusal.reason, refusal.error)
        return Fired(_shown(tx, row))

    def _collectable(self, graph: Graph, row: tables.Token, event: str) -> bool:
        """Whether the collector takes `event` at the token: the workflow has one for it,
        and the token's state has no transition on it at all. A state that has a
        transition on it, with every guard missing, is the graph's: never collected."""
        return graph.collects(event) and not graph.candidates(row.state, event)

    def _collect(
        self,
        tx: Transaction,
        row: tables.Token,
        event: str,
        payload: dict[str, Any] | None,
        *,
        key: str | None,
    ) -> None:
        """Hand the event to the collector: record it, and queue a collector task of the
        token's state and visit. Nothing else changes: not the state, its visit, its
        timers or its task. A paused token's task waits for the resume to be claimed."""
        tx.append(
            row.token, "event_collected", key=key, event=event, payload=payload, state=row.state
        )
        task = tx.queue_collect_task(row.token, row.state, row.visit, event, payload)
        if row.status == "active":
            tx.ready(_collector_name(row, task), row.labels, token=row.token)

    # ── routing ─────────────────────────────────────────────────────────

    def _route(
        self,
        tx: Transaction,
        row: tables.Token,
        event: str,
        payload: dict[str, Any] | None,
        *,
        key: str | None,
        task: tables.Task | None = None,
    ) -> _Refusal | None:
        """Decide where one event leads, and record it: the heart of the engine. A
        paused token holds the event; an event from `task` is held with the state,
        visit and task it came from. Returns why the event cannot move the token, or
        None. The caller records the refusal."""
        if row.status in ENDED:  # pragma: no cover - every caller checks first
            return _Refusal(f"token {public_id(row.token)!r} is {row.status}; it takes no events")
        if row.status == "paused":
            self._hold(tx, row, event, payload, key=key, task=task)
            return None
        decision = self._decide(tx, row, event, payload, row.context)
        if isinstance(decision, _Refusal):
            if decision.fail:
                self._fail(tx, row, decision.reason)
                return None
            return decision
        self._take(tx, row, decision, event, payload, key=key)
        return None

    def _hold(
        self,
        tx: Transaction,
        row: tables.Token,
        event: str,
        payload: dict[str, Any] | None,
        *,
        key: str | None,
        task: tables.Task | None,
        changes: dict[str, Any] | None = None,
        schedules: tuple[Schedule, ...] = (),
    ) -> None:
        """Hold an event for a paused token. An event from a task is bound to the
        task's state and visit: resume drops it if the token left them. A report's
        context changes and timers are held with its event. Until resume applies or
        drops them, this ledger entry is their only record. `arrival` counts the
        events that the whole family holds, so resume applies them in that order."""
        top = row
        while top.parent is not None:
            top = self._existing(tx, top.parent)
        arrival = 1 + sum(
            len(_held_events(tx.entries(member.token))) for member in self._family(tx, top)
        )
        if task is None:
            tx.append(
                row.token, "event_deferred", key=key, event=event, payload=payload, arrival=arrival
            )
            return
        held: dict[str, Any] = {}
        if changes:
            held["context"] = changes
        if schedules:
            held["schedules"] = [schedule.to_json() for schedule in schedules]
        tx.append(
            row.token, "event_deferred", key=key, event=event, payload=payload,
            state=task.state, visit=task.visit, task=task.id, arrival=arrival, **held,
        )  # fmt: skip

    def _decide(
        self,
        tx: Transaction,
        row: tables.Token,
        event: str,
        payload: dict[str, Any] | None,
        context: dict[str, Any],
    ) -> TransitionSpec | _Refusal:
        """The transition the event takes from the token's state, with this context;
        or why there is none. A transition into a parallel state whose children cannot
        start is refused. So is one into a state whose lock key cannot be rendered, or
        whose key changed while the token holds the lock (`InvalidContext`). Changes
        nothing."""
        graph = self._graph(row)
        candidates = graph.candidates(row.state, event)
        if not candidates:
            return _Refusal(f"no transition for {event!r} from {row.state!r}")
        context, _ = _kept(graph, row.state, event, payload, context)
        counts = tx.counts(row.token)
        counts[event] = counts.get(event, 0) + 1  # count() includes the event being routed
        branches = cast("list[dict[str, Any]]", (payload or {}).get("branches", []))
        facts = GuardInput(
            context=context,
            payload=payload or {},
            counts=counts,
            branches=branches if event == JOINED else [],
        )
        matching = [c for c in candidates if c.when is not None and evaluate(c.when, facts)]
        if len(matching) > 1:
            # The compiler refuses guards that can both hold, so this is a graph file
            # from before that check. Never a silent choice: the token fails.
            targets = ", ".join(repr(c.target) for c in matching)
            return _Refusal(
                f"{event!r} from {row.state!r} matched more than one guard ({targets}); "
                "compile the workflow again, which refuses such guards",
                fail=True,
            )
        chosen = matching[0] if matching else next((c for c in candidates if c.when is None), None)
        if chosen is None:
            return _Refusal(f"no guard matched {event!r} from {row.state!r}, and no otherwise")
        if chosen.target == END:
            return chosen
        labels = cast("dict[str, str]", row.labels)
        if problem := self._lock_problem(tx, row.token, labels, graph, chosen.target, context):
            return _Refusal(problem, error=InvalidContext)
        if problem := self._cannot_enter(tx, row.token, graph, chosen.target, context, labels):
            return _Refusal(problem)
        return chosen

    def _take(
        self,
        tx: Transaction,
        row: tables.Token,
        chosen: TransitionSpec,
        event: str,
        payload: dict[str, Any] | None,
        *,
        key: str | None,
    ) -> None:
        """Move the token along the chosen transition, and record it. An event with
        `into=` first keeps its payload in the context."""
        context, field = _kept(self._graph(row), row.state, event, payload, row.context)
        if field is not None:
            row.context = context
            tx.append(row.token, "context_changed", keys=[field])
        tx.append(
            row.token, "event_accepted", key=key, event=event, payload=payload, state=row.state
        )
        tx.notify(
            row,
            "event",
            workflow=self._graph(row).name,
            event=event,
            payload=payload,
            state=chosen.target,
        )
        self._leave(tx, row, via=event, why=f"the parent left {row.state!r} on {event!r}")
        if chosen.target == END:
            self._end(tx, row, "completed")
        else:
            self._move_locks(tx, row, chosen.target)
            self._enter(tx, row, chosen.target)

    # ── tasks: the control plane's side of the supervisor ───────────────

    @_retried
    def claim(
        self,
        supervisor: str,
        states: Collection[str],
        *,
        holder: str | None = None,
        request: str | None = None,
        labels: Mapping[str, str] | None = None,
        limits: Sequence[Limit] = (),
    ) -> TaskGrant | None:
        """The oldest queued task of `states` whose token is active, now claimed by
        `supervisor` with a lease; None if there is none. `holder` is who holds the
        task from now on; None means the supervisor name.

        With `limits`: a task is granted only if every limit that matches it stays at
        or below its `max` after the grant (hard capacity, checked in the claim's
        transaction); one that a limit holds back is skipped, and a claim that no limit
        lets through answers None. Limits that disagree for one key are `InvalidArgument`.

        With `request`: the control plane keeps this id, and what the claim got, as
        the supervisor's last claim. A repeat of that claim (the same id) gets the
        same grant again, while the supervisor still holds that attempt of the task:
        the lease is renewed, and no new task is claimed. So a claim whose answer
        was lost loses no task. Else the repeat is a new claim."""
        _check_supervisor(supervisor)
        claimer = _holder(holder, supervisor)
        wanted = check_labels(labels)
        checked = checked_limits(limits)
        if request is not None:
            _check_request(request)
        with self._transaction() as tx:
            tx.clear_released(claimer, wanted)  # it claims again: the release is over
            grant = self._claim(tx, supervisor, claimer, states, request, wanted, checked)
            tx.touch_contact(claimer)  # a claim that got nothing is contact too
            return grant

    def _claim(
        self,
        tx: Transaction,
        supervisor: str,
        claimer: str,
        states: Collection[str],
        request: str | None,
        wanted: dict[str, str],
        limits: Sequence[Limit] = (),
    ) -> TaskGrant | None:
        """One claim inside the transaction `tx`: the grant, or None."""
        if not states and request is None:
            return None
        if request is not None:
            try:
                if grant := self._repeat(tx, supervisor, claimer, request, wanted):
                    return grant
            except _OtherLabels:
                return None  # the request id is a claim of other labels: no grant, no new task
        claimed = (
            tx.claim_task(supervisor, claimer, states, wanted, limits, self.scope_keys)
            if states
            else None
        )
        task = None if claimed is None else claimed[0]
        if request is not None:
            tx.remember_claim(supervisor, request, task)
        if claimed is None:
            return None
        task, reserved = claimed
        task.lease_until = tx.now + self.lease
        if task.kind == "state":
            self._start_run_limit(tx, task, claimer)
        tx.append(
            task.token, "task_claimed",
            task=task.id, supervisor=supervisor, holder=claimer, attempt=task.attempt,
            reserved=reserved,
        )  # fmt: skip
        return self._grant(tx, task, reserved=reserved)

    def _start_run_limit(self, tx: Transaction, task: tables.Task, holder: str) -> None:
        """A claim starts the attempt's run limit, if its state has one: the timer is tied
        to this attempt and counts from now."""
        row = self._existing(tx, task.token)
        limit = self._graph(row).state(task.state).run_limit
        if limit is not None:
            payload = {"holder": holder, "attempt": task.attempt}
            self._set_timer(tx, row, RUN_LIMIT, payload, parse_duration(limit), kind="run_limit")

    def _repeat(
        self,
        tx: Transaction,
        supervisor: str,
        holder: str,
        request: str,
        wanted: dict[str, str],
    ) -> TaskGrant | None:
        """The grant of the supervisor's last claim, again, if `request` repeats it, the
        supervisor still holds that attempt of the task with a lease that has not
        ended, and the task's token has each of the `wanted` labels. The lease is
        renewed. None: the claim is a new one."""
        last = tx.last_claim(supervisor)
        if last.request != request or last.task_id is None:
            return None
        task = tx.task(last.task_id)
        if (
            task is None
            or task.status != "claimed"
            or task.holder != holder
            or task.attempt != last.attempt
            or (task.lease_until is not None and task.lease_until < tx.now)
        ):
            return None
        row = tx.token(task.token)
        if row is None or any(row.labels.get(key) != value for key, value in wanted.items()):
            raise _OtherLabels
        task.lease_until = tx.now + self.lease
        first = next(
            (
                e
                for e in reversed(tx.entries(task.token))
                if e.kind == "task_claimed"
                and e.data.get("task") == task.id
                and e.data.get("attempt") == task.attempt
            ),
            None,
        )
        return self._grant(tx, task, reserved=bool(first and first.data.get("reserved")))

    @_retried
    def known_start_key(self, digest: str, key: str) -> bool:
        """Whether a start with this idempotency key, in this scope, made a token."""
        with self._transaction() as tx:
            return tx.start_key_token(digest, key) is not None

    @_retried
    def keys_for_public(self, token: str) -> list[str]:
        """The keys whose public id is `token`, in every scope."""
        with self._transaction() as tx:
            return tx.keys_for_public(token)

    @_retried
    def task_keys(self, tasks: Collection[int]) -> dict[int, str]:
        """The token key of each task; a task that is not there is left out."""
        with self._transaction() as tx:
            return tx.task_keys(tasks)

    @_retried
    def task_infos(self, tasks: Collection[int]) -> dict[int, TaskInfo]:
        """The token, labels, state and holder of each task; a task that is not there is
        left out."""
        with self._transaction() as tx:
            rows = tx.task_rows(tasks)
            return {
                task.id: TaskInfo(
                    token=public_id(token.token),
                    labels=dict(token.labels),
                    state=_collector_name(token, task)
                    if task.kind == "collect"
                    else _claim_name(token, task.state),
                    holder=task.reserved_for if task.status == "reserved" else task.holder,
                )
                for task, token in rows
            }

    @_retried
    def count_claimed(self, labels: Mapping[str, str]) -> int:
        """How many tasks are claimed now whose token has each of `labels`."""
        wanted = check_labels(labels)
        with self._transaction() as tx:
            return tx.count_claimed(wanted)

    def holder_for(self, supervisor: str) -> str:
        """The holder of a task call by `supervisor`: an engine has no `holder_of`, so the
        supervisor name."""
        return supervisor

    @_retried
    def count_holder(self, holder: str, labels: Mapping[str, str] | None = None) -> int:
        """How many tasks `holder` has now whose token has each of `labels`: claimed or
        waiting with that holder, or reserved for it."""
        wanted = check_labels(labels)
        with self._transaction() as tx:
            return tx.count_holder(holder, wanted)

    @_retried
    def report(
        self,
        task: int,
        outcome: Outcome,
        *,
        supervisor: str,
        holder: str | None = None,
        attempt: int | None = None,
    ) -> Fired:
        """The outcome of a task, from the supervisor `supervisor` that holds it
        (`holder` is the holder it reports as; None means the supervisor name). With
        `attempt` (or `outcome.attempt`): only for that attempt of the task, so a late
        report of an old attempt cannot land on a new one. The two must agree when
        both are given."""
        _check_supervisor(supervisor)
        _check_outcome(outcome)
        if attempt is not None and outcome.attempt is not None and attempt != outcome.attempt:
            raise InvalidArgument(
                f"the attempt argument ({attempt}) and the outcome's attempt "
                f"({outcome.attempt}) differ"
            )
        attempt = outcome.attempt if attempt is None else attempt
        waiting = outcome.kind == "waiting"
        with self._transaction() as tx:
            who = _holder(holder, supervisor)
            held = self._worked_task(tx, task, who, waiting=waiting, attempt=attempt)
            row = self._existing(tx, held.token)
            result = self._report(tx, row, held, outcome)
            if not isinstance(result, Exception):  # a refused outcome is no contact
                tx.touch_contact(who)
        return _settled(result)

    @_retried
    def heartbeat(
        self, supervisor: str, tasks: Collection[int], *, holder: str | None = None
    ) -> list[int]:
        """Renew the leases of the tasks that the holder (None: the supervisor name) still
        holds. Returns the
        others, sorted: the token left the state, was cancelled, or the lease ended.
        The supervisor stops the routines of those tasks."""
        _check_supervisor(supervisor)
        with self._transaction() as tx:
            caller = _holder(holder, supervisor)
            renewed = tx.renew_leases(caller, tasks, tx.now + self.lease)
            tx.touch_contact(caller)
        return sorted(set(tasks) - renewed)

    @_retried
    def note(
        self,
        task: int,
        text: str,
        *,
        supervisor: str,
        holder: str | None = None,
        attempt: int | None = None,
    ) -> None:
        """One line of progress in the token's history, from the supervisor that holds
        the task. With `attempt`: only for that attempt of the task."""
        _check_supervisor(supervisor)
        line = text.strip()
        if not 0 < len(line) <= NOTE_LENGTH:
            raise InvalidPayload(f"a note is 1 to {NOTE_LENGTH} characters")
        with self._transaction() as tx:
            who = _holder(holder, supervisor)
            held = self._worked_task(tx, task, who, waiting=False, attempt=attempt)
            tx.append(held.token, "note", task=held.id, text=line)
            tx.touch_contact(who)

    @_retried
    def set_memory(
        self,
        task: int,
        key: str,
        value: Any,
        *,
        supervisor: str,
        holder: str | None = None,
        attempt: int | None = None,
    ) -> None:
        """Save one key of the routine memory of the task's token and state, at once,
        from the supervisor that holds the task. `None` deletes the key. The history
        records the key, never the value. With `attempt`: only for that attempt of
        the task."""
        _check_supervisor(supervisor)
        if not 0 < len(key) <= MEMORY_KEY_LENGTH:
            raise InvalidPayload(f"a memory key is 1 to {MEMORY_KEY_LENGTH} characters")
        if value is not None:
            try:
                json.dumps(value, allow_nan=False)
            except (TypeError, ValueError) as error:
                raise InvalidPayload(f"the value of {key!r} is not JSON: {error}") from None
        with self._transaction() as tx:
            who = _holder(holder, supervisor)
            held = self._worked_task(tx, task, who, waiting=False, attempt=attempt)
            if held.kind == "collect":
                raise InvalidArgument(f"task {held.id} is a collector task, which has no memory")
            if value is None:
                if tx.forget(held.token, held.state, key):
                    tx.append(held.token, "memory_deleted", state=held.state, memory_key=key)
            else:
                tx.set_memory(held.token, held.state, key, value)
                tx.append(held.token, "memory_set", state=held.state, memory_key=key)
            tx.touch_contact(who)

    def _worked_task(
        self,
        tx: Transaction,
        task_id: int,
        holder: str,
        *,
        waiting: bool,
        attempt: int | None,
    ) -> tables.Task:
        """The task, if it is still worked on by `holder`; and, with `attempt`, on
        that attempt."""
        task = tx.task(task_id)
        if task is None:
            raise TaskNotFound(f"there is no task {task_id}")
        if attempt is not None and attempt != task.attempt:
            # A request for an old attempt: that attempt is over. A request for an
            # attempt that did not start: no one works on that attempt.
            over = attempt < task.attempt
            refused = AttemptOver if over else TaskNotHeld
            raise refused(f"task {task_id} is at attempt {task.attempt}, not attempt {attempt}")
        if task.status not in WORKED_ON:
            raise TaskNotHeld(f"task {task_id} is {task.status}; no one works on it now")
        if task.holder != holder:
            raise TaskNotHeld(f"task {task_id} is not held by {holder!r}")
        if waiting and task.status != "claimed":
            raise TaskNotHeld(f"task {task_id} is {task.status}; only a claimed task waits")
        return task

    def _report(
        self, tx: Transaction, row: tables.Token, task: tables.Task, outcome: Outcome
    ) -> Fired | Exception:
        if task.kind == "collect":
            return self._report_collector(tx, row, task, outcome)
        if outcome.kind == "done":
            raise InvalidArgument(
                "'done' is the report of a collector task; a state task reports an event, "
                "'waiting' or 'failed'"
            )
        if outcome.kind == "failed":
            error = outcome.error or "the routine failed, and said no more"
            self._task_failed(tx, row, task, error)
            return Fired(_shown(tx, row))
        graph = self._graph(row)
        context = {**row.context, **outcome.context}
        if errors := graph.context_errors(context):
            raise InvalidContext("the context changes break the schema: " + "; ".join(errors))
        for schedule in outcome.schedules:
            if problem := self._schedule_problem(graph, schedule):
                raise InvalidPayload(problem)
        if outcome.kind == "waiting":
            self._apply(tx, row, outcome.context, outcome.schedules, context)
            task.status, task.lease_until = "waiting", None
            self._cancel_run_limits(tx, row.token)
            tx.append(row.token, "task_waiting", task=task.id)
            return Fired(_shown(tx, row))
        event = outcome.event or ""
        emits = graph.state(task.state).emits
        if event not in emits:
            allowed = ", ".join(emits) or "nothing"
            reason = f"{task.state!r} may not emit {event!r}; it may emit: {allowed}"
            return self._reject(tx, row, event, reason, EventNotAllowed)
        if errors := graph.payload_errors(event, outcome.payload):
            raise InvalidPayload(f"{event}: " + "; ".join(errors))
        # The guards read the context with the routine's changes. Decide first: a
        # refused outcome saves none of the changes. A paused token decides too, so
        # it refuses what an active token refuses, and holds only what can apply.
        decision = self._decide(tx, row, event, outcome.payload, context)
        if isinstance(decision, _Refusal) and not decision.fail:
            return self._reject(tx, row, event, decision.reason, decision.error)
        # No idempotency key here: that key space is for a caller's `fire`. A task
        # is reported once, since `_worked_task` refuses a second report on it.
        if row.status == "paused":
            # Hold the whole outcome: resume saves its changes with its event, or
            # saves none of them. The work is done.
            self._hold(
                tx, row, event, outcome.payload, key=None, task=task,
                changes=outcome.context, schedules=outcome.schedules,
            )  # fmt: skip
            task.status, task.lease_until = "done", None
            self._cancel_run_limits(tx, row.token)
            tx.append(row.token, "task_done", task=task.id)
            return Fired(_shown(tx, row))
        self._apply(tx, row, outcome.context, outcome.schedules, context)
        refusal = self._route(tx, row, event, outcome.payload, key=None, task=task)
        if refusal is not None:
            raise RuntimeError(
                f"the decision found a transition, but routing refused: {refusal.reason}"
            )
        return Fired(_shown(tx, row))

    def _report_collector(
        self, tx: Transaction, row: tables.Token, task: tables.Task, outcome: Outcome
    ) -> Fired:
        """The report of a collector task. `done`: its context changes and timers apply to
        the token's current state and visit, at once, paused or not; later reports
        overwrite the same top-level keys. Any other outcome is a failed attempt."""
        if outcome.kind != "done":
            error = (
                outcome.error or "the collector failed, and said no more"
                if outcome.kind == "failed"
                else f"a collector reports 'done' or fails, not {outcome.kind!r}"
            )
            self._task_failed(tx, row, task, error)
            return Fired(_shown(tx, row))
        graph = self._graph(row)
        context = {**row.context, **outcome.context}
        if errors := graph.context_errors(context):
            raise InvalidContext("the context changes break the schema: " + "; ".join(errors))
        for schedule in outcome.schedules:
            if problem := self._schedule_problem(graph, schedule):
                raise InvalidPayload(problem)
        self._apply(tx, row, outcome.context, outcome.schedules, context)
        task.status, task.lease_until = "done", None
        tx.append(row.token, "task_done", task=task.id)
        return Fired(_shown(tx, row))

    def _apply(
        self,
        tx: Transaction,
        row: tables.Token,
        changes: dict[str, Any],
        schedules: tuple[Schedule, ...],
        context: dict[str, Any],
    ) -> None:
        """Save a report's context changes (`context` is the context with them), and
        set its timers. The timers are set before the outcome moves the token, so
        that leaving the state cancels them."""
        if changes:
            row.context = context
            tx.append(row.token, "context_changed", keys=sorted(changes))
        for schedule in schedules:
            after = parse_duration(schedule.after)
            self._set_timer(tx, row, schedule.event, schedule.payload, after, kind="timer")

    def _schedule_problem(self, graph: Graph, schedule: Schedule) -> str | None:
        """Why a routine's timer cannot be set on a token of `graph`, or None."""
        if problem := duration_problem(schedule.after):
            return f"a timer for {schedule.event!r}: {problem}"
        if schedule.event in OWN_EVENTS or not graph.declares(schedule.event):
            return f"a timer names {schedule.event!r}, which is not an event of {graph.name!r}"
        if errors := graph.payload_errors(schedule.event, schedule.payload):
            return f"a timer for {schedule.event!r}: " + "; ".join(errors)
        return None

    def _task_failed(
        self, tx: Transaction, row: tables.Token, task: tables.Task, error: str
    ) -> None:
        """One failed attempt, counted in `task.failures`. Queue the task again while the
        failures stay within the state's retries; then the token gets `error`. With no
        way to go on `error`, the token fails."""
        graph = self._graph(row)
        tx.append(row.token, "task_failed", task=task.id, error=error)
        task.lease_until = None
        task.failures += 1
        if task.kind == "collect":
            self._collector_failed(tx, row, task)
            return
        self._cancel_run_limits(tx, row.token)
        if task.failures <= graph.state(task.state).retries:
            task.status, task.claimed_by = "queued", None
            tx.append(row.token, "task_retrying", task=task.id, attempt=task.attempt + 1)
            tx.ready(_claim_name(row, task.state), row.labels, token=row.token)
            # The next attempt runs the routine again, and it sets its own timers.
            # The state's timeout stays: it covers every attempt.
            for timer in tx.pending_timers(row.token):
                if timer.kind == "timer":
                    timer.status = "cancelled"
            return
        task.status = "failed"
        tx.notify(row, "task_failed", workflow=graph.name, state=task.state)
        if row.status == "paused":
            # A paused token never moves or ends on its own. Hold `error`, as `_route`
            # would; resume applies it, and fails the token if it still does not fit.
            self._hold(tx, row, ERROR, None, key=None, task=task)
        elif not graph.candidates(row.state, ERROR):
            self._fail(tx, row, f"{task.state!r} failed, and has no transition on 'error': {error}")
        elif (refusal := self._route(tx, row, ERROR, None, key=None)) is not None:
            self._fail(
                tx, row, f"{task.state!r} failed, and 'error' cannot move it: {refusal.reason}"
            )

    def _collector_failed(self, tx: Transaction, row: tables.Token, task: tables.Task) -> None:
        """One failed attempt of a collector task: queue it again while the failures stay
        within the event's retries; then `collect_failed`. The token never gets `error`
        and never moves, and the state's run limit and timers are left alone."""
        event = task.event or ""
        if task.failures <= self._graph(row).collect_retries(event):
            task.status, task.claimed_by = "queued", None
            tx.append(row.token, "task_retrying", task=task.id, attempt=task.attempt + 1)
            if row.status == "active":
                tx.ready(_collector_name(row, task), row.labels, token=row.token)
            return
        task.status = "failed"
        tx.append(row.token, "collect_failed", task=task.id, event=event)

    def _cancel_run_limits(self, tx: Transaction, token: str) -> None:
        """Cancel the token's pending timers of kind `run_limit`. A no-op while none exist."""
        for timer in tx.pending_timers(token):
            if timer.kind == "run_limit":
                timer.status = "cancelled"

    def _grant(self, tx: Transaction, task: tables.Task, *, reserved: bool = False) -> TaskGrant:
        """The grant of a claimed task; `reserved`: the task was reserved for its holder
        before this claim. A child's state is named `<workflow>/<state>`, as the claim
        names it."""
        row = self._existing(tx, task.token)
        if task.kind == "collect":
            return TaskGrant(
                task=task.id,
                token=public_id(task.token),
                state=_collector_name(row, task),
                visit=task.visit,
                attempt=task.attempt,
                context=dict(row.context),
                memory={},
                entered_by=None,
                labels=dict(row.labels),
                kind="collect",
                event=task.event,
                payload=task.payload,
            )
        last = tx.last_accepted(task.token)
        # The routine gets the event's name only: a payload that the token keeps is in
        # the context, by `into=` (R1).
        entered_by = None if last is None else EventRecord(last.data["event"])
        state = _claim_name(row, task.state)
        return TaskGrant(
            task=task.id,
            token=public_id(task.token),
            state=state,
            visit=task.visit,
            attempt=task.attempt,
            context=dict(row.context),
            memory=tx.memory(task.token, task.state),
            entered_by=entered_by,
            labels=dict(row.labels),
            reserved=reserved,
        )

    # ── time ────────────────────────────────────────────────────────────

    @_retried
    def tick(self) -> int:
        """What the clock does: end the leases of tasks whose supervisors stopped
        answering, then fire each timer that is due (a timeout is one). Each in its
        own transaction, which looks again: a token that moved meanwhile is left
        alone. Then tell the tokens of a quiet holder, and of a holder that is back.
        Last, grant each free lock that still has waiters: a grant that an error or a
        crash stopped after its release. Returns how many leases ended and timers
        fired: presence events and lock grants are not counted."""
        ended = self._end_leases() + self._fire_timers()
        self._presence()
        self._grant_waiting()
        return ended

    def _end_leases(self) -> int:
        """A task whose lease ended counts as a failed attempt. Under `on_silence="wait"`
        it is silence: no failure, and the task is reserved for its holder."""
        with self._transaction() as tx:
            expired = tx.expired_leases()
        ended = 0
        for task_id in expired:
            with self._transaction() as tx:
                task = tx.task(task_id)
                if task is None or task.status != "claimed":
                    continue  # it finished meanwhile
                if not tx.end_lease(task_id):
                    continue  # a heartbeat renewed it meanwhile
                row = self._existing(tx, task.token)
                silent = (
                    task.kind == "state"
                    and self._graph(row).state(task.state).on_silence == "wait"
                    and task.holder is not None
                )
                if silent:
                    self._silent(tx, row, task)
                    ended += 1
                    continue
                who, span = task.claimed_by, _span(self.lease)
                error = f"{who} stopped answering: no heartbeat for {span}"
                self._task_failed(tx, row, task, error)
                ended += 1
        return ended

    def _silent(self, tx: Transaction, row: tables.Token, task: tables.Task) -> None:
        """A lease ended under `on_silence="wait"`: no failure. The task is reserved for
        its holder, and the run limit stops (the holder's next claim starts it again)."""
        holder = task.holder or ""
        task.claimed_by, task.lease_until = None, None
        tx.append(row.token, "task_silent", holder=holder, attempt=task.attempt)
        self._reserve(tx, row, task, holder)
        self._cancel_run_limits(tx, row.token)

    def _fire_timers(self) -> int:
        """Fire each due timer as its event, from the clock, routed as any other."""
        with self._transaction() as tx:
            due = tx.due_timers()
        fired = 0
        for timer_id in due:
            with self._transaction() as tx:
                timer = tx.timer(timer_id)
                if timer is None or timer.status != "pending" or timer.due_at > tx.now:
                    continue  # cancelled, or moved by a resume, meanwhile
                row = self._existing(tx, timer.token)
                if row.status != "active" or (row.state, row.visit) != (timer.state, timer.visit):
                    continue
                if timer.kind == "run_limit":
                    attempt = (timer.payload or {}).get("attempt")
                    if not any(
                        task.status == "claimed" and task.attempt == attempt
                        for task in tx.open_tasks(row.token, kind="state")
                    ):
                        timer.status = "cancelled"  # that attempt is over
                        continue
                    timer.status = "fired"
                    tx.append(row.token, "timer_fired", event=timer.event)
                    self._fire_own(tx, row, timer.event, dict(timer.payload or {}))
                    fired += 1
                    continue
                if timer.kind == "release":
                    payload = dict(timer.payload or {})
                    payload["holder"] = tx.current_holders([row.token]).get(
                        row.token, payload.get("holder")
                    )
                    timer.status = "fired"
                    tx.append(row.token, "timer_fired", event=timer.event)
                    self._fire_own(tx, row, HOLDER_LOST, payload)
                    fired += 1
                    continue
                timer.status = "fired"
                tx.append(row.token, "timer_fired", event=timer.event)
                if self._collectable(self._graph(row), row, timer.event):
                    self._collect(tx, row, timer.event, timer.payload, key=None)
                    fired += 1
                    continue
                refusal = self._route(tx, row, timer.event, timer.payload, key=None)
                if refusal is not None:
                    if timer.kind == "timeout":
                        self._fail(tx, row, f"{row.state!r} timed out: {refusal.reason}")
                    else:
                        tx.append(
                            row.token, "event_rejected", event=timer.event, reason=refusal.reason
                        )
                fired += 1
        return fired

    # ── release ─────────────────────────────────────────────────────────

    @_retried
    def release_holder(self, token: str, at: datetime | None = None) -> Token:
        """Fire `holder_lost` (reason `released`) at the token now; with `at`, set a
        timer that fires it then, tied to the current visit, and replace an earlier one.
        Refused: `TokenNotActive`, `NoHolder` (no task with a holder), `NoHolderLost`
        (the state takes no `holder_lost`)."""
        due = None if at is None else _release_due(at)
        with self._transaction() as tx:
            row = self._existing(tx, token)
            holder = self._releasable(tx, row)
            if due is None:
                self._fire_own(tx, row, HOLDER_LOST, {"holder": holder, "reason": "released"})
            else:
                pending = tx.release_timer(row.token)
                if pending is not None:
                    pending.status = "cancelled"
                payload = {"holder": holder, "reason": "released"}
                tx.add_timer(
                    row.token, row.state, row.visit, HOLDER_LOST, payload, due, kind="release"
                )
                tx.append(row.token, "release_set", holder=holder, at=_iso(due))
            return _shown(tx, row)

    @_retried
    def cancel_release(self, token: str) -> Token:
        """Remove the token's pending release. With none pending: nothing changes and
        nothing is recorded. The refusals are those of `release_holder`."""
        with self._transaction() as tx:
            row = self._existing(tx, token)
            holder = self._releasable(tx, row)
            pending = tx.release_timer(row.token)
            if pending is not None:
                pending.status = "cancelled"
                tx.append(row.token, "release_cancelled", holder=holder)
            return _shown(tx, row)

    def _releasable(self, tx: Transaction, row: tables.Token) -> str:
        """The holder of the token's task, when it can be released; else the refusal."""
        if row.status != "active":
            raise TokenNotActive(
                f"token {public_id(row.token)!r} is {row.status}; "
                "only an active token can be released"
            )
        holder = tx.current_holders([row.token]).get(row.token)
        if holder is None:
            raise NoHolder(f"token {public_id(row.token)!r} has no task with a holder")
        if not self._graph(row).candidates(row.state, HOLDER_LOST):
            raise NoHolderLost(
                f"state {row.state!r} of token {public_id(row.token)!r} has no "
                "transition on 'holder_lost'"
            )
        return holder

    def release_all(
        self,
        holder: str,
        labels: Mapping[str, str] | None = None,
        *,
        check: Check | None = None,
    ) -> ReleaseAll:
        """Fire `holder_lost` (reason `revoked`) at each active or paused token with a
        task that `holder` has, whose labels include `labels`. The release is
        remembered first, so a later reservation for `holder` on such a token is
        refused. Each token is fired in its own transaction. `check(...)` (see `Check`) raises
        `Forbidden` to refuse a token: it is listed in `refused` and left as it is. A
        token whose state takes no `holder_lost` is listed in `skipped`."""
        check_release_holder(holder)
        wanted = check_labels(labels)
        with self._transaction() as tx:
            tx.add_released(holder, wanted)
            tasks = tx.holder_tasks(holder)
            seen = tx.task_labels([task.id for task in tasks])
            keys = dict.fromkeys(
                task.token for task in tasks if has_labels(seen.get(task.id, {}), wanted)
            )
        found: dict[str, list[str]] = {"released": [], "skipped": [], "refused": []}
        for key in keys:
            outcome = self._release_one(key, holder, check)
            if outcome is not None:
                found[outcome].append(public_id(key))
        return ReleaseAll(
            released=tuple(found["released"]),
            skipped=tuple(found["skipped"]),
            refused=tuple(found["refused"]),
        )

    @_retried
    def _release_one(
        self, token: str, holder: str, check: Check | None
    ) -> Literal["released", "skipped", "refused"] | None:
        """One token of `release_all`, read again under its lock. None: it moved on, or
        `holder` no longer has its task."""
        with self._transaction() as tx:
            row = tx.token(token)
            if row is None or row.status not in ("active", "paused"):
                return None
            if not self._held_by(tx, row, holder):
                return None
            if check is not None:
                try:
                    check(dict(row.labels), public_id(row.token), row.state, holder)
                except Forbidden:
                    return "refused"
            if not self._graph(row).candidates(row.state, HOLDER_LOST):
                return "skipped"
            self._fire_own(tx, row, HOLDER_LOST, {"holder": holder, "reason": "revoked"})
            return "released"

    # ── presence ────────────────────────────────────────────────────────

    def _presence(self) -> int:
        """`holder_back` for each token told that its holder is quiet, whose holder made
        contact since; then `holder_quiet` for each token whose holder has made none for
        its state's `quiet_after`. One token in each transaction, read again under its
        lock. Collector tasks raise neither (they are not state tasks)."""
        return self._holders_back() + self._holders_quiet()

    def _holders_back(self) -> int:
        with self._transaction() as tx:
            marks = tx.back_marks()
        fired = 0
        for holder, token, _ in marks:
            with self._transaction() as tx:
                row = tx.token(token)
                again = [m for m in tx.back_marks(token=token) if m[0] == holder]
                if not again:
                    continue  # it was handled meanwhile
                since = again[0][2]
                tx.delete_mark(holder, token)
                if row is None or row.status != "active" or not self._held_by(tx, row, holder):
                    continue  # the token moved on, or another holder has its task now
                payload = {"holder": holder, "quiet_since": _iso(since)}
                self._fire_own(tx, row, HOLDER_BACK, payload)
                fired += 1
        return fired

    def _holders_quiet(self) -> int:
        with self._transaction() as tx:
            candidates = tx.quiet_candidates(before=tx.now - self._shortest_quiet_after())
        fired = 0
        for token in dict.fromkeys(token for token, *_ in candidates):
            with self._transaction() as tx:
                row = tx.token(token)
                if row is None or row.status != "active":
                    continue
                spec = self._graph(row)
                for _, state, holder, contact in tx.quiet_candidates(token=token):
                    if tx.now - contact < self._quiet_after_of(spec.state(state).quiet_after):
                        continue
                    tx.add_mark(holder, token, contact)
                    self._fire_own(
                        tx, row, HOLDER_QUIET, {"holder": holder, "since": _iso(contact)}
                    )
                    fired += 1
                    break  # one event for each token in each tick
        return fired

    def _shortest_quiet_after(self) -> timedelta:
        """The least `quiet_after` of the plane and of every state: a holder whose contact
        is newer cannot be quiet for any state."""
        spans = [self.quiet_after]
        for graph in self.graphs.values():
            spans += [
                parse_duration(spec.quiet_after)
                for spec in graph.states.values()
                if spec.quiet_after is not None
            ]
        return min(spans)

    def _quiet_after_of(self, quiet_after: str | None) -> timedelta:
        return self.quiet_after if quiet_after is None else parse_duration(quiet_after)

    def _held_by(self, tx: Transaction, row: tables.Token, holder: str) -> bool:
        """Whether the token's state task is claimed, waiting or reserved, and `holder`
        has it."""
        return tx.current_holders([row.token]).get(row.token) == holder

    def touch(self, holder: str) -> None:
        """Make now the holder's last contact, for a call that is contact but reaches
        no task: a claim that names no state."""
        with self._transaction() as tx:
            tx.touch_contact(holder)

    def holder_view(
        self, holder: str, *, digests: Collection[str] | None
    ) -> tuple[datetime | None, list[TaskRef]]:
        """The holder's last contact, one value over all scopes (None: never), and its
        tasks: claimed or waiting with it, or reserved for it. With `digests`: only the
        tasks of tokens in those scopes."""
        with self._transaction() as tx:
            contact = tx.contact(holder)
            tasks = tx.holder_tasks(holder, digests)
            refs = [
                TaskRef(
                    task=task.id,
                    token=public_id(task.token),
                    state=(
                        _collector_name(self._existing(tx, task.token), task)
                        if task.kind == "collect"
                        else _claim_name(self._existing(tx, task.token), task.state)
                    ),
                    status=cast("Literal['claimed', 'waiting', 'reserved']", task.status),
                    attempt=task.attempt,
                )
                for task in tasks
            ]
        return (None if contact is None else contact.replace(tzinfo=UTC)), refs

    def is_quiet(self, last_contact: datetime | None, tasks: Collection[TaskRef]) -> bool:
        """Whether a listed task is past its state's `quiet_after`, or the plane's:
        `now - last_contact >= quiet_after` of that task's state. No contact, or no
        task: not quiet."""
        if last_contact is None:
            return False
        now = self.clock()
        waited = (now.astimezone(UTC) if now.tzinfo else now.replace(tzinfo=UTC)) - last_contact
        for task in tasks:
            workflow, _, state = task.state.rpartition("/")
            if state.startswith(EVENT_CLAIM):
                continue  # a collector task is never quiet
            graph = self.graphs[workflow] if workflow else self.graph
            if waited >= self._quiet_after_of(graph.state(state).quiet_after):
                return True
        return False

    def _fire_own(
        self, tx: Transaction, row: tables.Token, event: str, payload: dict[str, Any]
    ) -> None:
        """One of Stateous's own events (`holder_quiet`, `holder_back`, `holder_lost`,
        `run_limit`), from the clock or a release. A paused token holds it. Else a
        transition takes it; or it is recorded as `event_dropped`, with the reason, and
        the token stays: it never fails the token, `holder_lost` included. With no
        transition on the event at all, and a collector for it, the collector takes it
        (recorded at once, even at a paused token). A state that has a transition on
        it, with every guard missing, never collects it."""
        graph = self._graph(row)
        if self._collectable(graph, row, event):
            self._collect(tx, row, event, payload, key=None)  # at a paused token too: not held
            return
        if row.status == "paused":
            self._hold(tx, row, event, payload, key=None, task=None)
            return
        if not graph.candidates(row.state, event):
            reason = f"no transition for {event!r} from {row.state!r}"
        else:
            decision = self._decide(tx, row, event, payload, row.context)
            if not isinstance(decision, _Refusal):
                self._take(tx, row, decision, event, payload, key=None)
                return
            reason = decision.reason
        tx.append(row.token, "event_dropped", event=event, reason=reason)

    # ── locks ───────────────────────────────────────────────────────────

    @_retried
    def lock_state(self, name: str, key: str, *, digest: str) -> LockState:
        """Who holds the lock `name` for `key` in the scope of `digest` (empty: no
        scope), and who waits, first in line first. An unknown lock name is
        `InvalidArgument`."""
        if not any(name in graph.locks for graph in self.graphs.values()):
            raise InvalidArgument(f"the workflow has no lock {name!r}")
        if not 0 < len(key) <= MAX_LOCK_KEY:
            raise InvalidArgument(f"a lock key is 1 to {MAX_LOCK_KEY} characters")
        with self._transaction() as tx:
            row = tx.lock_row(digest, name, key)
            queue = tx.queue(digest, name, key)
        return LockState(
            name=name,
            key=key,
            holder_token=None if row is None else public_id(row.token),
            queue=[public_id(token) for token in queue],
        )

    def _lock_problem(
        self,
        tx: Transaction,
        token: str,
        labels: Mapping[str, str],
        graph: Graph,
        state: str,
        context: dict[str, Any],
    ) -> str | None:
        """Why `token` cannot enter `state` for its lock: the key cannot be rendered
        from `labels` and `context`, or it differs from the key of the same lock that
        the token holds now. None: no lock, or the key is good."""
        name = graph.state(state).holds
        if name is None:
            return None
        try:
            key = render_key(graph.lock(name).parts, labels, context)
        except LockKeyError as error:
            return f"lock {name!r}: {error}"
        for held in tx.token_locks([token]).get(token, []):
            if held["name"] == name and held["position"] == 0 and held["key"] != key:
                return f"lock {name!r}: the key changed from {held['key']!r} to {key!r} while held"
        return None

    def _lock_key(self, row: tables.Token, name: str) -> str:
        """The token's key of the lock `name`, from its labels and context now.
        `_decide` and `_create` checked it, so it renders."""
        graph = self._graph(row)
        try:
            return render_key(
                graph.lock(name).parts, cast("dict[str, str]", row.labels), row.context
            )
        except LockKeyError as error:  # pragma: no cover - checked before the move
            raise InvalidContext(f"lock {name!r}: {error}") from None

    def _acquire(self, tx: Transaction, row: tables.Token, name: str, task: tables.Task) -> bool:
        """The token enters a state that holds `name`. It holds the lock already (a move
        between holding states), or takes it now if nobody holds it and nobody waits:
        True. Else its task waits (`lock_wait`), at the end of the queue: False."""
        scope, key = _lock_scope(row.token), self._lock_key(row, name)
        tx.lock_key_lock(scope, name, key)
        held = tx.lock_row(scope, name, key)
        if held is not None and held.token == row.token:
            return True
        if held is None and tx.first_waiting(scope, name, key) is None:
            tx.add_lock(scope, name, key, row.token)
            tx.append(row.token, "lock_acquired", fields={"lock": name, "key": key})
            return True
        task.status = "lock_wait"
        position = tx.enqueue(scope, name, key, row.token)
        tx.append(
            row.token, "lock_waiting", fields={"lock": name, "key": key, "position": position}
        )
        return False

    def _move_locks(self, tx: Transaction, row: tables.Token, target: str | None) -> None:
        """Between leaving a state and entering `target` (None: the token ends). A lock
        that `target` holds too, for the same key, is kept; every other lock of the
        token is released. The token leaves any queue: entering `target` joins it again,
        at the end. The lock-key locks are taken first, in sorted order."""
        scope = _lock_scope(row.token)
        mine = tx.token_locks([row.token]).get(row.token, [])
        kept: tuple[str, str] | None = None
        if target is not None and (name := self._graph(row).state(target).holds) is not None:
            kept = (name, self._lock_key(row, name))
        if not mine:
            return
        keys = {(entry["name"], entry["key"]) for entry in mine}
        for name, key in sorted(keys | ({kept} if kept is not None else set())):
            tx.lock_key_lock(scope, name, key)
        tx.leave_queue(row.token)
        for entry in mine:
            if entry["position"] == 0 and (entry["name"], entry["key"]) != kept:
                self._release_lock(tx, scope, entry["name"], entry["key"], row.token)

    def _release_lock(self, tx: Transaction, scope: str, name: str, key: str, token: str) -> None:
        """In the releasing transaction, which holds the token's family lock: give the
        lock up. No grant here: the engine grants it after the commit."""
        tx.lock_key_lock(scope, name, key)
        row = tx.lock_row(scope, name, key)
        if row is None or row.token != token:  # pragma: no cover - read under the key lock
            return
        tx.delete_lock(row)
        tx.append(token, "lock_released", fields={"lock": name, "key": key})
        tx.freed.append((scope, name, key))

    def _grant_freed(self, freed: list[tuple[str, str, str]]) -> None:
        """After the releasing commit, before the call returns: each freed lock goes to
        its next waiter. A grant that fails is logged, never raised: the releasing call
        committed, so it must not run again. The clock grants the lock later."""
        for scope, name, key in freed:
            self._grant_quietly(scope, name, key)

    def _grant_quietly(self, scope: str, name: str, key: str) -> bool:
        """`_grant_lock`, but an error is logged, never raised: after a releasing commit
        the call must not run again, and in the clock one key must not stop the others.
        The clock tries the lock again at its next tick."""
        try:
            return self._grant_lock(scope, name, key)
        except Exception:  # any error: the call already committed (pre-flight M25)
            log.exception("granting lock %r failed; the clock grants it", name)
            return False

    def _grant_lock(self, scope: str, name: str, key: str) -> bool:
        """Give a free lock to the first token in its queue. True when it granted. Each
        try is its own transaction, which takes the waiter's family lock first (holding
        no other lock) and the lock-key lock after it."""
        while True:
            with self._transaction() as tx:
                first = tx.first_waiting(scope, name, key)  # a read; no lock held yet
                if first is None or tx.lock_row(scope, name, key) is not None:
                    return False  # nobody waits, or it is held: its holder grants on release
                tx.lock_token(first.token)  # the one family lock of this transaction
                tx.lock_key_lock(scope, name, key)  # after the family lock, as everywhere
                again = tx.first_waiting(scope, name, key)
                if again is None or again.id != first.id or tx.lock_row(scope, name, key):
                    continue  # pragma: no cover - a race of replicas: it changed meanwhile
                waiter = tx.token(first.token)
                task = tx.lock_wait_task(first.token)
                tx.leave_queue_row(first)
                # A stale row, now deleted: the next in line. Leaving the state or
                # ending deletes the row with the task, so this is a guard.
                if waiter is None or task is None or waiter.status in ENDED:  # pragma: no cover
                    continue
                tx.add_lock(scope, name, key, first.token)
                tx.append(first.token, "lock_acquired", fields={"lock": name, "key": key})
                self._ready_after_lock(tx, waiter, task)
                return True

    def _ready_after_lock(self, tx: Transaction, waiter: tables.Token, task: tables.Task) -> None:
        """The granted task becomes claimable: reserved for the holder of the state's
        `same_holder_of` (a released holder gets no reservation, `_reserve`), or queued,
        with a ready hint while the token is active (`_resume` readies it later)."""
        spec = self._graph(waiter).state(task.state)
        task.status = "queued"
        holder = None
        if spec.same_holder_of is not None:
            holder = tx.latest_holder(waiter.token, spec.same_holder_of)
        if holder is not None:
            self._reserve(tx, waiter, task, holder, check_released=True)
        elif waiter.status == "active":
            tx.ready(_claim_name(waiter, task.state), waiter.labels, token=waiter.token)

    def _grant_waiting(self) -> int:
        """The clock: grant each free lock that still has waiters (a grant that an error
        or a crash stopped). A key whose grant fails is logged and skipped, so it never
        starves the keys after it."""
        with self._transaction() as tx:
            keys = tx.free_locks_with_waiters()
        return sum(self._grant_quietly(scope, name, key) for scope, name, key in keys)

    # ── entering, leaving, ending ───────────────────────────────────────

    def _create(
        self,
        tx: Transaction,
        token: str,
        context: dict[str, Any],
        graph: Graph,
        *,
        parent: tables.Token | None = None,
        labels: dict[str, str] | None = None,
    ) -> tables.Token:
        """A new token of `graph`'s workflow, in the state that its context leads to.
        With `parent`, it is a child of the parent's parallel state, it takes the lock
        of the parent's family, and it gets the parent's labels."""
        values = graph.with_defaults(context)
        if problem := _not_json(values):
            raise InvalidContext(f"the context is not JSON: {problem}")
        if errors := graph.context_errors(values):
            raise InvalidContext(f"{graph.name}: " + "; ".join(errors))
        chosen = self._start_transition(graph, values)
        kept = dict(parent.labels) if parent is not None else dict(labels or {})
        if chosen.target != END and (
            (problem := self._lock_problem(tx, token, kept, graph, chosen.target, values))
            or (problem := self._cannot_enter(tx, token, graph, chosen.target, values, kept))
        ):
            raise InvalidContext(problem)
        if parent is not None:
            tx.adopt(token, parent.token)
        family: dict[str, Any] = {} if parent is None else {"parent": public_id(parent.token)}
        if kept:
            family["labels"] = kept
        tx.append(token, "started", context=values, **family)
        row = tables.Token(
            token=token, state=START, status="active", visit=0, context=values,
            entered_at=tx.now,
            parent=None if parent is None else parent.token,
            workflow=None if parent is None else graph.name,
            labels=kept,
        )  # fmt: skip
        tx.add_token(row)
        tx.set_labels(token, kept)
        # Recorded as any other move: the history shows where the token began, and the
        # first state's routine is told that `__started__` brought the token there.
        tx.append(token, "event_accepted", event=STARTED, payload=None, state=START)
        if chosen.target == END:
            self._end(tx, row, "completed")
        else:
            self._enter(tx, row, chosen.target)
        return row

    def _start_transition(self, graph: Graph, context: dict[str, Any]) -> TransitionSpec:
        """The transition from START that a token of `graph` with this context takes.
        Its guards read only the context: nothing has happened yet."""
        facts = GuardInput(context=context, payload={}, counts={})
        starts = graph.starts
        matching = [t for t in starts if t.when is not None and evaluate(t.when, facts)]
        if len(matching) > 1:
            targets = ", ".join(repr(t.target) for t in matching)
            raise InvalidContext(
                f"more than one transition from START holds ({targets}); compile the "
                "workflow again, which refuses such guards"
            )
        chosen = matching[0] if matching else next((t for t in starts if t.when is None), None)
        if chosen is None:
            raise InvalidContext(
                "no transition from START holds on this context, and there is no otherwise"
            )
        return chosen

    def _cannot_enter(
        self,
        tx: Transaction,
        token: str,
        graph: Graph,
        state: str,
        context: dict[str, Any],
        labels: Mapping[str, str],
    ) -> str | None:
        """Why `token` cannot enter `state` of `graph` with this context now: a child
        that the state would start cannot start (`labels` are the children's labels).
        None: it can. These are the checks that `_create` makes, made before anything
        is recorded, down through nested parallel states."""
        spec = graph.state(state)
        if not spec.parallel:
            return None
        visit = tx.visits(token, state) + 1
        inputs = {key: context[key] for key in spec.inputs if key in context}
        for workflow in spec.parallel:
            child = child_id(token, state, visit, workflow)
            if len(public_id(child)) > MAX_TOKEN_ID:
                return (
                    f"the child {public_id(child)!r} of {state!r} would have an id longer than "
                    f"{MAX_TOKEN_ID} characters; use a shorter token id"
                )
            if tx.token_taken(child):
                return f"the child id {public_id(child)!r} is taken by another token"
            if problem := self._cannot_start(tx, child, self.graphs[workflow], inputs, labels):
                return f"the child {workflow!r} of {state!r} cannot start: {problem}"
        return None

    def _cannot_start(
        self,
        tx: Transaction,
        token: str,
        graph: Graph,
        context: dict[str, Any],
        labels: Mapping[str, str],
    ) -> str | None:
        """Why a new token `token` of `graph`, with `labels`, cannot start with this
        context; or None."""
        values = graph.with_defaults(context)
        if errors := graph.context_errors(values):
            return "its context breaks the schema: " + "; ".join(errors)
        try:
            chosen = self._start_transition(graph, values)
        except InvalidContext as error:
            return str(error)
        if chosen.target == END:
            return None
        if problem := self._lock_problem(tx, token, labels, graph, chosen.target, values):
            return problem
        return self._cannot_enter(tx, token, graph, chosen.target, values, labels)

    def _enter(self, tx: Transaction, row: tables.Token, state: str) -> None:
        """Enter `state`: queue its task, or, for a parallel state, start one child for
        each of its workflows. Set its timeout, if it has one, before the children start."""
        spec = self._graph(row).state(state)
        visit = tx.visits(row.token, state) + 1
        tx.append(row.token, "entered", state=state, visit=visit)
        row.state, row.visit, row.entered_at = state, visit, tx.now
        if not spec.parallel:
            task = tx.queue_task(row.token, state, visit)
            tx.append(row.token, "task_queued", task=task.id, state=state)
            holder = None
            if spec.same_holder_of is not None:
                holder = tx.latest_holder(row.token, spec.same_holder_of)
            if spec.holds is not None and not self._acquire(tx, row, spec.holds, task):
                pass  # it waits for the lock: the grant queues or reserves the task
            elif holder is None:  # no holder to keep it for: open to every holder
                tx.ready(_claim_name(row, state), row.labels, token=row.token)
            else:
                self._reserve(tx, row, task, holder, check_released=True)
                if (row.status, row.state, row.visit) != ("active", state, visit):
                    return  # the holder was released: `holder_lost` moved the token on
        if spec.timeout is not None:
            self._set_timer(tx, row, TIMEOUT, None, parse_duration(spec.timeout), kind="timeout")
        inputs = {key: row.context[key] for key in spec.inputs if key in row.context}
        for workflow in spec.parallel:
            if (row.status, row.state, row.visit) != ("active", state, visit):
                # A child of a hand-made graph file can end as it starts, and meet the
                # join. Then the parent has left the state: it starts no more children.
                return
            child = child_id(row.token, state, visit, workflow)
            tx.append(row.token, "branch_started", workflow=workflow, token=public_id(child))
            self._create(tx, child, inputs, self.graphs[workflow], parent=row)

    def _reserve(
        self,
        tx: Transaction,
        row: tables.Token,
        task: tables.Task,
        holder: str,
        *,
        check_released: bool = False,
    ) -> None:
        """Reserve the queued `task` for `holder`: only its claim can take it. With
        `check_released`, a holder that was released for this token's labels gets no
        reservation: the task is cancelled at once, never left open to others, and
        `holder_lost` goes to the token (held, at a paused token)."""
        if check_released and tx.released(holder, row.labels):
            task.status, task.lease_until = "cancelled", None
            tx.append(row.token, "task_cancelled", task=task.id)
            self._fire_own(tx, row, HOLDER_LOST, {"holder": holder, "reason": "revoked"})
            return
        task.status, task.reserved_for = "reserved", holder
        tx.ready(_claim_name(row, task.state), row.labels, token=row.token, reserved_for=holder)

    def _set_timer(
        self,
        tx: Transaction,
        row: tables.Token,
        event: str,
        payload: dict[str, Any] | None,
        after: timedelta,
        *,
        kind: Literal["timeout", "timer", "run_limit", "release"],
    ) -> None:
        """A timer in the token's current state and visit. Leaving the state cancels it."""
        timer = tx.add_timer(
            row.token, row.state, row.visit, event, payload, tx.now + after, kind=kind
        )
        tx.append(row.token, "timer_set", event=event, due_at=_iso(timer.due_at))

    def _leave(self, tx: Transaction, row: tables.Token, *, via: str | None, why: str) -> None:
        """Stop all that the current state started: its tasks, its timers and its
        children. When the token leaves on one of the state's own outcomes (`via` in
        its emits), a task that a supervisor or someone outside works on is done. Else
        it is cancelled, so the supervisor's heartbeat finds it lost. Each live child
        is cancelled, with `why` as its reason."""
        finished = via is not None and via in self._graph(row).state(row.state).emits
        for task in tx.open_tasks(row.token, kind="state"):
            done = finished and task.status in ("claimed", "waiting")
            task.status = "done" if done else "cancelled"
            task.lease_until = None
            tx.append(row.token, "task_done" if done else "task_cancelled", task=task.id)
        for timer in tx.pending_timers(row.token):
            timer.status = "cancelled"
        for child in self._children(tx, row):
            if child.status in ("active", "paused"):
                self._cancel(tx, child, reason=why)

    def _end(
        self,
        tx: Transaction,
        row: tables.Token,
        status: Literal["completed", "failed", "cancelled"],
        **data: Any,
    ) -> None:
        """The token ends. Its routine memory goes in the same transaction. A child
        that completes or fails tells its parent, whose join may now be met. A child
        is cancelled only when its parent leaves the state, so that tells no one. Its
        collector tasks are cancelled: leaving a state keeps them, ending does not. Its
        locks are released, and it leaves the queue it waits in."""
        self._move_locks(tx, row, None)
        row.status = status
        for task in tx.open_tasks(row.token, kind="collect"):
            task.status, task.lease_until = "cancelled", None
            tx.append(row.token, "task_cancelled", task=task.id)
        tx.append(row.token, status, **data)
        tx.notify(row, status, workflow=self._graph(row).name)
        tx.delete_memory(row.token)
        if status != "cancelled":
            self._branch_finished(tx, row)

    def _fail(self, tx: Transaction, row: tables.Token, reason: str) -> None:
        """No way to go on: the token fails, in the state it is in, and says why."""
        self._leave(tx, row, via=None, why=f"the parent failed: {reason}")
        self._end(tx, row, "failed", reason=reason)

    def _children(self, tx: Transaction, row: tables.Token) -> list[tables.Token]:
        """The children that the token's current visit of a parallel state started, in
        the order of the state's workflows. Empty in any other state."""
        if row.state in (START, END):  # pragma: no cover - a parent in START or END has no children
            return []
        spec = self._graph(row).state(row.state)
        if not spec.parallel:
            return []
        found = {child.token: child for child in tx.children(row.token)}
        ids = [child_id(row.token, row.state, row.visit, workflow) for workflow in spec.parallel]
        return [found[i] for i in ids if i in found]

    def _branch_finished(self, tx: Transaction, child: tables.Token) -> None:
        """A child ended: fire `joined` on its parent when the parent's join is met.
        With `all`, the payload has an entry for each child; with `any`, for this one.
        A join that no transition takes fails the parent: it cannot go on."""
        if child.parent is None:
            return
        parent = tx.token(child.parent)
        if parent is None or parent.status != "active":  # pragma: no cover - parent is held
            return  # a paused parent's children are paused too: they do not end
        if parent.state in (START, END):  # pragma: no cover - a parent has a parallel state
            return
        spec = self._graph(parent).state(parent.state)
        prefix = child_id(parent.token, parent.state, parent.visit, "")
        # The parent cannot leave its state while a child runs.
        if not spec.parallel or not child.token.startswith(prefix):  # pragma: no cover
            return  # the parent has left the state that started this child
        ended = [sibling for sibling in self._children(tx, parent) if sibling.status in ENDED]
        if spec.join == "all" and len(ended) < len(spec.parallel):
            return
        chosen = ended if spec.join == "all" else [child]
        payload = {"branches": [self._branch(tx, sibling) for sibling in chosen]}
        refusal = self._route(tx, parent, JOINED, payload, key=None)
        if refusal is not None:
            self._fail(
                tx, parent, f"the join of {parent.state!r} cannot move the token: {refusal.reason}"
            )

    def _branch(self, tx: Transaction, child: tables.Token) -> dict[str, Any]:
        """One entry of the `joined` payload: a `Branch`. `final` is the state that the
        child was in when it ended; `context` is its context then."""
        return {
            "workflow": child.workflow,
            "token": public_id(child.token),
            "status": child.status,
            "final": child.state,
            "context": dict(child.context),
        }

    # ── small parts ─────────────────────────────────────────────────────

    def _graph(self, row: tables.Token) -> Graph:
        """The graph of the token's own workflow: a child routes by its child workflow,
        a top token by the main one."""
        return self.graph if row.workflow is None else self.graphs[row.workflow]

    def _reject(
        self,
        tx: Transaction,
        row: tables.Token,
        event: str,
        reason: str,
        error: type[ControlPlaneError],
    ) -> ControlPlaneError:
        """Record a refused event. Returns the error to raise after the commit."""
        tx.append(row.token, "event_rejected", event=event, reason=reason)
        return error(reason)

    def _existing(self, tx: Transaction, token: str) -> tables.Token:
        row = tx.token(token)
        if row is None:
            raise TokenNotFound(f"there is no token {public_id(token)!r}")
        return row

    @contextmanager
    def _transaction(self) -> Generator[Transaction]:
        """One transaction, at the clock's time. Two calls under different family locks
        (a top token's start and a child's entry) can make ids that differ only in
        case at the same time. The database refuses the second: `InvalidTokenId`.
        After the commit, each lock that the transaction released goes to its next
        waiter, before the call returns (`_grant_freed`)."""
        freed: list[tuple[str, str, str]] = []
        try:
            with self.store.transaction(self.clock()) as tx:
                freed = tx.freed
                yield tx
        except IntegrityError as error:
            if "tokens_folded" not in str(error.orig):
                raise
            raise InvalidTokenId(
                "a token id differs only in case from one that another call made at the "
                "same time; token ids are compared without regard to case"
            ) from None
        # Reached only after the store transaction committed (an exception skips it).
        self._grant_freed(freed)


def _shown(tx: Transaction, row: tables.Token) -> Token:
    """The token as a caller sees it: with the holder of its task, while claimed or
    waiting, and the locks it holds or waits for."""
    return _token(
        row,
        tx.current_holders([row.token]).get(row.token),
        tx.token_locks([row.token]).get(row.token),
    )


def _token(
    row: tables.Token, holder: str | None = None, locks: list[dict[str, Any]] | None = None
) -> Token:
    return Token(
        token=public_id(row.token),
        state=row.state,
        status=row.status,
        visit=row.visit,
        context=dict(row.context),
        entered_at=row.entered_at.replace(tzinfo=UTC),
        parent=None if row.parent is None else public_id(row.parent),
        labels=cast("dict[str, str]", dict(row.labels)),
        holder=holder,
        locks=list(locks or []),
    )


class _OtherLabels(Exception):
    """A repeated claim names a grant whose token lacks the labels that it asks for."""


def check_start_key(key: str) -> None:
    """An idempotency key of a start: 1 to `KEY_LENGTH` characters, none of them a
    control character."""
    if not 0 < len(key) <= KEY_LENGTH:
        raise InvalidPayload(f"an idempotency key is 1 to {KEY_LENGTH} characters")
    if any(ord(c) < 32 or ord(c) == 127 for c in key):
        raise InvalidPayload("an idempotency key has no control characters")


def check_limit(limit: int) -> None:
    """A listing returns 1 to `MOST_TOKENS` tokens."""
    if not 0 < limit <= MOST_TOKENS:
        raise InvalidArgument(f"a listing returns 1 to {MOST_TOKENS} tokens, not {limit}")


MAX_LABELS = 16
"""The most labels of one token."""
LABEL_KEY = r"[a-z][a-z0-9_.-]{0,63}"
"""A label's key: a lower-case letter, then up to 63 lower-case letters, digits, `_`,
`.` or `-`."""
MAX_LABEL_VALUE = 256


def check_labels(labels: Any) -> dict[str, str]:
    """`labels` as a dict, if they are labels; else `InvalidArgument`. None is `{}`."""
    if labels is None:
        return {}
    if not isinstance(labels, Mapping):
        raise InvalidArgument("'labels' is an object of string keys and string values")
    pairs = cast("Mapping[Any, Any]", labels)
    if len(pairs) > MAX_LABELS:
        raise InvalidArgument(f"a token has at most {MAX_LABELS} labels, not {len(pairs)}")
    for key, value in pairs.items():
        if not isinstance(key, str) or not re.fullmatch(LABEL_KEY, key):
            raise InvalidArgument(
                f"the label key {key!r} is not a lower-case letter, then up to 63 "
                "lower-case letters, digits, '_', '.' or '-'"
            )
        if not isinstance(value, str) or not 1 <= len(value) <= MAX_LABEL_VALUE:
            raise InvalidArgument(
                f"the label {key!r} has a value that is not a string of 1 to "
                f"{MAX_LABEL_VALUE} characters"
            )
    return {str(key): str(value) for key, value in pairs.items()}


def _lock_scope(token: str) -> str:
    """The scope that a token's locks are kept in: its key's digest; empty with no scope."""
    return digest_of(token) or ""


def _claim_name(row: tables.Token, state: str) -> str:
    """`state` as a claim names it: `<workflow>/<state>` for a child token."""
    return state if row.workflow is None else f"{row.workflow}/{state}"


def _collector_name(row: tables.Token, task: tables.Task) -> str:
    """The claim name of a collector task: `@event:<name>`, `<workflow>/@event:<name>` for
    a child token."""
    return _claim_name(row, f"{EVENT_CLAIM}{task.event}")


def child_id(parent: str, state: str, visit: int, workflow: str) -> str:
    """The id of the child that `parent` starts for `workflow` on its visit `visit` of
    the parallel state `state`: `TICKET-1.reviews.1.design-review` (see the docs,
    Concepts > Parallel and nested work)."""
    return f"{parent}.{state}.{visit}.{workflow}"


def _entry(row: tables.LedgerEntry) -> HistoryEntry:
    return HistoryEntry(
        seq=row.seq, at=row.at.replace(tzinfo=UTC), kind=row.kind, data=dict(row.data)
    )


def _kept(
    graph: Graph, state: str, event: str, payload: dict[str, Any] | None, context: dict[str, Any]
) -> tuple[dict[str, Any], str | None]:
    """The context with the payload of `event` in its `into=` field, and that field; or
    the context as it is, and None. The payload is kept with the defaults of its model,
    so a missing or partial payload never breaks the context. It wins over a routine's
    write to the same field (R1)."""
    field = graph.into(state, event)
    if field is None:
        return context, None
    return {**context, field: graph.kept_payload(event, payload)}, field


def _settled(result: Fired | Exception) -> Fired:
    """Raise a refusal after its transaction committed; or return the result."""
    if isinstance(result, Exception):
        raise result
    return result


def _not_json(value: Any) -> str | None:
    """Why a value cannot be stored as JSON (NaN and Infinity are not JSON); or None."""
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as error:
        return str(error)
    return None


def _check_outcome(outcome: Outcome) -> None:
    """Refuse an outcome with a value that is not JSON: in its context changes, its
    payload, or the payload of one of its timers."""
    if problem := _not_json(outcome.context):
        raise InvalidContext(f"the context changes are not JSON: {problem}")
    if problem := _not_json(outcome.payload):
        raise InvalidPayload(f"the payload of {outcome.event!r} is not JSON: {problem}")
    for schedule in outcome.schedules:
        if problem := _not_json(schedule.payload):
            raise InvalidPayload(f"a timer for {schedule.event!r} is not JSON: {problem}")


def check_holder(value: object) -> str:
    """A holder that an app's `holder_of` returned: 1 to `MAX_HOLDER` letters, digits,
    `.`, `_`, `:` or `-`. Anything else is `InvalidArgument`, which names the rule."""
    if not isinstance(value, str) or not re.fullmatch(HOLDER_PATTERN, value):
        raise InvalidArgument(
            f"holder_of must return a holder id of 1 to {MAX_HOLDER} characters from "
            f"[A-Za-z0-9._:-], not {value!r}"
        )
    return value


def _holder(holder: str | None, supervisor: str) -> str:
    """The holder of a call: the one given, else the supervisor name (as in 0.6)."""
    return holder if holder is not None else supervisor


def _check_supervisor(supervisor: str) -> None:
    if not 0 < len(supervisor) <= SUPERVISOR_LENGTH:
        raise InvalidArgument(f"a supervisor name is 1 to {SUPERVISOR_LENGTH} characters")


def _check_request(request: str) -> None:
    if not re.fullmatch(REQUEST_PATTERN, request):
        raise InvalidArgument("a claim's request id is 1 to 64 letters, digits, '.', '_' or '-'")


def check_release_holder(holder: str) -> None:
    """A holder that `release_all` names is 1 to 256 characters."""
    if not 1 <= len(holder) <= SUPERVISOR_LENGTH:
        raise InvalidArgument(f"a holder is 1 to {SUPERVISOR_LENGTH} characters")


def _release_due(at: datetime) -> datetime:
    """The time of a release as the database keeps it (UTC, no zone). `at` needs a zone."""
    if at.tzinfo is None:
        raise InvalidArgument("the release time needs a time zone, for example 2026-12-07T09:00Z")
    return at.astimezone(UTC).replace(tzinfo=None)


def _iso(moment: datetime) -> str:
    """A stored moment (UTC, no zone) as ISO 8601 with `Z`."""
    return moment.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z")


def _span(span: timedelta) -> str:
    """'2 minutes', '30 seconds'."""
    seconds = int(span.total_seconds())
    if seconds % 60 == 0:
        minutes = seconds // 60
        return f"{minutes} minute{'' if minutes == 1 else 's'}"
    return f"{seconds} second{'' if seconds == 1 else 's'}"


@dataclass(frozen=True)
class _Held:
    """An event that a paused token holds."""

    event: str
    payload: dict[str, Any] | None
    origin: tuple[str, int] | None
    """The state and visit of the task the event came from; None for an event from
    outside, which applies in any state."""
    context: dict[str, Any]
    """The context changes of a held outcome; empty for an event from outside."""
    schedules: tuple[Schedule, ...]
    """The timers of a held outcome. Resume sets them: `after` counts from then."""
    arrival: int
    """Its place among the events that the token's family holds: 1, 2, 3 …; 0 for an
    event held before Stateous counted them."""
    at: datetime
    token: str
    seq: int


def _arrival(item: tuple[_Held, tables.Token]) -> tuple[int, datetime, str, int]:
    """The order in which a family's held events apply: the order they arrived."""
    held = item[0]
    return (held.arrival, held.at, held.token, held.seq)


def _schedules(data: list[Any] | None) -> tuple[Schedule, ...]:
    """The timers of a held outcome, as its ledger entry records them."""
    return tuple(Schedule.from_json(item) for item in data or [])


def _held_events(entries: list[tables.LedgerEntry]) -> list[_Held]:
    """The events a paused token holds: those deferred since it was last paused.
    Each resume settles all of them, so nothing older is still held."""
    since = max((e.seq for e in entries if e.kind == "paused"), default=0)
    return [
        _Held(
            event=e.data["event"],
            payload=e.data.get("payload"),
            origin=(e.data["state"], e.data["visit"]) if "state" in e.data else None,
            context=dict(e.data.get("context") or {}),
            schedules=_schedules(e.data.get("schedules")),
            arrival=int(e.data.get("arrival", 0)),
            at=e.at,
            token=e.token,
            seq=e.seq,
        )
        for e in entries
        if e.kind == "event_deferred" and e.seq > since
    ]
