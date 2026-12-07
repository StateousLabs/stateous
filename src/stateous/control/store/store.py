"""The store: one database, one transaction for each decision.

SQLite and Postgres. Nothing here decides: the engine does. This module reads and
writes inside a transaction that the engine opens, at a time that the engine gives.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import socket
import threading
import time
import uuid
from collections.abc import Callable, Collection, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

import psycopg
import psycopg.sql
from sqlalchemy import (
    ColumnElement,
    Connection,
    and_,
    case,
    create_engine,
    delete,
    event,
    exists,
    false,
    func,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Engine
from sqlalchemy.orm import InstrumentedAttribute, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from stateous.control.capacity import Limit, capacity_lock_name
from stateous.control.scope import digest_of, public_id
from stateous.control.store import tables
from stateous.control.store.errors import DatabaseHeld, SchemaNotReady
from stateous.control.store.migrations import head, is_current
from stateous.control.store.migrations import migrate as migrate_schema

log = logging.getLogger("stateous.store")

SQLITE_WAIT = 30.0
"""Seconds a SQLite transaction waits for the write lock of another process, before
it fails with "database is locked". The driver's default is five."""

POSTGRES_CONNECT_WITHIN = 10
"""Postgres: seconds to make a connection, before the attempt fails."""

POSTGRES_STATEMENT_WITHIN = 30
"""Postgres: seconds for one statement. Then the server stops it (SQLSTATE 57014)."""

POSTGRES_LOCK_WAIT = 10
"""Postgres: seconds that a statement waits for a lock, a token's advisory lock too.
Then the server stops it (SQLSTATE 55P03)."""

POSTGRES_KEEPALIVES: dict[str, int] = {
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
}
"""Postgres: TCP keepalives. After 30 s with no traffic, a probe every 10 s; after 3
probes with no answer, the connection is dead. So a dead connection is found in
about a minute, and a statement on it fails and does not wait for ever."""

TOKEN_LOCK = "token:"
"""The start of each token's advisory-lock key: `token:<id in lower case>`."""

LOCK_KEY_LOCK = "lock:"
"""The start of the advisory-lock key of a lock key: `lock:<scope>/<name>/<key>`."""

NOTICE_LOCK = "notice:"
"""The start of the advisory-lock key of a family's notices: `notice:<top token id in
lower case>`."""

EVENT_CLAIM = "@event:"
"""A collector task is claimed by `@event:<name>` (`<workflow>/@event:<name>` in a child
workflow), where a state task is claimed by the state's name."""

CANDIDATES = 20
"""The size of a page of candidates that one claim reads. A claim reads the next page
while no task of the page is taken, until it takes one or no candidate is left."""

SERVING_LOCK = "@stateous/serve"
"""The Postgres advisory-lock key of the serving hold. A token's key always starts
with `token:`, so the two can never be equal."""

SERVING_LEASE = timedelta(seconds=30)
"""SQLite: a hold that is not renewed for this long has lapsed, and another store
may take it."""

RENEW_EVERY = timedelta(seconds=10)
"""`keep_serving` writes `since` again when it is older than this."""

ReadyCallback = Callable[[str, Mapping[str, str], str | None], None]
"""Called with a state, as a claim names it, and the labels of the task's token."""

DEFAULT_NAMESPACE = "stateous"
"""Postgres: the schema that holds the tables when no namespace is given. It is not
`public`, so the tables never meet an application's own tables."""

_NAMESPACE = re.compile(r"[a-z][a-z0-9_]{0,62}")


LISTEN_EVERY = 1.0
"""Seconds that a replica's listener waits for notices before it checks for a stop."""

LISTEN_BACKOFF: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0, 16.0, 30.0)
"""Seconds before a lost listener connects again. The last value repeats."""


NOTIFY_MOST = 7900
"""Bytes of a "task ready" notice with its labels; Postgres takes at most 8000."""


PURGE_CHUNK = 1000
"""The most token ids that one statement of a purge names. A family can have more
children than a statement can take as parameters."""


def ready_channel(namespace: str) -> str:
    """The Postgres channel of "task ready" between the replicas of `namespace`. A hash
    keeps it short (Postgres keeps 63 bytes of a name) and different for each one."""
    digest = hashlib.sha256(namespace.encode("utf-8")).hexdigest()[:16]
    return f"stateous_ready_{digest}"


def with_labels(labels: dict[str, str] | None) -> list[ColumnElement[bool]]:
    """One clause for each pair of `labels`: the token has that label."""
    return [
        exists().where(
            tables.TokenLabel.token == tables.Token.token,
            tables.TokenLabel.key == key,
            tables.TokenLabel.value == value,
        )
        for key, value in (labels or {}).items()
    ]


def check_namespace(name: str) -> str:
    """`name` if it can be a namespace: lower-case letters, digits and `_`, so the
    schema's name is the same with or without quotes."""
    if not _NAMESPACE.fullmatch(name):
        raise ValueError(
            "a namespace is a lower-case letter, then up to 62 lower-case letters, digits or '_'"
        )
    return name


def lock_key(namespace: str | None, key: str) -> str:
    """The advisory-lock key of `key` in `namespace`. Two namespaces in one database
    never share a lock."""
    return key if namespace is None else f"{namespace}/{key}"


def database_url(url: str) -> str:
    """The URL that SQLAlchemy gets. Postgres URLs as people write them (postgres://
    or postgresql://) use psycopg 3, the driver that Stateous ships with."""
    for scheme in ("postgres://", "postgresql://"):
        if url.startswith(scheme):
            return "postgresql+psycopg://" + url.removeprefix(scheme)
    return url


def open_engine(url: str) -> Engine:
    """The SQLAlchemy engine of a store.

    On SQLite, SQLAlchemy (not the driver) says BEGIN, so that one transaction also
    covers schema changes: a migration that fails halfway changes nothing. It is
    BEGIN IMMEDIATE: the transaction takes the write lock at its start, so another
    process on the same file waits for its turn and does not fail at once.

    On Postgres, each connection and statement has a time limit:
    `POSTGRES_CONNECT_WITHIN`, `POSTGRES_STATEMENT_WITHIN`,
    `POSTGRES_LOCK_WAIT` and `POSTGRES_KEEPALIVES`. They are set for each session, so
    the migrations have them too. A pooled connection is checked before use."""
    url = database_url(url)
    sqlite = url.startswith("sqlite")
    postgres = url.startswith("postgresql")
    in_memory = url in ("sqlite://", "sqlite:///:memory:")
    connect_args: dict[str, Any] = {}
    if sqlite:
        connect_args = {"check_same_thread": False, "timeout": SQLITE_WAIT}
    elif postgres:
        connect_args = _postgres_limits()
    engine = create_engine(
        url,
        # An in-memory SQLite database lives in one connection; share it.
        poolclass=StaticPool if in_memory else None,
        connect_args=connect_args,
        pool_pre_ping=postgres,
    )
    if sqlite:
        event.listen(engine, "connect", _no_implicit_transactions)
        event.listen(engine, "begin", _begin)
    return engine


def _postgres_limits() -> dict[str, Any]:
    """The libpq parameters of each Postgres connection: its time limits."""
    return {
        "connect_timeout": POSTGRES_CONNECT_WITHIN,
        **POSTGRES_KEEPALIVES,
        "options": (
            f"-c statement_timeout={POSTGRES_STATEMENT_WITHIN * 1000} "
            f"-c lock_timeout={POSTGRES_LOCK_WAIT * 1000}"
        ),
    }


_GIVEN_LIMITS = (
    f"SET LOCAL statement_timeout = {POSTGRES_STATEMENT_WITHIN * 1000}; "
    f"SET LOCAL lock_timeout = {POSTGRES_LOCK_WAIT * 1000}"
)
"""Postgres, on a developer's engine: the time limits of `_postgres_limits`, set at the
start of each transaction of Stateous."""


def _no_implicit_transactions(dbapi_connection: Any, _record: Any) -> None:
    dbapi_connection.isolation_level = None  # SQLAlchemy, not the driver, says BEGIN


def _begin(connection: Connection) -> None:
    connection.exec_driver_sql("BEGIN IMMEDIATE")


def has_labels(labels: Mapping[str, Any], wanted: Mapping[str, Any]) -> bool:
    """Whether `labels` has every pair of `wanted`."""
    return all(labels.get(key) == value for key, value in wanted.items())


def utc(moment: datetime) -> datetime:
    """A moment as the database keeps it: UTC, with no zone."""
    if moment.tzinfo is not None:
        moment = moment.astimezone(UTC).replace(tzinfo=None)
    return moment


def wall_clock() -> datetime:
    """The real time. The serving hold is about real processes, not the engine's clock."""
    return datetime.now(UTC)


