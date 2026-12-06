"""`run_limit`: each attempt may run for a set time, counted from its claim."""

from typing import Any

from stateous.control.engine import Engine
from stateous.model.wire import Outcome, TaskGrant

from .support import Clock, kinds, new_engine

HOLDER = "h1"


def document(
    *, run_limit: str = "60m", retries: int = 0, on_silence: str | None = None, take: bool = True
) -> dict[str, Any]:
    work: dict[str, Any] = {"run_limit": run_limit, "retries": retries, "emits": ["done", "ask"]}
    if on_silence is not None:
        work["on_silence"] = on_silence
    transitions: list[dict[str, Any]] = [
        {"from": "__start__", "to": "work"},
        {"from": "work", "to": "__end__", "on": "done"},
        {"from": "work", "to": "work", "on": "ask"},
        {"from": "work", "to": "__end__", "on": "error"},
        {"from": "work", "to": "work", "on": "holder_lost"},
    ]
    if take:
        transitions.append({"from": "work", "to": "__end__", "on": "run_limit"})
    return {
        "stateous": 1,
        "workflow": "w",
        "states": {"work": work},
        "events": {"done": {}, "ask": {}},
        "transitions": transitions,
        "schemas": {},
    }


def claim(engine: Engine, holder: str = HOLDER) -> TaskGrant:
    grant = engine.claim(holder, ["work"])
    assert grant is not None
    return grant


def hold_for(
    engine: Engine, clock: Clock, grant: TaskGrant, minutes: int, holder: str = HOLDER
) -> None:
    """Move the clock `minutes` ahead in steps of 1 minute, with a heartbeat and a tick
    after each, so the lease never ends (it is 2 minutes). A test that expects the task to
    be still held asserts it itself."""
    for _ in range(minutes):
        clock.advance(minutes=1)
        engine.heartbeat(holder, [grant.task])  # a task that is over is listed lost: fine
        engine.tick()


def limits(engine: Engine, token: str = "T-1") -> list[Any]:
    """What became of each expiry: taken by a transition, or dropped."""
    outcomes = ("event_accepted", "event_dropped")
    return [
        e
        for e in engine.history(token)
        if e.kind in outcomes and e.data.get("event") == "run_limit"
    ]


def test_the_run_limit_counts_from_the_claim_not_from_entering() -> None:
    clock = Clock()
    engine = new_engine(document(), clock=clock)
    engine.start("T-1", {})
    clock.advance(minutes=50)
    engine.tick()
    grant = claim(engine)

    hold_for(engine, clock, grant, 50)
    assert not limits(engine)  # 100 minutes after entering, 50 after the claim
    assert engine.get("T-1").status == "active"
    assert engine.heartbeat(HOLDER, [grant.task]) == []  # the lease is held

    hold_for(engine, clock, grant, 9)
    assert not limits(engine)
    clock.advance(minutes=1)
    engine.tick()

    assert [e.kind for e in limits(engine)] == ["event_accepted"]


def test_the_run_limit_is_not_counted_while_the_task_is_queued_or_reserved() -> None:
    clock = Clock()
    engine = new_engine(document(), clock=clock)
    engine.start("T-1", {})
    for _ in range(24):  # queued for 2 hours
        clock.advance(minutes=5)
        engine.tick()
    assert not limits(engine)
    assert engine.get("T-1").status == "active"

    grant = claim(engine)
    hold_for(engine, clock, grant, 59)
    assert not limits(engine)
    hold_for(engine, clock, grant, 2)

    assert len(limits(engine)) == 1  # control: it does fire, once, 60 minutes after the claim


def test_a_run_limit_is_not_counted_while_the_task_is_reserved() -> None:
    clock = Clock()
    engine = new_engine(document(on_silence="wait"), clock=clock)
    engine.start("T-1", {})
    claim(engine)
    clock.advance(minutes=3)
    engine.tick()  # the lease ends under wait: reserved for h1
    for _ in range(24):
        clock.advance(minutes=5)
        engine.tick()

    assert not limits(engine)
    assert engine.get("T-1").status == "active"


def test_a_run_limit_taken_by_a_transition_cancels_the_task_and_the_heartbeat_lists_it_lost() -> (
    None
):
    clock = Clock()
    engine = new_engine(document(), clock=clock)
    engine.start("T-1", {})
    grant = claim(engine)

    hold_for(engine, clock, grant, 59)
    assert engine.heartbeat(HOLDER, [grant.task]) == []
    clock.advance(minutes=1)
    engine.tick()

    accepted = [e for e in limits(engine) if e.kind == "event_accepted"]
    assert accepted[0].data["payload"] == {"holder": HOLDER, "attempt": 1}
    assert engine.get("T-1").status == "completed"
    assert engine.heartbeat(HOLDER, [grant.task]) == [grant.task]


