"""Hard capacity across replicas on Postgres: claims at the same moment never exceed
`max` (spec 6c; the capacity locks)."""

import threading
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import create_engine, text

from stateous import ControlPlane, Limit
from stateous.control.store.store import Transaction, database_url
from stateous.model.wire import TaskGrant

from ..conftest import fresh_postgres_database, needs_postgres
from ..unit.control.test_capacity import starved_claims, two_states
from .test_locks import at_once

pytestmark = needs_postgres

MAX = 3
TASKS = 30
THREADS = 8
LIMIT = [Limit("sub:ACME", MAX, labels={"team": "a"})]


def replica(url: str) -> ControlPlane:
    return ControlPlane(
        two_states(),
        database=url,
        namespace="flow",
        migrate=True,
        exclusive=False,
        capacity=lambda caller, labels: LIMIT,
    )


@pytest.fixture
def url() -> str:
    return fresh_postgres_database()


@pytest.fixture
def planes(url: str) -> Iterator[tuple[ControlPlane, ControlPlane]]:
    first, second = replica(url), replica(url)
    try:
        yield first, second
    finally:
        first.close()
        second.close()


def claimed_now(url: str) -> int:
    engine = create_engine(database_url(url))
    with engine.connect() as connection:
        found = connection.execute(
            text("SELECT count(*) FROM flow.tasks WHERE status = 'claimed'")
        ).scalar_one()
    engine.dispose()
    return int(found)


def test_racing_claims_on_two_planes_never_exceed_max(
    planes: tuple[ControlPlane, ControlPlane], url: str
) -> None:
    first, second = planes
    for n in range(TASKS):
        first.start(f"T-{n}", {}, labels={"team": "a"})
    peaks: list[int] = []
    done = threading.Event()

    def watch() -> None:
        while not done.is_set():
            peaks.append(claimed_now(url))

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        results = at_once(
            2 * THREADS,
            lambda i: (first, second)[i % 2].claim(f"sup-{i}", ["work"], labels={"team": "a"}),
        )
    finally:
        done.set()
        watcher.join(timeout=30)

    errors = [r for r in results if isinstance(r, Exception)]
    assert not errors
    granted: list[Any] = [r for r in results if isinstance(r, TaskGrant)]
    assert len(granted) == MAX  # exactly max succeed, no more and no fewer
    assert len({g.task for g in granted}) == MAX
    assert claimed_now(url) == MAX
    assert max(peaks, default=0) <= MAX


def test_claims_in_a_loop_never_exceed_max(
    planes: tuple[ControlPlane, ControlPlane], url: str
) -> None:
    first, second = planes
    for n in range(TASKS):
        first.start(f"T-{n}", {}, labels={"team": "a"})
    seen: list[int] = []

    def work(i: int) -> int:
        plane = (first, second)[i % 2]
        won = 0
        for round_ in range(4):
            grant = plane.claim(f"sup-{i}-{round_}", ["work"], labels={"team": "a"})
            seen.append(claimed_now(url))
            if grant is not None:
                won += 1
        return won

    results = at_once(2 * THREADS, work)

    assert all(isinstance(r, int) for r in results)
    assert sum(results) == MAX  # nothing is reported, so the places never free
    assert max(seen) <= MAX


def test_a_task_behind_twenty_held_back_ones_is_still_granted_on_postgres() -> None:
    assert starved_claims(fresh_postgres_database(), namespace="flow") == ["A-0", "B-1", None]


def test_a_claim_over_held_back_tasks_locks_no_token_for_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """25 tasks of org A are held back by their limit, and one of org B is granted. The
    held-back tasks are skipped on the unlocked read, so only the granted task's token is
    try-locked, and its limit is counted once. A second connection counts the advisory
    locks that the claim holds at the moment it takes the task: the capacity locks, the
    one token, and no lock for the 25 skipped tokens."""
    url = fresh_postgres_database()
    admin = create_engine(database_url(url))
    locked: list[str] = []
    counted: list[str] = []
    held: list[int] = []
    original_lock = Transaction.lock_token
    original_count = Transaction.count_limit
    original_reread = Transaction._reread  # pyright: ignore[reportPrivateUsage]

    def lock_token(self: Transaction, token: str, *, wait: bool = True) -> bool:
        if not wait:
            locked.append(token)
        return original_lock(self, token, wait=wait)

    def count_limit(self: Transaction, limit: Limit, holder: str) -> int:
        counted.append(limit.key)
        return original_count(self, limit, holder)

    def reread(self: Transaction, task_id: int, token: str, holder: str) -> Any:
        with admin.connect() as other:
            held.append(
                other.scalar(
                    text(
                        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND database = "
                        "(SELECT oid FROM pg_database WHERE datname = current_database())"
                    )
                )
                or 0
            )
        return original_reread(self, task_id, token, holder)

    monkeypatch.setattr(Transaction, "lock_token", lock_token)
    monkeypatch.setattr(Transaction, "count_limit", count_limit)
    monkeypatch.setattr(Transaction, "_reread", reread)

    assert starved_claims(url, namespace="flow")[:2] == ["A-0", "B-1"]

    # The claim of A-0: the A task is the first candidate. The claim of B-1 follows 25
    # held-back tasks of A.
    assert len(locked) == 2  # A-0, then only B-1 on the second claim
    assert locked[-1] == "B-1"
    assert counted.count("org:A") <= 3  # once for each claim (three claims), never once a task
    assert max(held) <= 8  # the serving lock, capacity locks and one token; not 26+
    admin.dispose()