class Store:
    """A database that holds the ledger and the rows it explains."""

    def __init__(
        self,
        database: str | Engine,
        *,
        namespace: str | None = None,
        hold: bool = False,
        migrate: bool = True,
        replica: bool = False,
        direct: str | Engine | None = None,
    ) -> None:
        """`database` is a URL, or a Postgres engine that the developer gives: Stateous
        uses it and never disposes it. With `migrate=False`, the store never changes
        the schema; tables that are missing or out of date raise `SchemaNotReady`."""
        self._given = isinstance(database, Engine)
        if isinstance(database, Engine):
            if database.dialect.name != "postgresql":
                raise ValueError("give SQLite as a URL; an engine is for Postgres")
            url = ""
            postgres = True
        else:
            url = database_url(database)
            postgres = url.startswith("postgresql")
        if namespace is not None and not postgres:
            raise ValueError("a namespace is for Postgres; SQLite keeps one workflow in each file")
        self.namespace: str | None = (
            check_namespace(namespace or DEFAULT_NAMESPACE) if postgres else None
        )
        """The Postgres schema of the tables; None on SQLite."""
        if replica and not postgres:
            raise ValueError(
                "replicas need Postgres; on SQLite a control plane is always exclusive"
            )
        self._engine = database if isinstance(database, Engine) else open_engine(url)
        self._direct_own = isinstance(direct, str)
        self._direct: Engine = (
            self._engine
            if direct is None
            else open_engine(database_url(direct))
            if isinstance(direct, str)
            else direct
        )
        """The engine for session-level work: the hold's lock, and LISTEN."""
        if replica and self._direct.dialect.driver != "psycopg":
            raise ValueError(
                "replicas need the psycopg 3 driver (postgresql+psycopg://), not "
                f"{self._direct.dialect.driver}; it hears the other replicas"
            )
        self._replica = replica
        self._joined: tuple[str, str, str] | None = None
        self._channel: str | None = (
            None if not replica or self.namespace is None else ready_channel(self.namespace)
        )
        """Postgres replicas: the channel of "task ready" between them."""
        self._listening = threading.Event()
        self._listener: threading.Thread | None = None
        self.engine: Engine = (
            self._engine
            if self.namespace is None
            else self._engine.execution_options(
                schema_translate_map={None: self.namespace}, isolation_level="READ COMMITTED"
            )
        )
        """The engine that Stateous uses. On Postgres, each table is in the namespace, and
        each transaction reads committed: the locks of Stateous need it, also on a
        developer's engine with another isolation level."""
        self.holder = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        """How this store names itself in the `control_plane` row when it serves."""
        self._serving: Connection | None = None
        self._holding = False
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)
        # SQLite takes one writer at a time, and an in-memory database is one shared
        # connection, so transactions from different threads take turns.
        self._turns: AbstractContextManager[Any] = (
            threading.RLock() if url.startswith("sqlite") else nullcontext()
        )
        self._closed = False
        self._on_ready: list[ReadyCallback] = []
        self.notices_on = False
        """Whether each change also writes its notice. Read when the store opens, and
        set by `migrate(notices=...)`."""
        try:
            # Postgres: refuse before the migration, so that a refused control plane
            # never changes the schema under the one that serves.
            if hold and self.is_postgres and not self._try_take():
                raise DatabaseHeld("another control plane serves this database; stop it first")
            if migrate:
                migrate_schema(self.engine, namespace=self.namespace)
            elif not is_current(self.engine, namespace=self.namespace):
                raise SchemaNotReady(self._not_ready())
            self.notices_on = self._read_notices()
            if hold and not self.hold_serving():
                raise DatabaseHeld(self._held_message())
            if replica and not self._take_shared():
                raise DatabaseHeld(
                    "an exclusive control plane serves this namespace; stop it first"
                )
            if self._channel is not None:
                self._listening.set()
                self._listener = threading.Thread(
                    target=self._listen, name=f"stateous-listen-{self.namespace}", daemon=True
                )
                self._listener.start()
        except BaseException:
            self.close()  # gives up the hold, if taken, and the connections
            raise

    def migrate(self, *, notices: bool | None = None) -> None:
        """Bring the tables to this version's schema. `notices` turns the notices of
        the namespace on or off; None keeps the setting."""
        migrate_schema(self.engine, namespace=self.namespace)
        if notices is not None:
            with self.transaction(wall_clock()) as tx:
                tx.control_plane().notices = notices
        self.notices_on = self._read_notices()

    def _read_notices(self) -> bool:
        with self.transaction(wall_clock()) as tx:
            return bool(tx.control_plane().notices)

    def _not_ready(self) -> str:
        where = "" if self.namespace is None else f" in namespace '{self.namespace}'"
        flag = "" if self.namespace is None else f" --namespace {self.namespace}"
        return (
            f"the database has no Stateous tables at version {head()}{where}; "
            f"run: stateous migrate --db URL{flag}"
        )

    @property
    def is_postgres(self) -> bool:
        return self.engine.dialect.name == "postgresql"

    def close(self) -> None:
        """Give up the hold, if this store has it, and let go of the connections."""
        self._closed = True
        if self._listener is not None:
            self._listening.clear()
            self._listener.join(timeout=LISTEN_EVERY * 3)
            self._listener = None
        if self._holding:
            self._holding = False
            try:
                with self.transaction(wall_clock()) as tx:
                    row = tx.control_plane()
                    if row.serving == self.holder:
                        row.serving, row.since = None, None
            except Exception:  # the database can be gone; then the hold lapses by itself
                log.warning("could not clear this control plane's hold; it lapses by itself")
        if self._joined is not None:
            self._joined = None
            try:
                with self.transaction(wall_clock()) as tx:
                    tx.leave_replicas(self.holder)
            except Exception:  # the database can be gone; then the row lapses by itself
                log.warning("could not remove this replica's row; it lapses by itself")
        if self._serving is not None:
            self._serving.invalidate()  # its session ends, and the advisory lock with it
            self._serving.close()
            self._serving = None
        if self._direct_own:
            self._direct.dispose()
        if not self._given:
            self._engine.dispose()

    def hold_serving(self) -> bool:
        """Take this database for this control plane, until `close()`. False if
        another control plane holds it. Postgres: a session advisory lock, on a
        connection set aside for it. SQLite: the `control_plane` row, which lapses
        when no one renews it for `SERVING_LEASE`. On both, the row says who holds
        the database, and since when."""
        if self.is_postgres and self._serving is None and not self._try_take():
            return False
        with self.transaction(wall_clock()) as tx:
            row = tx.control_plane()
            if not self.is_postgres and not _free(row, self.holder, tx.now):
                return False
            row.serving, row.since = self.holder, tx.now
        self._holding = True
        return True

    def keep_serving(self) -> bool:
        """Check the hold again, and renew it. Call it at least every `RENEW_EVERY`.
        On Postgres the lock's connection can die (the database restarted, the
        network dropped it): then the lock is tried again on a new connection. A
        hold that lapsed is taken back if no one else took it. False: another control
        plane serves the database now, and this one must stop. After `close()` it
        does nothing: a clock step that ran late never takes the hold again."""
        if self._closed:
            return True
        if self._replica:
            if not self._keep_shared():
                return False
            if self._joined is not None:
                with self.transaction(wall_clock()) as tx:
                    tx.renew_replica(self.holder, *self._joined)
            return True
        if self.is_postgres and not self._keep_lock():
            self._holding = False
            return False
        with self.transaction(wall_clock()) as tx:
            row = tx.control_plane()
            if row.serving == self.holder and row.since is not None:
                if tx.now - row.since >= RENEW_EVERY:
                    row.since = tx.now
                return True
            if not self.is_postgres and not _free(row, self.holder, tx.now):
                self._holding = False
                return False
            row.serving, row.since = self.holder, tx.now
        log.warning("this control plane took its hold on the database again")
        self._holding = True
        return True

    def _held_message(self) -> str:
        with self.transaction(wall_clock()) as tx:
            row = tx.control_plane()
            who, since = row.serving, row.since
        # A race between the refusal and this message can empty the row.
        if who is None or since is None:  # pragma: no cover
            return "another control plane serves this database; stop it first"
        return (
            f"another control plane serves this database ({who}, last seen at "
            f"{since:%H:%M:%S} UTC); stop it first"
        )

    def _try_take(self) -> bool:
        """`pg_try_advisory_lock(SERVING_LOCK)` on a new connection set aside for it:
        `self._serving` when held; closed when not."""
        connection = self._direct.connect().execution_options(isolation_level="AUTOCOMMIT")
        held = bool(
            connection.scalar(
                text("SELECT pg_try_advisory_lock(hashtextextended(:key, 0))"),
                {"key": lock_key(self.namespace, SERVING_LOCK)},
            )
        )
        if held:
            self._serving = connection
        else:
            connection.close()
        return held

    def _listen(self) -> None:
        """Replicas: hear the "task ready" of the other replicas, and call this store's
        callbacks for each. A lost connection is logged and made again with backoff."""
        assert self._channel is not None
        failures = 0
        while self._listening.is_set():
            raw = None
            try:
                raw = self._direct.raw_connection()
                connection = cast("psycopg.Connection[Any]", raw.driver_connection)
                connection.autocommit = True
                connection.execute(
                    psycopg.sql.SQL("LISTEN {}").format(psycopg.sql.Identifier(self._channel))
                )
                failures = 0
                while self._listening.is_set():
                    for notice in connection.notifies(timeout=LISTEN_EVERY):
                        self._heard(notice.payload)
            except Exception as error:
                if not self._listening.is_set():
                    break
                delay = LISTEN_BACKOFF[min(failures, len(LISTEN_BACKOFF) - 1)]
                failures += 1
                log.warning(
                    "cannot hear the other replicas (%s); trying again in %gs",
                    " ".join(str(error).split()) or type(error).__name__,
                    delay,
                )
                end = time.monotonic() + delay
                while self._listening.is_set() and time.monotonic() < end:
                    time.sleep(min(LISTEN_EVERY, end - time.monotonic()))
            finally:
                if raw is not None:
                    with contextlib.suppress(Exception):
                        raw.invalidate()  # never give a LISTEN session back to the pool
                        raw.close()

    def _heard(self, payload: str) -> None:
        """One "task ready" of a replica: call the callbacks, unless it is this one's."""
        try:
            data = json.loads(payload)
            if data.get("from") == self.holder:
                return
            state = str(data["state"])
            labels = data.get("labels")
            if labels is None:
                with self.transaction(wall_clock()) as tx:
                    row = tx.token(str(data["token"]))
                    labels = {} if row is None else dict(row.labels)
            found = {str(key): str(value) for key, value in dict(labels).items()}
            reserved_for = data.get("reserved_for")
            reserved_for = None if reserved_for is None else str(reserved_for)
        except (ValueError, KeyError, TypeError, AttributeError):
            log.warning("a task-ready notice that cannot be read was skipped")
            return
        self._ready(state, found, reserved_for)

    def _take_shared(self) -> bool:
        """Replicas: hold the serving lock in shared mode for life, on a connection set
        aside for it. Each replica can hold it; an exclusive control plane cannot take
        it then, and a replica cannot take it while an exclusive one holds it."""
        connection = self._direct.connect().execution_options(isolation_level="AUTOCOMMIT")
        held = bool(
            connection.scalar(
                text("SELECT pg_try_advisory_lock_shared(hashtextextended(:key, 0))"),
                {"key": lock_key(self.namespace, SERVING_LOCK)},
            )
        )
        if held:
            self._serving = connection
        else:
            connection.close()
        return held

    def _keep_shared(self) -> bool:
        """Replicas: whether the shared lock is still held; a dead connection is dropped
        and the lock taken again. False: an exclusive control plane took it meanwhile."""
        if self._serving is not None:
            try:
                self._serving.scalar(text("SELECT 1"))
                return True
            except Exception:  # any failure means the connection is gone
                self._serving.invalidate()
                self._serving.close()
                self._serving = None
        return self._take_shared()

    def live_replicas(self) -> list[tuple[str, str, str]]:
        """The other replicas that serve the namespace now: holder, structure, checksum."""
        with self.transaction(wall_clock()) as tx:
            return tx.live_replicas(self.holder)

    def join_replicas(self, structure: str, checksum: str, scope: str = "[]") -> None:
        """Write this replica's row. The clock renews it; `close()` removes it."""
        self._joined = (structure, checksum, scope)
        with self.transaction(wall_clock()) as tx:
            tx.renew_replica(self.holder, structure, checksum, scope)

    def live_replica_scopes(self) -> set[str]:
        """The scopes (as JSON) of the other replicas that serve the namespace now."""
        with self.transaction(wall_clock()) as tx:
            return tx.live_replica_scopes(self.holder)

    def recorded_scope(self) -> list[str] | None:
        """The scope on record; None for a namespace where no control plane wrote one."""
        with self.transaction(wall_clock()) as tx:
            found = tx.control_plane().scope
            return None if found is None else list(found)

    def record_scope(self, scope: list[str]) -> None:
        with self.transaction(wall_clock()) as tx:
            tx.control_plane().scope = scope

    def count_tokens(self) -> int:
        """How many tokens the namespace has, ended ones too."""
        with self.transaction(wall_clock()) as tx:
            return tx.count_tokens()

    def _keep_lock(self) -> bool:
        """Postgres: whether this process still holds the advisory lock. A dead
        connection is dropped, and the lock is tried again on a new one."""
        if self._serving is not None:
            try:
                self._serving.scalar(text("SELECT 1"))
                return True
            except Exception:  # any failure means the connection is gone
                self._serving.invalidate()
                self._serving.close()
                self._serving = None
        return self._try_take()

    @contextmanager
    def transaction(self, now: datetime) -> Generator[Transaction]:
        """All that is done inside commits together, or not at all. `now` is the time
        of the transaction. Transactions do not nest."""
        with self._turns, self._sessions.begin() as session:
            if self._given:
                # A developer's engine has its own connection settings: the time
                # limits hold for each transaction of Stateous only.
                session.execute(text(_GIVEN_LIMITS))
            tx = Transaction(
                session,
                utc(now),
                namespace=self.namespace,
                notices=self.notices_on,
                channel=self._channel,
                holder=self.holder,
            )
            yield tx
        # Committed: say which states have a task that can be claimed now.
        for state, labels, reserved_for in tx.readied:
            self._ready(state, labels, reserved_for)

    def _ready(self, state: str, labels: Mapping[str, str], reserved_for: str | None) -> None:
        for callback in list(self._on_ready):
            try:
                callback(state, labels, reserved_for)
            except Exception as error:  # a hook must not fail the change
                log.error(
                    "a task-ready callback failed (%s)",
                    " ".join(str(error).split()) or type(error).__name__,
                )

    def on_ready(self, callback: ReadyCallback) -> Callable[[], None]:
        """Call `callback(state, labels, reserved_for)` after each commit that makes a
        task of `state` claimable; `reserved_for` is the holder that only may claim it,
        or None for an open task. Returns the function that removes the callback."""
        self._on_ready.append(callback)

        def remove() -> None:
            if callback in self._on_ready:
                self._on_ready.remove(callback)

        return remove


