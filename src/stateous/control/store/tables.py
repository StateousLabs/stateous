"""The database schema, as SQLAlchemy models.

The ledger is the history: each change appends to it. The other tables say what is
true now. A change writes them in the same transaction as the ledger entries that
explain it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import JSON, DateTime, Index, Integer, String, func, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    # Times are UTC without a zone: SQLite drops zones, and one rule everywhere keeps
    # comparisons in SQL and in Python correct.
    type_annotation_map: ClassVar[dict[Any, Any]] = {
        dict[str, Any]: JSON,
        datetime: DateTime(),
    }


class LedgerEntry(Base):
    """One thing that happened to a token. Never changed after it is written."""

    __tablename__ = "ledger"
    __table_args__ = (Index("ledger_key", "token", "key", unique=True),)

    token: Mapped[str] = mapped_column(String(256), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    """1, 2, 3 … for each token. It orders entries where times are equal."""
    at: Mapped[datetime]
    kind: Mapped[str] = mapped_column(String(64))
    key: Mapped[str | None] = mapped_column(String(256))
    """The idempotency key of the entry, if it has one."""
    data: Mapped[dict[str, Any]]


class Token(Base):
    """Where each token is now, and its context."""

    __tablename__ = "tokens"
    __table_args__ = (
        Index("tokens_folded", func.lower(text("token")), unique=True),
        Index("tokens_parent", "parent"),
    )
    """A new token whose id differs from another only in case is refused. The engine
    finds such a token by this index; the index is unique, so the database refuses
    one that the engine did not find in time. `tokens_parent` finds the children of a
    token."""

    token: Mapped[str] = mapped_column(String(256), primary_key=True)
    state: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    """active · paused · completed · failed · cancelled"""
    visit: Mapped[int]
    """How many times the token has entered its current state."""
    context: Mapped[dict[str, Any]]
    entered_at: Mapped[datetime]
    parent: Mapped[str | None] = mapped_column(String(256), default=None)
    """The token whose parallel state started this one; None for a top token."""
    workflow: Mapped[str | None] = mapped_column(String(64), default=None)
    """The child workflow of a child token; None for a token of the main workflow."""
    labels: Mapped[dict[str, Any]] = mapped_column(default=dict)
    """The token's labels, as they were at start. `token_labels` has them as rows, to
    filter by."""


class TokenLabel(Base):
    """One label of a token, for a claim or a list that filters by labels."""

    __tablename__ = "token_labels"
    __table_args__ = (Index("token_labels_pair", "key", "value"),)

    token: Mapped[str] = mapped_column(String(256), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(256))


class Task(Base):
    """The task queue: one row for each task that entering a state makes."""

    __tablename__ = "tasks"
    __table_args__ = (
        Index("tasks_queue", "status", "state"),
        Index("tasks_holder", "holder"),
        Index("tasks_reserved", "reserved_for"),
        # SQLite would give a deleted row's id again. A purge deletes tasks, and a
        # supervisor can still report on one: a task id must never repeat.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token: Mapped[str] = mapped_column(String(256))
    state: Mapped[str] = mapped_column(String(64))
    visit: Mapped[int]
    status: Mapped[str] = mapped_column(String(16))
    """queued · claimed · waiting · reserved · lock_wait · done · failed · cancelled"""
    attempt: Mapped[int] = mapped_column(default=0)
    """How many times a supervisor claimed the task."""
    claimed_by: Mapped[str | None] = mapped_column(String(256), default=None)
    lease_until: Mapped[datetime | None] = mapped_column(default=None)
    """While a supervisor holds the task: when it is lost unless a heartbeat renews it."""
    queued_at: Mapped[datetime]
    holder: Mapped[str | None] = mapped_column(String(256), default=None)
    """Who holds the task: the holder of the supervisor that claimed it. It stays
    when the task is done."""
    claimed_at: Mapped[datetime | None] = mapped_column(default=None)
    """When the current claim began."""
    reserved_for: Mapped[str | None] = mapped_column(String(256), default=None)
    """The holder that only may claim the task, while it is reserved."""
    failures: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    """How many times the task failed, which is what a state's `retries` counts."""
    kind: Mapped[str] = mapped_column(String(16), default="state", server_default="state")
    """state · collect"""
    event: Mapped[str | None] = mapped_column(String(64), default=None)
    """A collect task: the event that it collects."""
    payload: Mapped[dict[str, Any] | None] = mapped_column(default=None)
    """A collect task: the payload of that event."""


class Timer(Base):
    """Events for the clock to fire later: a state's timeout, or a routine's timer."""

    __tablename__ = "timers"
    __table_args__ = (Index("timers_due", "status", "due_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token: Mapped[str] = mapped_column(String(256))
    state: Mapped[str] = mapped_column(String(64))
    """The state it was set in. Leaving the state cancels the timer."""
    visit: Mapped[int]
    event: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any] | None]
    set_at: Mapped[datetime]
    due_at: Mapped[datetime]
    status: Mapped[str] = mapped_column(String(16))
    """pending · fired · cancelled"""
    kind: Mapped[str] = mapped_column(String(16))
    """timeout · timer · run_limit · release"""


class Memory(Base):
    """The routine memory: one key and its value, for one token and one state."""

    __tablename__ = "memory"

    token: Mapped[str] = mapped_column(String(256), primary_key=True)
    state: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON, nullable=False)


