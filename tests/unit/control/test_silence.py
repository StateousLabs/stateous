"""`on_silence="wait"`: a lease that ends is silence, not a failed attempt."""

from typing import Any

import pytest

from stateous.control.engine import AttemptOver, Engine
from stateous.model.wire import Outcome, TaskGrant

from .support import Clock, kinds, new_engine


def document(on_silence: str | None, *, retries: int = 1) -> dict[str, Any]:
    work: dict[str, Any] = {"retries": retries, "emits": ["done"]}
    if on_silence is not None:
        work["on_silence"] = on_silence
    return {
        "stateous": 1,
        "workflow": "w",
        "states": {"work": work},
        "events": {"done": {}},
        "transitions": [
            {"from": "__start__", "to": "work"},
            {"from": "work", "to": "__end__", "on": "done"},
            {"from": "work", "to": "work", "on": "holder_lost"},
            {"from": "work", "to": "__end__", "on": "error"},
        ],
        "schemas": {},
    }


def failures(engine: Engine, grant: TaskGrant, clock: Clock) -> tuple[str, int, str | None]:
    with engine.store.transaction(clock()) as tx:
        task = tx.task(grant.task)
        assert task is not None
        return task.status, task.failures, task.reserved_for


def claim(engine: Engine, holder: str = "h1") -> TaskGrant:
    grant = engine.claim(holder, ["work"])
    assert grant is not None
    return grant


def go_silent(engine: Engine, clock: Clock) -> None:
    clock.advance(minutes=3)  # past the default 2-minute lease
    engine.tick()


def test_a_lease_end_under_wait_adds_no_failure_and_reserves_the_task_for_its_holder() -> None:
    clock = Clock()
    engine = new_engine(document("wait"), clock=clock)
    engine.start("T-1", {})
    grant = claim(engine)

    go_silent(engine, clock)

    assert failures(engine, grant, clock) == ("reserved", 0, "h1")
    assert kinds(engine, "T-1")[-1] == "task_silent"
    silent = engine.history("T-1")[-1]
    assert silent.data == {"holder": "h1", "attempt": 1}
    assert "task_failed" not in kinds(engine, "T-1")


def test_the_next_grant_after_silence_is_the_next_attempt_and_the_old_report_is_attempt_over() -> (
    None
):
    clock = Clock()
    engine = new_engine(document("wait"), clock=clock)
    engine.start("T-1", {})
    grant = claim(engine)
    engine.set_memory(grant.task, "plan", "s-1", attempt=1, supervisor="h1")
    go_silent(engine, clock)

    assert engine.claim("h2", ["work"]) is None  # reserved for h1 alone
    again = claim(engine)

    assert again.attempt == 2
    assert again.memory == {"plan": "s-1"}
    assert again.reserved is True
    with pytest.raises(AttemptOver):
        engine.report(grant.task, Outcome(kind="event", event="done"), supervisor="h1", attempt=1)


def test_with_retries_5_the_6th_failure_gives_error_whatever_the_silent_lease_ends() -> None:
    clock = Clock()
    engine = new_engine(document("wait", retries=5), clock=clock)
    engine.start("T-1", {})
    failed = Outcome(kind="failed", error="boom")

    for number in range(1, 7):
        for _ in range(3):  # three silences before each failed report
            claim(engine)
            go_silent(engine, clock)
        grant = claim(engine)
        engine.report(grant.task, failed, supervisor="h1")
        if number < 6:
            assert engine.get("T-1").state == "work"
            assert engine.get("T-1").status == "active"

    assert engine.get("T-1").status == "completed"  # work --error--> END
    assert kinds(engine, "T-1").count("task_failed") == 6
    assert kinds(engine, "T-1").count("task_silent") == 18


def test_a_lease_end_under_retry_is_still_a_failed_attempt() -> None:
    clock = Clock()
    engine = new_engine(document(None), clock=clock)
    engine.start("T-1", {})
    grant = claim(engine)

    go_silent(engine, clock)

    assert failures(engine, grant, clock) == ("queued", 1, None)
    assert kinds(engine, "T-1")[-2:] == ["task_failed", "task_retrying"]
    assert "task_silent" not in kinds(engine, "T-1")