class Transaction:
    """Reads and writes inside one database transaction.

    On Postgres, many writers work at once. A transaction takes the lock of a token's
    family (`lock_token`) before it reads the token to change it, or appends to its
    ledger, and holds the lock until it ends. A family is a top token and the child
    tokens below it (see the docs, Concepts > Parallel and nested work). A parallel state
    changes a parent and its children in one transaction, so they share one lock:
    the lock of the top token.
    So the changes to one family take turns: a token moves one step at a time. A
    transaction waits for at most one family's lock, and only while it holds no other,
    so two transactions never wait for each other in a circle. A new claim never
    waits: it tries the lock, and skips a busy family. A repeated claim waits for the
    lock of the task it got before, and holds no other token's lock then. A claim
    with a request id also locks the supervisor's row in `claims` (`last_claim`). It
    takes that lock only before any token lock, and no transaction that holds a token
    lock waits for that row. So this order is safe too. A purge holds the family's
    lock, and never touches `claims`. It deletes only the rows of `notices` that no
    deliverer holds (`SKIP LOCKED`), so it never waits for a deliverer either. SQLite
    takes one writer at a time and needs no locks.

    A lock of a workflow (`flow.lock`) has a lock of its own for each key
    (`lock_key_lock`): its row and its queue change only under it. A transaction takes
    a lock-key lock only after its one family lock, and a move that releases one key
    and takes another takes both first, in sorted order of `(name, key)`. The keys are
    sorted for one token's move only: a cascade in one family transaction (children that
    end, a parent that moves on) can take them out of order. Postgres then stops one of
    two such transactions as a deadlock, the call runs once more, and the clock grants
    whatever is left over. A release
    never grants the lock to a waiter of another family in the same transaction: the
    engine grants it in a transaction of its own, after the commit, which takes the
    waiter's family lock first and the lock-key lock after it. So no transaction ever
    waits for a second family lock.

    A heartbeat changes task rows without a token lock, in the order of their ids. A
    change to a family can change the tasks of several children in another order.
    Then Postgres finds a deadlock and stops one transaction. The engine runs a
    stopped call once more.
    """

    def __init__(
        self,
        session: Session,
        now: datetime,
        *,
        namespace: str | None = None,
        notices: bool = False,
        channel: str | None = None,
        holder: str = "",
    ) -> None:
        self._session = session
        self.now = now
        self._namespace = namespace
        self._notices = notices
        """Whether `notify` writes: the store's `notices_on`."""
        self._channel = channel
        self._holder = holder
        self.readied: list[tuple[str, dict[str, str], str | None]] = []
        """The states, as a claim names them, whose task became claimable here, with
        the labels of the task's token and the holder the task is reserved for (None:
        any holder)."""
        self._locks = session.get_bind().dialect.name == "postgresql"
        self._locked: set[str] = set()
        self._key_locks: set[str] = set()
        self.freed: list[tuple[str, str, str]] = []
        """(scope, name, key) of each lock released here; the engine grants them after the
        commit."""
        self._families: dict[str, str] = {}
        """Token id -> the id of its top token, as `family` found it or `adopt` set it."""

    def lock_token(self, token: str, *, wait: bool = True) -> bool:
        """Take the lock of the token's family until this transaction ends. Without
        `wait`, only if no one else holds it. True when it is held. The key ignores
        case, so `t-1` waits for `T-1` and then finds it (`token_folded`)."""
        if not self._locks:
            return True
        key = lock_key(self._namespace, TOKEN_LOCK + self.family(token).lower())
        if key in self._locked:
            return True
        if wait and self._locked:  # pragma: no cover - a programming-error guard
            raise RuntimeError("a transaction waits for a token's lock only when it holds none")
        function = "pg_advisory_xact_lock" if wait else "pg_try_advisory_xact_lock"
        held = self._session.scalar(
            text(f"SELECT {function}(hashtextextended(:key, 0))"), {"key": key}
        )
        if wait or held:
            self._locked.add(key)
            return True
        return False

    def family(self, token: str) -> str:
        """The id of the top token of `token`'s family: `token` itself, or the first
        token above it that has no parent. A token's `parent` never changes after the
        token is made, so this reads it without a lock. A token that is not there
        yet is its own top, unless `adopt` named its parent."""
        if token in self._families:
            return self._families[token]
        top = token
        while (
            above := self._session.scalar(
                select(tables.Token.parent).where(tables.Token.token == top)
            )
        ) is not None:
            top = above
        self._families[token] = top
        return top

    def adopt(self, child: str, parent: str) -> None:
        """Count the new token `child` in the family of `parent`. Call it before the
        child's first ledger entry: then the child's entries take the family's lock,
        which this transaction holds already."""
        self._families[child] = self.family(parent)

    # ── ledger ──────────────────────────────────────────────────────────

    def append(
        self,
        token: str,
        kind: str,
        /,
        *,
        key: str | None = None,
        fields: Mapping[str, Any] | None = None,
        **data: Any,
    ) -> int:
        """Record one entry. Returns its seq: the next number for this token. `token`
        and `kind` are positional only, so `data` can have a key `token` too. `key` is
        the entry's idempotency key; `fields` are data whose names `key` and `fields`
        cannot be keywords."""
        data = {**(fields or {}), **data}
        self.lock_token(token)
        last = self._session.scalar(
            select(func.max(tables.LedgerEntry.seq)).where(tables.LedgerEntry.token == token)
        )
        seq = (last or 0) + 1
        self._session.add(
            tables.LedgerEntry(token=token, seq=seq, at=self.now, kind=kind, key=key, data=data)
        )
        self._session.flush()
        return seq

    def notify(
        self,
        row: tables.Token,
        kind: str,
        *,
        workflow: str,
        event: str | None = None,
        payload: dict[str, Any] | None = None,
        state: str | None = None,
    ) -> None:
        """Write the notice of a change, in this transaction, when notices are on.
        `state` defaults to the token's state."""
        if not self._notices:
            return
        self._session.add(
            tables.Notice(
                family=self.family(row.token),
                token=public_id(row.token),
                parent=None if row.parent is None else public_id(row.parent),
                workflow=workflow,
                kind=kind,
                event=event,
                payload=payload,
                state=row.state if state is None else state,
                at=self.now,
                labels=dict(row.labels),
            )
        )
        self._session.flush()

    def ready(
        self,
        state: str,
        labels: Mapping[str, str],
        *,
        token: str = "",
        reserved_for: str | None = None,
    ) -> None:
        """A task of `state` (`<workflow>/<state>` for a child), of a token with
        `labels`, can be claimed once this transaction commits; with `reserved_for`,
        by that holder only."""
        entry = (state, dict(labels), reserved_for)
        if entry in self.readied:
            return
        self.readied.append(entry)
        if self._channel is not None:
            # Sent with the commit, or not at all: the other replicas hear it then.
            heard: dict[str, Any] = {"state": state, "labels": dict(labels), "from": self._holder}
            if reserved_for is not None:
                heard["reserved_for"] = reserved_for
            payload = json.dumps(heard, ensure_ascii=False)
            if len(payload.encode("utf-8")) > NOTIFY_MOST:
                # Too long for Postgres: the listeners read the token's labels instead.
                heard = {"state": state, "token": token, "from": self._holder}
                if reserved_for is not None:
                    heard["reserved_for"] = reserved_for
                payload = json.dumps(heard)
            self._session.execute(
                text("SELECT pg_notify(:channel, :payload)"),
                {"channel": self._channel, "payload": payload},
            )

    def next_notice_family(self, tried: Collection[str]) -> str | None:
        """The family of the oldest notice, of the families not in `tried`; None when
        no notice is left."""
        query = select(tables.Notice.family).order_by(tables.Notice.id).limit(1)
        if tried:
            query = query.where(tables.Notice.family.not_in(list(tried)))
        return self._session.scalar(query)

    def try_notice_lock(self, family: str) -> bool:
        """Take the lock of the family's notices until this transaction ends, if no
        one else holds it. Only one deliverer has a family at a time, so its notices
        arrive in order. The key is not the token lock's: a handler that changes the
        family's tokens does not wait for it. SQLite: always True."""
        if not self._locks:
            return True
        key = lock_key(self._namespace, NOTICE_LOCK + family.lower())
        return bool(
            self._session.scalar(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": key},
            )
        )

    def family_notices(self, family: str, limit: int) -> list[tables.Notice]:
        """The family's notices, oldest first, at most `limit`."""
        return list(
            self._session.scalars(
                select(tables.Notice)
                .where(tables.Notice.family == family)
                .order_by(tables.Notice.id)
                .limit(limit)
            )
        )

    def delete_notice(self, notice: tables.Notice) -> None:
        """Delete the notice. A purge of its family can have deleted it already, while
        the handler had it: then nothing is left to delete."""
        self._session.execute(
            delete(tables.Notice)
            .where(tables.Notice.id == notice.id)
            .execution_options(synchronize_session=False)
        )

    def entries(self, token: str) -> list[tables.LedgerEntry]:
        return list(
            self._session.scalars(
                select(tables.LedgerEntry)
                .where(tables.LedgerEntry.token == token)
                .order_by(tables.LedgerEntry.seq)
            )
        )

    def find_key(self, token: str, key: str) -> tables.LedgerEntry | None:
        return self._session.scalar(
            select(tables.LedgerEntry).where(
                tables.LedgerEntry.token == token, tables.LedgerEntry.key == key
            )
        )

    def counts(self, token: str) -> dict[str, int]:
        """How many times each event was accepted on the token since its last reset: a
        `counts_reset` that names an event starts its count again."""
        counts: dict[str, int] = {}
        for entry in self.entries(token):
            if entry.kind == "counts_reset":
                for name in entry.data["events"]:
                    counts.pop(name, None)
            elif entry.kind == "event_accepted":
                event_name = entry.data["event"]
                counts[event_name] = counts.get(event_name, 0) + 1
        return counts

    def visits(self, token: str, state: str) -> int:
        """How many times the token entered `state`."""
        return sum(
            1
            for entry in self.entries(token)
            if entry.kind == "entered" and entry.data.get("state") == state
        )

    def last_accepted(self, token: str) -> tables.LedgerEntry | None:
        for entry in reversed(self.entries(token)):
            if entry.kind == "event_accepted":
                return entry
        return None

    # ── tokens ──────────────────────────────────────────────────────────

    def token(self, token: str) -> tables.Token | None:
        """The token, read after its lock is taken."""
        self.lock_token(token)
        return self._session.get(tables.Token, token, populate_existing=True)

    def token_folded(self, token: str) -> str | None:
        """The id of a token that differs from `token` only in case, if there is one.
        Call it under the token's lock, which ignores case."""
        return self._session.scalar(
            select(tables.Token.token)
            .where(func.lower(tables.Token.token) == token.lower(), tables.Token.token != token)
            .limit(1)
        )

    def add_token(self, row: tables.Token) -> None:
        self._session.add(row)
        self._session.flush()

    def count_holder(self, holder: str, labels: dict[str, str]) -> int:
        """How many tasks `holder` has now whose token has each of `labels`: claimed or
        waiting with that holder, or reserved for it."""
        query = (
            select(func.count())
            .select_from(tables.Task)
            .join(tables.Token, tables.Token.token == tables.Task.token)
            .where(
                or_(
                    and_(
                        tables.Task.status.in_(("claimed", "waiting")), tables.Task.holder == holder
                    ),
                    and_(tables.Task.status == "reserved", tables.Task.reserved_for == holder),
                ),
                *with_labels(labels),
            )
        )
        return self._session.scalar(query) or 0

    def latest_holder(self, token: str, state: str) -> str | None:
        """The holder of the token's latest task of `state` (any visit, any attempt): the
        holder of its last claim. None when the token has no task of `state`, or its
        latest one was never claimed."""
        return self._session.scalar(
            select(tables.Task.holder)
            .where(
                tables.Task.token == token,
                tables.Task.state == state,
                tables.Task.kind == "state",
            )
            .order_by(tables.Task.id.desc())
            .limit(1)
        )

    def count_claimed(self, labels: dict[str, str]) -> int:
        """How many tasks are claimed now whose token has each of `labels`."""
        query = (
            select(func.count())
            .select_from(tables.Task)
            .join(tables.Token, tables.Token.token == tables.Task.token)
            .where(tables.Task.status == "claimed", *with_labels(labels))
        )
        return self._session.scalar(query) or 0

    def live_replicas(self, holder: str) -> list[tuple[str, str, str]]:
        """The replicas other than `holder` whose row is not older than SERVING_LEASE."""
        rows = self._session.execute(
            select(tables.Replica.holder, tables.Replica.structure, tables.Replica.checksum)
            .where(tables.Replica.holder != holder)
            .where(tables.Replica.seen >= self.now - SERVING_LEASE)
        )
        return [(found, structure, checksum) for found, structure, checksum in rows]

    def renew_replica(self, holder: str, structure: str, checksum: str, scope: str = "[]") -> None:
        """Write or renew the row of the replica `holder`."""
        row = self._session.get(tables.Replica, holder)
        if row is None:
            self._session.add(
                tables.Replica(
                    holder=holder,
                    structure=structure,
                    checksum=checksum,
                    scope=scope,
                    seen=self.now,
                )
            )
        else:
            row.seen = self.now
        self._session.flush()

    def live_replica_scopes(self, holder: str) -> set[str]:
        rows = self._session.scalars(
            select(tables.Replica.scope)
            .where(tables.Replica.holder != holder)
            .where(tables.Replica.seen >= self.now - SERVING_LEASE)
        )
        return set(rows)

    def count_tokens(self) -> int:
        return self._session.scalar(select(func.count()).select_from(tables.Token)) or 0

    def keys_for_public(self, token: str) -> list[str]:
        """The keys whose public id is exactly `token`: in no scope, or in any scope.
        (SQLite's LIKE ignores case, so the found keys are checked once more.)"""
        found = list(
            self._session.scalars(
                select(tables.Token.token).where(
                    or_(
                        tables.Token.token == token,
                        tables.Token.token.endswith(":" + token, autoescape=True),
                    )
                )
            )
        )
        return [key for key in found if public_id(key) == token]

    def task_keys(self, tasks: Collection[int]) -> dict[int, str]:
        """The token key of each task; a task that is not there is left out."""
        if not tasks:
            return {}
        rows = self._session.execute(
            select(tables.Task.id, tables.Task.token).where(tables.Task.id.in_(list(tasks)))
        )
        return {task: token for task, token in rows}

    def start_key_token(self, digest: str, key: str) -> str | None:
        """The token key that a start with this idempotency key made, if any."""
        row = self._session.get(tables.StartKey, (digest, key))
        return None if row is None else row.token

    def add_start_key(self, digest: str, key: str, token: str) -> None:
        self._session.add(tables.StartKey(digest=digest, key=key, token=token))
        self._session.flush()

    def leave_replicas(self, holder: str) -> None:
        self._session.execute(delete(tables.Replica).where(tables.Replica.holder == holder))

    def task_labels(self, tasks: Collection[int]) -> dict[int, dict[str, str]]:
        """The labels of each task's token; a task that is not there is left out."""
        if not tasks:
            return {}
        rows = self._session.execute(
            select(tables.Task.id, tables.Token.labels)
            .join(tables.Token, tables.Token.token == tables.Task.token)
            .where(tables.Task.id.in_(list(tasks)))
        )
        return {task: dict(labels) for task, labels in rows}

    def task_rows(self, tasks: Collection[int]) -> list[tuple[tables.Task, tables.Token]]:
        """Each task in `tasks` with its token; a task that is not there is left out."""
        if not tasks:
            return []
        rows = self._session.execute(
            select(tables.Task, tables.Token)
            .join(tables.Token, tables.Token.token == tables.Task.token)
            .where(tables.Task.id.in_(list(tasks)))
        )
        return [(task, token) for task, token in rows]

    def set_labels(self, token: str, labels: dict[str, str]) -> None:
        """The rows of a new token's labels."""
        for key, value in labels.items():
            self._session.add(tables.TokenLabel(token=token, key=key, value=value))
        self._session.flush()

    def find_tokens(
        self,
        status: str | None,
        limit: int,
        *,
        parent: str | None = None,
        labels: dict[str, str] | None = None,
        after: tuple[datetime, str] | None = None,
    ) -> list[tables.Token]:
        """Tokens, the most recently moved first; only those of `status`, if given; only
        the children of `parent`, if given; only those with each of `labels`; only those
        after `(entered_at, token)` in this order, if given."""
        query = select(tables.Token)
        if status is not None:
            query = query.where(tables.Token.status == status)
        if parent is not None:
            query = query.where(tables.Token.parent == parent)
        for clause in with_labels(labels):
            query = query.where(clause)
        if after is not None:
            at, token = utc(after[0]), after[1]
            query = query.where(
                or_(
                    tables.Token.entered_at < at,
                    and_(tables.Token.entered_at == at, tables.Token.token > token),
                )
            )
        query = query.order_by(tables.Token.entered_at.desc(), tables.Token.token).limit(limit)
        return list(self._session.scalars(query))

    def count_live(self) -> int:
        """How many tokens are active or paused."""
        query = (
            select(func.count())
            .select_from(tables.Token)
            .where(tables.Token.status.in_(("active", "paused")))
        )
        return self._session.scalar(query) or 0

    def children(self, parent: str) -> list[tables.Token]:
        """The tokens that `parent` started, in the order of their ids. Call it under
        the parent's lock: it is the children's lock too."""
        return list(
            self._session.scalars(
                select(tables.Token)
                .where(tables.Token.parent == parent)
                .order_by(tables.Token.token)
            )
        )

    def token_taken(self, token: str) -> bool:
        """Whether a token has this id, compared without regard to case. No lock: the
        engine asks it before it makes a child, under the parent's lock."""
        found = self._session.scalar(
            select(tables.Token.token)
            .where(func.lower(tables.Token.token) == token.lower())
            .limit(1)
        )
        return found is not None

    # ── tasks ───────────────────────────────────────────────────────────

    def queue_task(self, token: str, state: str, visit: int) -> tables.Task:
        """A queued task. Its id is known on return."""
        task = tables.Task(
            token=token, state=state, visit=visit, status="queued", queued_at=self.now
        )
        self._session.add(task)
        self._session.flush()
        return task

    def queue_collect_task(
        self, token: str, state: str, visit: int, event: str, payload: dict[str, Any] | None
    ) -> tables.Task:
        """A queued collector task of `event`, made in the token's `state` and `visit`.
        Its id is known on return."""
        task = tables.Task(
            token=token,
            state=state,
            visit=visit,
            status="queued",
            queued_at=self.now,
            kind="collect",
            event=event,
            payload=payload,
        )
        self._session.add(task)
        self._session.flush()
        return task

    def task(self, task_id: int) -> tables.Task | None:
        """The task, read again after its token's lock is taken: what was read before
        the lock can have changed while this transaction waited for it."""
        task = self._session.get(tables.Task, task_id)
        if task is None:
            return None
        self.lock_token(task.token)
        return self._session.get(tables.Task, task_id, populate_existing=True)

    def open_tasks(
        self, token: str, kind: Literal["state", "collect"] | None = None
    ) -> list[tables.Task]:
        """The token's tasks that are queued, reserved, claimed, waiting or waiting for a
        lock (`lock_wait`). With `kind`:
        state tasks or collector tasks only; None: both."""
        query = select(tables.Task).where(
            tables.Task.token == token,
            tables.Task.status.in_(("queued", "reserved", "claimed", "waiting", "lock_wait")),
        )
        if kind is not None:
            query = query.where(tables.Task.kind == kind)
        return list(self._session.scalars(query.order_by(tables.Task.id)))

    def claim_task(
        self,
        supervisor: str,
        holder: str,
        states: Collection[str],
        labels: dict[str, str] | None = None,
        limits: Sequence[Limit] = (),
        scope_keys: Sequence[str] = (),
    ) -> tuple[tables.Task, bool] | None:
        """Claim a task of one of `states` whose token is active and not busy: first
        one reserved for `holder`, then an open one, the oldest first. `<state>` names a
        state of the main workflow; `<workflow>/<state>` names a state of a child
        workflow; `@event:<name>` (`<workflow>/@event:<name>`) names a collector task.
        A task reserved for another holder is never taken. Two supervisors
        never take the same task. The bool: the task was reserved before this claim.

        With `limits`: the capacity locks come first, in sorted order, before any token
        lock; then a task is taken only if every limit that matches it stays at or
        below its `max`. A task held back by a limit is skipped, and the next one in
        claim order is tried, past the first `CANDIDATES`, until one is granted or none is
        left. `scope_keys` are the plane's, for the lock names."""
        for name in sorted({capacity_lock_name(limit, scope_keys) for limit in limits}):
            self.capacity_lock(name)
        counts: dict[int, int] = {}  # each limit's count, read at most once in this claim
        rank = case((tables.Task.status == "reserved", 0), else_=1)
        after: tuple[int, int] | None = None  # (rank, id) of the last candidate seen
        while True:
            query = (
                select(tables.Task, tables.Token, rank)
                .join(tables.Token, tables.Token.token == tables.Task.token)
                .where(
                    tables.Token.status == "active",  # a paused token's task waits
                    *with_labels(labels),
                    or_(
                        and_(tables.Task.kind == "state", _served(states), _claimable_by(holder)),
                        and_(
                            tables.Task.kind == "collect",
                            tables.Task.status == "queued",
                            _served_events(states),
                        ),
                    ),
                )
                .order_by(rank, tables.Task.id)
                .limit(CANDIDATES)
            )
            if after is not None:
                query = query.where(
                    or_(
                        rank > after[0],
                        and_(rank == after[0], tables.Task.id > after[1]),
                    )
                )
            candidates = self._session.execute(query).all()
            for first, first_row, _ in candidates:
                # The limits come first, on the page's unlocked read: labels are fixed at
                # start, and the claim name comes from the task. A held-back task is never
                # locked, so a claim over many of them holds no token lock for them.
                if self._held_back(limits, first_row, first, holder, counts):
                    continue  # held back by a limit: try the next one
                if not self.lock_token(first.token, wait=False):
                    continue  # its token is busy; the task is there next time
                if (found := self._reread(first.id, first.token, holder)) is None:
                    continue  # it changed after the first read
                task, row = found
                if self._held_back(limits, row, task, holder, counts):
                    continue  # pragma: no cover - it changed between the two reads
                reserved = task.status == "reserved"
                task.status, task.claimed_by = "claimed", supervisor
                task.holder, task.claimed_at = holder, self.now
                task.reserved_for = None
                task.attempt += 1
                return task, reserved
            if len(candidates) < CANDIDATES:
                return None
            last = candidates[-1]
            after = (last[2], last[0].id)  # the next page: past this one, in claim order

    def _held_back(
        self,
        limits: Sequence[Limit],
        row: tables.Token,
        task: tables.Task,
        holder: str,
        counts: dict[int, int],
    ) -> bool:
        """Whether a limit that matches the task holds it back. A limit's count is read
        once for the claim: the capacity locks keep it still, and this claim changes no
        task before it takes one."""
        name = claim_name(row, task)
        for index, limit in enumerate(limits):
            if not limit.matches(name, row.labels) or counted(limit, task, holder):
                continue
            if index not in counts:
                counts[index] = self.count_limit(limit, holder)
            if counts[index] + 1 > limit.max:
                return True
        return False

    def _reread(
        self, task_id: int, token: str, holder: str
    ) -> tuple[tables.Task, tables.Token] | None:
        """The task and its token, read again under the token's lock; None when the
        task can no longer be claimed by `holder`."""
        task = self._session.get(tables.Task, task_id, populate_existing=True)
        row = self._session.get(tables.Token, token, populate_existing=True)
        if (
            task is None
            or row is None
            or row.status != "active"
            or not (
                task.status == "queued"
                or (task.status == "reserved" and task.reserved_for == holder)
            )
        ):
            return None
        return task, row

    def capacity_lock(self, name: str) -> None:
        """Postgres: take the lock of one limit until this transaction ends, by a
        transaction-scoped advisory lock on the namespace and `name`. Take several in
        sorted order, before any token lock. SQLite: nothing (one writer)."""
        if not self._locks:
            return
        self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": lock_key(self._namespace, name)},
        )

    def count_limit(self, limit: Limit, holder: str) -> int:
        """How many tasks `limit` counts now: those whose token has its labels and whose
        claim name is one of its states, in status `claimed` (`held`: also `waiting` and
        `reserved`); with `per_holder`, only those of `holder`. A collector task is
        counted by `@event:` and its event, as a claim names it."""
        task = tables.Task
        counts: ColumnElement[bool] = task.status == "claimed"
        if limit.counting == "held":
            counts = task.status.in_(("claimed", "waiting"))
        if limit.per_holder:
            counts = and_(counts, task.holder == holder)
        if limit.counting == "held":
            reserved = task.status == "reserved"
            if limit.per_holder:
                reserved = and_(reserved, task.reserved_for == holder)
            counts = or_(counts, reserved)
        query = (
            select(func.count())
            .select_from(tables.Task)
            .join(tables.Token, tables.Token.token == tables.Task.token)
            .where(counts, *with_labels(dict(limit.labels)))
        )
        if limit.states is not None:
            names = list(limit.states)
            query = query.where(
                or_(
                    and_(tables.Task.kind == "state", _served(names)),
                    and_(tables.Task.kind == "collect", _served_events(names)),
                )
            )
        return self._session.scalar(query) or 0

    # ── locks ───────────────────────────────────────────────────────────

    def lock_key_lock(self, scope: str, name: str, key: str) -> None:
        """Postgres: take the lock of one lock key until this transaction ends. Take it
        only after the family lock, and several in sorted order. SQLite: nothing."""
        if not self._locks:
            return
        found = lock_key(self._namespace, f"{LOCK_KEY_LOCK}{scope}/{name}/{key}")
        if found in self._key_locks:
            return
        self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": found}
        )
        self._key_locks.add(found)

    def lock_row(self, scope: str, name: str, key: str) -> tables.Lock | None:
        """Who holds the lock key now, read again; None: nobody."""
        return self._session.scalar(
            select(tables.Lock)
            .where(tables.Lock.scope == scope, tables.Lock.name == name, tables.Lock.key == key)
            .execution_options(populate_existing=True)
        )

    def add_lock(self, scope: str, name: str, key: str, token: str) -> None:
        self._session.add(tables.Lock(scope=scope, name=name, key=key, token=token, since=self.now))
        self._session.flush()

    def delete_lock(self, row: tables.Lock) -> None:
        self._session.delete(row)
        self._session.flush()

    def enqueue(self, scope: str, name: str, key: str, token: str) -> int:
        """Put `token` at the end of the lock key's queue. Returns its position: 1 is
        the first in line."""
        row = tables.LockWait(scope=scope, name=name, key=key, token=token, at=self.now)
        self._session.add(row)
        self._session.flush()
        return self._position(row)

    def _position(self, row: tables.LockWait) -> int:
        query = (
            select(func.count())
            .select_from(tables.LockWait)
            .where(
                tables.LockWait.scope == row.scope,
                tables.LockWait.name == row.name,
                tables.LockWait.key == row.key,
                tables.LockWait.id <= row.id,
            )
        )
        return self._session.scalar(query) or 0

    def first_waiting(self, scope: str, name: str, key: str) -> tables.LockWait | None:
        """The first token in the lock key's queue, read again; None: nobody waits."""
        return self._session.scalar(
            select(tables.LockWait)
            .where(
                tables.LockWait.scope == scope,
                tables.LockWait.name == name,
                tables.LockWait.key == key,
            )
            .order_by(tables.LockWait.id)
            .limit(1)
            .execution_options(populate_existing=True)
        )

    def queue(self, scope: str, name: str, key: str) -> list[str]:
        """The tokens in the lock key's queue, first in line first."""
        return list(
            self._session.scalars(
                select(tables.LockWait.token)
                .where(
                    tables.LockWait.scope == scope,
                    tables.LockWait.name == name,
                    tables.LockWait.key == key,
                )
                .order_by(tables.LockWait.id)
            )
        )

    def leave_queue(self, token: str) -> None:
        """Take `token` out of every queue it waits in."""
        self._session.execute(
            delete(tables.LockWait)
            .where(tables.LockWait.token == token)
            .execution_options(synchronize_session=False)
        )

    def leave_queue_row(self, row: tables.LockWait) -> None:
        """Take one row out of its queue."""
        self._session.execute(
            delete(tables.LockWait)
            .where(tables.LockWait.id == row.id)
            .execution_options(synchronize_session=False)
        )

    def lock_wait_task(self, token: str) -> tables.Task | None:
        """The token's state task that waits for a lock, if it has one."""
        return self._session.scalar(
            select(tables.Task)
            .where(
                tables.Task.token == token,
                tables.Task.kind == "state",
                tables.Task.status == "lock_wait",
            )
            .order_by(tables.Task.id.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )

    def token_locks(self, tokens: Collection[str]) -> dict[str, list[dict[str, Any]]]:
        """For each token in `tokens` that holds or waits for a lock: `{name, key,
        position}` of each, where position 0 means that it holds the lock."""
        if not tokens:
            return {}
        found: dict[str, list[dict[str, Any]]] = {}
        held = self._session.execute(
            select(tables.Lock.token, tables.Lock.name, tables.Lock.key)
            .where(tables.Lock.token.in_(sorted(tokens)))
            .order_by(tables.Lock.name, tables.Lock.key)
        )
        for token, name, key in held:
            found.setdefault(token, []).append({"name": name, "key": key, "position": 0})
        waits = self._session.scalars(
            select(tables.LockWait)
            .where(tables.LockWait.token.in_(sorted(tokens)))
            .order_by(tables.LockWait.id)
        )
        for row in waits:
            position = self._position(row)
            found.setdefault(row.token, []).append(
                {"name": row.name, "key": row.key, "position": position}
            )
        return found

    def free_locks_with_waiters(self) -> list[tuple[str, str, str]]:
        """(scope, name, key) of each lock key that nobody holds and someone waits for."""
        held = exists().where(
            tables.Lock.scope == tables.LockWait.scope,
            tables.Lock.name == tables.LockWait.name,
            tables.Lock.key == tables.LockWait.key,
        )
        rows = self._session.execute(
            select(tables.LockWait.scope, tables.LockWait.name, tables.LockWait.key)
            .where(~held)
            .group_by(tables.LockWait.scope, tables.LockWait.name, tables.LockWait.key)
            .order_by(func.min(tables.LockWait.id))
        )
        return [(scope, name, key) for scope, name, key in rows]

    # ── presence ────────────────────────────────────────────────────────

    def touch_contact(self, holder: str) -> None:
        """Make now the holder's last contact: one value for the holder, in every scope.
        Call it last in a transaction, so that the row is locked for the shortest
        time and no one waits on it while holding another lock."""
        dialect = postgresql if self._locks else sqlite
        self._session.execute(
            dialect.insert(tables.Holder)
            .values(holder=holder, last_contact=self.now)
            .on_conflict_do_update(index_elements=["holder"], set_={"last_contact": self.now})
            .execution_options(synchronize_session=False)
        )

    def contact(self, holder: str) -> datetime | None:
        """The holder's last contact; None for a holder that never made contact."""
        return self._session.scalar(
            select(tables.Holder.last_contact).where(tables.Holder.holder == holder)
        )

    def quiet_candidates(
        self, *, before: datetime | None = None, token: str | None = None
    ) -> list[tuple[str, str, str, datetime]]:
        """The state tasks of active tokens that a holder has (claimed, waiting, or
        reserved for it) and has not been told about in this absence: (token, state,
        holder, last contact). With `before`: only holders whose contact is at or before
        it. With `token`: that token only."""
        holder = case(
            (tables.Task.status == "reserved", tables.Task.reserved_for),
            else_=tables.Task.holder,
        )
        query = (
            select(tables.Task.token, tables.Task.state, holder, tables.Holder.last_contact)
            .join(tables.Token, tables.Token.token == tables.Task.token)
            .join(tables.Holder, tables.Holder.holder == holder)
            .outerjoin(
                tables.QuietMark,
                and_(
                    tables.QuietMark.holder == holder, tables.QuietMark.token == tables.Task.token
                ),
            )
            .where(
                tables.Token.status == "active",
                tables.Task.kind == "state",
                tables.Task.status.in_(("claimed", "waiting", "reserved")),
                tables.QuietMark.token.is_(None),
                tables.Holder.last_contact.is_not(None),
            )
            .order_by(tables.Task.id)
        )
        if before is not None:
            query = query.where(tables.Holder.last_contact <= before)
        if token is not None:
            query = query.where(tables.Task.token == token)
        return [(t, s, h, c) for t, s, h, c in self._session.execute(query) if h and c]

    def back_marks(self, *, token: str | None = None) -> list[tuple[str, str, datetime]]:
        """The quiet marks whose holder made contact after the mark: (holder, token,
        since). With `token`: that token's only."""
        query = (
            select(tables.QuietMark.holder, tables.QuietMark.token, tables.QuietMark.since)
            .join(tables.Holder, tables.Holder.holder == tables.QuietMark.holder)
            .where(tables.Holder.last_contact > tables.QuietMark.since)
            .order_by(tables.QuietMark.since, tables.QuietMark.token)
        )
        if token is not None:
            query = query.where(tables.QuietMark.token == token)
        return [(h, t, s) for h, t, s in self._session.execute(query)]

    def add_mark(self, holder: str, token: str, since: datetime) -> None:
        """Remember that `token` was told its holder is quiet since `since`."""
        self._session.add(tables.QuietMark(holder=holder, token=token, since=since))
        self._session.flush()

    def delete_mark(self, holder: str, token: str) -> None:
        self._session.execute(
            delete(tables.QuietMark)
            .where(tables.QuietMark.holder == holder, tables.QuietMark.token == token)
            .execution_options(synchronize_session=False)
        )

    # ── released holders ────────────────────────────────────────────────

    def released(self, holder: str, labels: Mapping[str, str]) -> bool:
        """Whether `holder` was released for labels that `labels` has every pair of."""
        return any(
            has_labels(labels, row.labels)
            for row in self._session.scalars(
                select(tables.ReleasedHolder).where(tables.ReleasedHolder.holder == holder)
            )
        )

    def add_released(self, holder: str, labels: Mapping[str, str]) -> None:
        """Remember that `holder` was released for `labels`: a row for the same holder
        and equal labels is replaced."""
        for row in self._released_rows(holder):
            if dict(row.labels) == dict(labels):
                self._session.delete(row)
        self._session.add(tables.ReleasedHolder(holder=holder, labels=dict(labels), at=self.now))
        self._session.flush()

    def clear_released(self, holder: str, labels: Mapping[str, str]) -> None:
        """The holder claims with `labels`: forget each release whose labels are all in them."""
        for row in self._released_rows(holder):
            if has_labels(labels, row.labels):
                self._session.delete(row)
        self._session.flush()

    def _released_rows(self, holder: str) -> list[tables.ReleasedHolder]:
        return list(
            self._session.scalars(
                select(tables.ReleasedHolder).where(tables.ReleasedHolder.holder == holder)
            )
        )

    def release_timer(self, token: str) -> tables.Timer | None:
        """The token's pending release timer, if it has one."""
        return self._session.scalar(
            select(tables.Timer)
            .where(
                tables.Timer.token == token,
                tables.Timer.status == "pending",
                tables.Timer.kind == "release",
            )
            .order_by(tables.Timer.id.desc())
            .limit(1)
        )

    def holder_tasks(
        self, holder: str, digests: Collection[str] | None = None
    ) -> list[tables.Task]:
        """The tasks that `holder` has now: claimed or waiting with that holder, or
        reserved for it, the oldest first. With `digests`: only tasks of tokens in one of
        those scopes; None: every scope."""
        found = list(
            self._session.scalars(
                select(tables.Task)
                .where(
                    or_(
                        and_(
                            tables.Task.status.in_(("claimed", "waiting")),
                            tables.Task.holder == holder,
                        ),
                        and_(tables.Task.status == "reserved", tables.Task.reserved_for == holder),
                    )
                )
                .order_by(tables.Task.id)
            )
        )
        if digests is None:
            return found
        return [task for task in found if digest_of(task.token) in digests]

    def last_claim(self, supervisor: str) -> tables.Claim:
        """The last claim of `supervisor` that named a request id. Locked on Postgres
        until this transaction ends. Call it before any token lock.

        A supervisor with no claim yet gets a row with an empty request id, which no
        request id is equal to. The row is made first, so that the lock has a row to
        lock: two first claims with the same request id take turns, and the second
        is a repeat of the first."""
        if self._locked:  # pragma: no cover - a programming-error guard
            raise RuntimeError("a transaction locks a claim only when it holds no token lock")
        dialect = postgresql if self._locks else sqlite
        self._session.execute(
            dialect.insert(tables.Claim)
            .values(supervisor=supervisor, request="")
            .on_conflict_do_nothing(index_elements=["supervisor"])
        )
        row = self._session.get(
            tables.Claim, supervisor, populate_existing=True, with_for_update=self._locks
        )
        assert row is not None, "the claim row was made above"
        return row

    def remember_claim(self, supervisor: str, request: str, task: tables.Task | None) -> None:
        """Keep `request` and what it got (a task and its attempt, or no task) as the
        last claim of `supervisor`. It replaces the claim kept before."""
        self._session.merge(
            tables.Claim(
                supervisor=supervisor,
                request=request,
                task_id=None if task is None else task.id,
                attempt=None if task is None else task.attempt,
            )
        )
        self._session.flush()

    def renew_leases(self, holder: str, ids: Collection[int], until: datetime) -> set[int]:
        """Move the lease of each task in `ids` that `holder` still holds (claimed,
        by it, with no lease yet, or a lease that has not yet ended) to `until`.
        Returns those ids. A task whose lease already ended is not renewed: it is
        reported lost, even before the sweep that frees it runs. No token lock: one
        statement, so a heartbeat never waits for a token."""
        if not ids:
            return set()
        renewed = self._session.scalars(
            update(tables.Task)
            .where(
                tables.Task.id.in_(sorted(ids)),
                tables.Task.holder == holder,
                tables.Task.status == "claimed",
                or_(tables.Task.lease_until.is_(None), tables.Task.lease_until >= self.now),
            )
            .values(lease_until=until)
            .returning(tables.Task.id)
            .execution_options(synchronize_session=False)
        )
        return set(renewed)

    def current_holders(self, tokens: Collection[str]) -> dict[str, str]:
        """The holder of each token in `tokens` whose task is claimed, waiting or reserved
        now: the holder of a reserved task is the one it is reserved for."""
        if not tokens:
            return {}
        holder = case(
            (tables.Task.status == "reserved", tables.Task.reserved_for), else_=tables.Task.holder
        )
        rows = self._session.execute(
            select(tables.Task.token, holder).where(
                tables.Task.token.in_(sorted(tokens)),
                tables.Task.kind == "state",
                tables.Task.status.in_(("claimed", "waiting", "reserved")),
                holder.is_not(None),
            )
        )
        return {token: holder for token, holder in rows if holder is not None}

    def end_lease(self, task_id: int) -> bool:
        """End the lease of a claimed task, only if it is still over now. False if a
        heartbeat renewed it meanwhile. One guarded statement: on Postgres it waits
        for a heartbeat that changes the row, then checks the new lease. A heartbeat
        that comes later waits for this transaction, and finds the task no longer
        claimed."""
        ended = self._session.scalars(
            update(tables.Task)
            .where(
                tables.Task.id == task_id,
                tables.Task.status == "claimed",
                tables.Task.lease_until.is_not(None),
                tables.Task.lease_until < self.now,
            )
            .values(lease_until=None)
            .returning(tables.Task.id)
            .execution_options(synchronize_session=False)
        )
        return ended.first() is not None

    def expired_leases(self) -> list[int]:
        """The ids of the claimed tasks whose leases ended."""
        return list(
            self._session.scalars(
                select(tables.Task.id)
                .where(
                    tables.Task.status == "claimed",
                    tables.Task.lease_until.is_not(None),
                    tables.Task.lease_until < self.now,
                )
                .order_by(tables.Task.id)
            )
        )

    # ── timers ──────────────────────────────────────────────────────────

    def add_timer(
        self,
        token: str,
        state: str,
        visit: int,
        event: str,
        payload: dict[str, Any] | None,
        due_at: datetime,
        *,
        kind: str,
    ) -> tables.Timer:
        """A pending timer, set now. Its id is known on return."""
        timer = tables.Timer(
            token=token, state=state, visit=visit, event=event, payload=payload,
            set_at=self.now, due_at=due_at, status="pending", kind=kind,
        )  # fmt: skip
        self._session.add(timer)
        self._session.flush()
        return timer

    def pending_timers(self, token: str) -> list[tables.Timer]:
        return list(
            self._session.scalars(
                select(tables.Timer)
                .where(tables.Timer.token == token, tables.Timer.status == "pending")
                .order_by(tables.Timer.id)
            )
        )

    def due_timers(self) -> list[int]:
        """The ids of the pending timers that are due now, of active tokens."""
        return list(
            self._session.scalars(
                select(tables.Timer.id)
                .join(tables.Token, tables.Token.token == tables.Timer.token)
                .where(
                    tables.Timer.status == "pending",
                    tables.Timer.due_at <= self.now,
                    tables.Token.status == "active",
                )
                .order_by(tables.Timer.due_at, tables.Timer.id)
            )
        )

    def timer(self, timer_id: int) -> tables.Timer | None:
        """The timer, read again after its token's lock is taken."""
        timer = self._session.get(tables.Timer, timer_id)
        if timer is None:
            return None
        self.lock_token(timer.token)
        return self._session.get(tables.Timer, timer_id, populate_existing=True)

    # ── memory ──────────────────────────────────────────────────────────

    def memory(self, token: str, state: str) -> dict[str, Any]:
        rows = self._session.scalars(
            select(tables.Memory).where(tables.Memory.token == token, tables.Memory.state == state)
        )
        return {row.key: row.value for row in rows}

    def set_memory(self, token: str, state: str, key: str, value: Any) -> None:
        self._session.merge(tables.Memory(token=token, state=state, key=key, value=value))
        self._session.flush()

    def forget(self, token: str, state: str, key: str) -> bool:
        """Delete one key. False if it was not there."""
        row = self._session.get(tables.Memory, (token, state, key))
        if row is None:
            return False
        self._session.delete(row)
        self._session.flush()
        return True

    def delete_memory(self, token: str) -> None:
        """Delete all of the token's memory, of every state."""
        self._session.execute(delete(tables.Memory).where(tables.Memory.token == token))

    # ── purge ───────────────────────────────────────────────────────────

    def purge(self, tokens: Collection[str], *, family: str) -> None:
        """Delete every row that names one of `tokens`, in each table: the ledger, the
        tasks, the timers, the memory, the labels, the start keys, the quiet marks, the
        lock queue, the locks and the tokens. The notices of `family`, the top token of
        them all, go too, except those that a deliverer holds now and deletes itself. Call it
        under the family's lock.

        It never waits for a row of `claims` (see the lock order above). A
        supervisor's last claim can keep the id of a purged task: an id is never
        given again, so a repeat of that claim finds no task, and is a new claim."""
        keys = list(tokens)
        for start in range(0, len(keys), PURGE_CHUNK):
            chunk = keys[start : start + PURGE_CHUNK]
            for table in (
                tables.LedgerEntry, tables.Task, tables.Timer, tables.Memory,
                tables.TokenLabel, tables.StartKey, tables.Token,
                tables.QuietMark, tables.LockWait, tables.Lock,
            ):  # fmt: skip
                self._session.execute(
                    delete(table)
                    .where(table.token.in_(chunk))
                    .execution_options(synchronize_session=False)
                )
        # A deliverer can hold notices of the family now, and its handler can be the
        # caller of this purge: skip the rows that it locked, which it deletes itself.
        held_by_no_one = (
            select(tables.Notice.id)
            .where(tables.Notice.family == family)
            .with_for_update(skip_locked=True)
        )
        self._session.execute(
            delete(tables.Notice)
            .where(tables.Notice.id.in_(held_by_no_one))
            .execution_options(synchronize_session=False)
        )
        self._session.expunge_all()

    # ── the control plane ───────────────────────────────────────────────

    def control_plane(self) -> tables.ControlPlane:
        """The control plane's one row, locked on Postgres until this transaction ends."""
        row = self._session.get(
            tables.ControlPlane, 1, populate_existing=True, with_for_update=self._locks
        )
        if row is None:  # pragma: no cover - the migrations seed this row
            row = tables.ControlPlane(id=1)
            self._session.add(row)
            self._session.flush()
        return row


def _free(row: tables.ControlPlane, holder: str, now: datetime) -> bool:
    """SQLite: whether `holder` may take the database. Yes when no one holds it, when
    `holder` holds it, or when the hold lapsed."""
    if row.serving is None or row.serving == holder or row.since is None:
        return True
    return row.since + SERVING_LEASE < now


def _claimable_by(holder: str) -> ColumnElement[bool]:
    """The tasks `holder` may take: the open ones, and those reserved for it."""
    return or_(
        tables.Task.status == "queued",
        and_(tables.Task.status == "reserved", tables.Task.reserved_for == holder),
    )


def _by_workflow(
    states: Collection[str], column: InstrumentedAttribute[Any], *, events: bool
) -> ColumnElement[bool]:
    """The tasks whose `column` is one of the names in `states` of the wanted kind: the
    event claim names `@event:<name>` (`events`), or the state names."""
    by_workflow: dict[str, set[str]] = {}
    for name in states:
        workflow, _, state = name.rpartition("/")
        if state.startswith(EVENT_CLAIM) == events:
            by_workflow.setdefault(workflow, set()).add(state.removeprefix(EVENT_CLAIM))
    found: list[ColumnElement[bool]] = []
    for workflow, names in sorted(by_workflow.items()):
        own = tables.Token.workflow.is_(None) if not workflow else tables.Token.workflow == workflow
        found.append(and_(own, column.in_(sorted(names))))
    return or_(*found) if found else false()


def claim_state_name(row: tables.Token, state: str) -> str:
    """`state` as a claim names it: `<workflow>/<state>` for a child token."""
    return state if row.workflow is None else f"{row.workflow}/{state}"


def collector_name(row: tables.Token, task: tables.Task) -> str:
    """The name that a claim gives a collector task: `@event:<name>`, with the workflow."""
    return claim_state_name(row, f"{EVENT_CLAIM}{task.event}")


def claim_name(row: tables.Token, task: tables.Task) -> str:
    """The name that a claim gives the task: its state, or `@event:<name>` for a
    collector task (`<workflow>/` first for a child token)."""
    if task.kind == "state":
        return claim_state_name(row, task.state)
    return collector_name(row, task)


def counted(limit: Limit, task: tables.Task, holder: str) -> bool:
    """Whether `task` already counts for `limit`: a task reserved for `holder` under
    `held` counting. A limit never holds it back, even when the count is over `max`:
    reservations made outside a claim can push it there."""
    return limit.counting == "held" and task.status == "reserved" and task.reserved_for == holder


def _served(states: Collection[str]) -> ColumnElement[bool]:
    """The state tasks of `states`: `<state>` for the main workflow, whose tokens have no
    workflow; `<workflow>/<state>` for a child workflow. A name `@event:<name>` is not
    a state."""
    return _by_workflow(states, tables.Task.state, events=False)


def _served_events(states: Collection[str]) -> ColumnElement[bool]:
    """The collector tasks that `states` name: `@event:<name>` for the main workflow,
    `<workflow>/@event:<name>` for a child workflow."""
    return _by_workflow(states, tables.Task.event, events=True)
