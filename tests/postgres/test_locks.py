"""Locks across replicas on Postgres: one lock key never has two holders, and the
grants that follow releases never fail a call (6.2; plan review M9)."""

import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from sqlalchemy import create_engine, text

from stateous import ControlPlane
from stateous.control.store.store import database_url
from stateous.model.wire import Outcome, TaskGrant

from ..conftest import fresh_postgres_database, needs_postgres
from ..unit.control.test_locks import document

pytestmark = needs_postgres

TOKENS = 20


def replica(url: str) -> ControlPlane:
    return ControlPlane(document(), database=url, namespace="flow", migrate=True, exclusive=False)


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


def at_once(count: int, work: Callable[[int], Any]) -> list[Any]:
    """Run `work(i)` in `count` threads that start together. Returns results or errors."""
    barrier = threading.Barrier(count)
    results: list[Any] = [None] * count

    def run(i: int) -> None:
        barrier.wait()
        try:
            results[i] = work(i)
        except Exception as error:
            results[i] = error

    threads = [threading.Thread(target=run, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    return results


def claimed_per_key(url: str) -> dict[str, int]:
    """How many tasks of the holding states are claimed now, per sprint label."""
    engine = create_engine(database_url(url))
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT l.value, count(*) FROM flow.tasks t "
                "JOIN flow.token_labels l ON l.token = t.token AND l.key = 'sprint' "
                "WHERE t.status = 'claimed' AND t.state IN ('merging', 'ci', 'conflict') "
                "GROUP BY l.value"
            )
        ).all()
    engine.dispose()
    return {str(value): int(count) for value, count in rows}


def test_two_tokens_race_for_one_lock_and_the_other_gets_it_after_the_release(
    planes: tuple[ControlPlane, ControlPlane],
) -> None:
    first, second = planes

    at_once(
        2,
        lambda i: (first, second)[i].start(f"T-{i}", {"repo": "r"}, labels={"sprint": "s1"}),
    )

    positions = {t: first.get(t).locks[0]["position"] for t in ("T-0", "T-1")}
    assert sorted(positions.values()) == [0, 1]
    holder = next(t for t, p in positions.items() if p == 0)
    waiter = next(t for t, p in positions.items() if p == 1)
    assert first.lock("lane", "s1:r").holder_token == holder

    second.fire(holder, "abandon")

    assert first.get(waiter).locks == [{"name": "lane", "key": "s1:r", "position": 0}]
    assert first.lock("lane", "s1:r").holder_token == waiter


def test_two_planes_never_give_one_lock_key_to_two_tokens(
    planes: tuple[ControlPlane, ControlPlane], url: str
) -> None:
    first, second = planes
    for n in range(TOKENS):
        (first, second)[n % 2].start(f"T-{n}", {"repo": "r"}, labels={"sprint": f"s{n % 2}"})
    over: list[dict[str, int]] = []

    def work(i: int) -> int:
        plane = (first, second)[i % 2]
        done = 0
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            grant = plane.claim(f"sup-{i}", ["merging", "ci", "conflict"])
            if grant is None:
                if all(plane.get(f"T-{n}").state == "after" for n in range(TOKENS)):
                    return done
                time.sleep(0.01)
                continue
            counts = claimed_per_key(url)
            if any(count > 1 for count in counts.values()):
                over.append(counts)
            plane.report(
                grant.task, Outcome(kind="event", event=step(grant)), supervisor=f"sup-{i}"
            )
            done += 1
        return done

    results = at_once(4, work)

    assert [r for r in results if isinstance(r, Exception)] == []
    assert over == []
    assert all(first.get(f"T-{n}").state == "after" for n in range(TOKENS))


def test_lock_grants_under_contention_never_fail_a_call(
    planes: tuple[ControlPlane, ControlPlane],
) -> None:
    first, second = planes
    per_thread = 6

    def work(i: int) -> list[str]:
        plane = (first, second)[i % 2]
        mine = [f"T-{i}-{n}" for n in range(per_thread)]
        for n, token in enumerate(mine):
            plane.start(token, {"repo": "r"}, labels={"sprint": f"s{n % 2}"})
        left = list(mine)
        deadline = time.monotonic() + 60
        while left and time.monotonic() < deadline:
            for token in list(left):
                found = plane.get(token)
                if found.locks and found.locks[0]["position"] == 0:
                    plane.fire(token, "merged")  # merging -> ci keeps it
                    plane.fire(token, "green")  # ci -> after releases it
                    left.remove(token)
            time.sleep(0.005)
        return left

    results = at_once(6, work)

    assert [r for r in results if isinstance(r, Exception)] == []
    assert results == [[]] * 6  # every waiter was granted, without a tick
    for key in ("s0:r", "s1:r"):
        state = first.lock("lane", key)
        assert (state.holder_token, state.queue) == (None, [])


def step(grant: TaskGrant) -> str:
    """The way on: every third token goes through `conflict` once."""
    if grant.state == "merging":
        number = int(grant.token.rpartition("-")[2])
        return "conflicted" if number % 3 == 0 and grant.visit == 1 else "merged"
    return "green" if grant.state == "ci" else "fixed"