def test_each_attempt_gets_the_full_run_limit_again() -> None:
    clock = Clock()
    engine = new_engine(document(retries=1), clock=clock)
    engine.start("T-1", {})
    first = claim(engine)
    hold_for(engine, clock, first, 50)
    engine.report(first.task, Outcome(kind="failed", error="boom"), supervisor=HOLDER)
    second = claim(engine)
    assert second.attempt == 2

    hold_for(engine, clock, second, 50)
    assert not limits(engine)  # 100 minutes after the first claim, 50 after the second
    assert engine.heartbeat(HOLDER, [second.task]) == []
    hold_for(engine, clock, second, 11)

    taken = [e for e in limits(engine) if e.kind == "event_accepted"]
    assert [e.data["payload"]["attempt"] for e in taken] == [2]


def test_the_run_limit_timer_stops_at_a_lease_end_under_wait() -> None:
    clock = Clock()
    engine = new_engine(document(on_silence="wait"), clock=clock)
    engine.start("T-1", {})
    claim(engine)
    clock.advance(minutes=3)
    engine.tick()  # silence: lease ended
    assert "task_silent" in kinds(engine, "T-1")

    for _ in range(30):  # two and a half hours of ticks
        clock.advance(minutes=5)
        engine.tick()

    assert not limits(engine)
    assert engine.get("T-1").status == "active"


def test_the_run_limit_stops_when_the_attempt_reports() -> None:
    clock = Clock()
    engine = new_engine(document(), clock=clock)
    engine.start("T-1", {})
    grant = claim(engine)
    hold_for(engine, clock, grant, 30)
    engine.report(grant.task, Outcome(kind="waiting"), supervisor=HOLDER)
    for _ in range(24):
        clock.advance(minutes=5)
        engine.tick()

    assert not limits(engine)
    assert engine.get("T-1").status == "active"

    # control: the same setup without the report fires at 61 minutes
    other = new_engine(document(), clock=(second := Clock()))
    other.start("T-1", {})
    again = claim(other)
    hold_for(other, second, again, 61)
    assert len(limits(other)) == 1


def test_an_unhandled_run_limit_is_recorded_event_dropped_and_the_token_stays() -> None:
    clock = Clock()
    engine = new_engine(document(take=False), clock=clock)  # a hand-made graph document
    engine.start("T-1", {})
    grant = claim(engine)

    hold_for(engine, clock, grant, 61)

    dropped = [e for e in engine.history("T-1") if e.kind == "event_dropped"]
    assert len(dropped) == 1
    assert dropped[0].data["event"] == "run_limit"
    assert "no transition" in dropped[0].data["reason"]
    assert engine.get("T-1").status == "active"
    assert engine.heartbeat(HOLDER, [grant.task]) == []  # still claimed, lease held


def test_a_run_limit_whose_guards_all_miss_is_event_dropped_and_the_token_stays() -> None:
    clock = Clock()
    doc = document(take=False, retries=1)
    doc["transitions"].append(
        {"from": "work", "to": "__end__", "on": "run_limit", "when": "count('run_limit') < 0"}
    )
    engine = new_engine(doc, clock=clock)
    engine.start("T-1", {})
    grant = claim(engine)

    hold_for(engine, clock, grant, 61)

    dropped = [e for e in engine.history("T-1") if e.kind == "event_dropped"]
    assert len(dropped) == 1
    assert dropped[0].data["event"] == "run_limit"
    assert dropped[0].data["reason"] == "no guard matched 'run_limit' from 'work', and no otherwise"
    assert engine.get("T-1").status == "active"
    assert engine.heartbeat(HOLDER, [grant.task]) == []


def test_a_run_limit_that_two_overlapping_guards_both_match_is_dropped_and_the_token_stays() -> (
    None
):
    clock = Clock()
    doc = document(take=False, retries=1)
    doc["transitions"] += [
        {"from": "work", "to": "__end__", "on": "run_limit", "when": "count('run_limit') >= 0"},
        {"from": "work", "to": "work", "on": "run_limit", "when": "count('run_limit') >= 1"},
    ]  # a hand-made graph file: the compiler refuses guards that can both hold
    engine = new_engine(doc, clock=clock)
    engine.start("T-1", {})
    grant = claim(engine)

    hold_for(engine, clock, grant, 61)

    [dropped] = [e for e in engine.history("T-1") if e.kind == "event_dropped"]
    assert dropped.data["event"] == "run_limit"
    assert "matched more than one guard" in dropped.data["reason"]
    assert engine.get("T-1").status == "active"  # never failed
    assert engine.heartbeat(HOLDER, [grant.task]) == []