class ControlPlane(Base):
    """This control plane's own row: the graph on record, and who serves the database."""

    __tablename__ = "control_plane"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    """Always 1."""
    structure: Mapped[str | None] = mapped_column(String(80), default=None)
    checksum: Mapped[str | None] = mapped_column(String(80), default=None)
    serving: Mapped[str | None] = mapped_column(String(256), default=None)
    """The control plane that holds the database: `host:pid:id`."""
    since: Mapped[datetime | None] = mapped_column(default=None)
    """When that control plane last said that it still serves."""
    scope: Mapped[list[str] | None] = mapped_column(JSON, default=None)
    """The label keys of the namespace's scope; None before a control plane recorded it."""
    notices: Mapped[bool] = mapped_column(default=False)
    """Whether each change also writes its notice (`Notice`). `stateous migrate
    --notices` sets it for the namespace."""


class Claim(Base):
    """The last claim of each supervisor that named a request id, and what it got. A
    repeat of that claim, after its answer was lost, gets the same task again."""

    __tablename__ = "claims"

    supervisor: Mapped[str] = mapped_column(String(256), primary_key=True)
    request: Mapped[str] = mapped_column(String(64))
    """The request id that the supervisor sent with the claim. Empty: the row was
    made for a first claim, before that claim was kept."""
    task_id: Mapped[int | None] = mapped_column(default=None)
    """The task the claim got; None when there was no task."""
    attempt: Mapped[int | None] = mapped_column(default=None)
    """The attempt of that task that the claim started."""


class Notice(Base):
    """One change that the developer's handler has not had yet: an accepted event, the
    end of a token, or the last failure of a task. Written in the transaction of the
    change; deleted when the handler has it."""

    __tablename__ = "notices"
    __table_args__ = (
        Index("notices_family", "family", "id"),
        # SQLite would give a deleted row's id again; a notice id must never repeat.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    family: Mapped[str] = mapped_column(String(256))
    """The top token of the token's family. The notices of one family arrive in order."""
    token: Mapped[str] = mapped_column(String(256))
    parent: Mapped[str | None] = mapped_column(String(256), default=None)
    workflow: Mapped[str] = mapped_column(String(256))
    kind: Mapped[str] = mapped_column(String(32))
    event: Mapped[str | None] = mapped_column(String(256), default=None)
    payload: Mapped[dict[str, Any] | None] = mapped_column(default=None)
    state: Mapped[str] = mapped_column(String(256))
    at: Mapped[datetime]
    labels: Mapped[dict[str, Any]] = mapped_column(default=dict)
    """The token's labels."""


class Replica(Base):
    """A control plane that serves the namespace beside others (`exclusive=False`). Its
    row is renewed on each tick of its clock; a row not renewed for `SERVING_LEASE`
    has lapsed."""

    __tablename__ = "replicas"

    holder: Mapped[str] = mapped_column(String(256), primary_key=True)
    structure: Mapped[str] = mapped_column(String(80))
    checksum: Mapped[str] = mapped_column(String(80))
    scope: Mapped[str] = mapped_column(String(512), default="[]")
    """The label keys of the replica's scope, as JSON."""
    seen: Mapped[datetime]


class StartKey(Base):
    """The idempotency key of a start with no id, and the token that it made: a retry
    with the same key, in the same scope, gets that token."""

    __tablename__ = "start_keys"

    digest: Mapped[str] = mapped_column(String(16), primary_key=True)
    """The scope's digest; empty with no scope."""
    key: Mapped[str] = mapped_column(String(256), primary_key=True)
    token: Mapped[str] = mapped_column(String(256))
    """The token's key."""


class Holder(Base):
    """A holder of tasks, once for all scopes, and when its supervisor last made contact."""

    __tablename__ = "holders"

    holder: Mapped[str] = mapped_column(String(256), primary_key=True)
    last_contact: Mapped[datetime | None] = mapped_column(default=None)


class QuietMark(Base):
    """A token told that its holder is quiet, in the current absence. Deleted when the
    holder is back."""

    __tablename__ = "quiet_marks"

    holder: Mapped[str] = mapped_column(String(256), primary_key=True)
    token: Mapped[str] = mapped_column(String(256), primary_key=True)
    since: Mapped[datetime]


class Lock(Base):
    """A lock of a lock key, and the token that holds it."""

    __tablename__ = "locks"

    scope: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(256), primary_key=True)
    token: Mapped[str] = mapped_column(String(256))
    """The token that holds the lock."""
    since: Mapped[datetime]


class LockWait(Base):
    """A token that waits for a lock, in the order of `id`."""

    __tablename__ = "lock_queue"
    __table_args__ = (
        Index("lock_queue_key", "scope", "name", "key", "id"),
        Index("lock_queue_token", "token"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(64))
    key: Mapped[str] = mapped_column(String(256))
    token: Mapped[str] = mapped_column(String(256))
    at: Mapped[datetime]


class ReleasedHolder(Base):
    """A holder that `release_all` released, for the labels given. The holder's next
    claim in that scope deletes the row."""

    __tablename__ = "released_holders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    holder: Mapped[str] = mapped_column(String(256), index=True)
    labels: Mapped[dict[str, Any]] = mapped_column(default=dict)
    at: Mapped[datetime]
