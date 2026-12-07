"""Hard capacity across replicas on Postgres: claims at the same moment never exceed
`max` (spec 6c; the capacity locks)."""

import threading
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import create_engine, text

from stateous import ControlPlane, Limit
from stateous.control.store.store import database_url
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
