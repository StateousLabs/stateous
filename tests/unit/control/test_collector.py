"""The event collector, control side (5): `event_collected`, collector tasks, their claim,
report, retries, pause and holder views."""

from datetime import timedelta
from typing import Any

import pytest

from stateous.control.engine import Engine
from stateous.control.errors import (
    EventNotAllowed,
    InvalidArgument,
    InvalidPayload,
    TaskNotHeld,
)
from stateous.control.graph import Graph
from stateous.control.store import Store
from stateous.control.views import TaskRef
from stateous.model.wire import Outcome, Schedule, TaskGrant

from .support import Clock, kinds, new_engine

CLAIM = "@event:answer_noted"
NOTE = {"n": 1}
DONE = Outcome(kind="done")


def document(
    *,
    start: str = "work",
    retries: int = 0,
    own: tuple[str, ...] = (),
    run_limit: str | None = None,
    on_silence: str | None = None,
) -> dict[str, Any]:
    """`work` has no transition on `answer_noted` (the collector takes it); `review` ends
    on it; `gated` has a guarded one that misses `{"n": 1}`... and a guarded
    `holder_quiet` that misses. `limited` has a run limit and no `run_limit` transition."""
    limited: dict[str, Any] = {"emits": ["finished"]}
    if on_silence is not None:
        limited["on_silence"] = on_silence
    if run_limit is not None:
        limited["run_limit"] = run_limit
    return {
        "stateous": 1,
        "workflow": "w",
        "states": {
            "work": {"emits": ["done"]},
            "review": {"emits": ["approved", "go"]},
            "gated": {"emits": ["opened"]},
            "limited": limited,
        },
        "events": {
            "done": {},
            "approved": {},
            "go": {},
            "opened": {},
            "finished": {},
            "answer_noted": {"payload": "Note", "collect": True, "retries": retries},
        },
        "collect": {name: {"retries": retries} for name in own},
        "transitions": [
            {"from": "__start__", "to": start},
            {"from": "work", "to": "review", "on": "done"},
            {"from": "work", "to": "__end__", "on": "error"},
            {"from": "review", "to": "__end__", "on": "approved"},
            {"from": "review", "to": "work", "on": "go"},
            {"from": "review", "to": "__end__", "on": "answer_noted"},
            {"from": "gated", "to": "__end__", "on": "opened"},
            {"from": "gated", "to": "__end__", "on": "answer_noted", "when": "payload.n == 2"},
            {"from": "gated", "to": "__end__", "on": "holder_quiet", "when": "payload.x == 1"},
            {"from": "limited", "to": "__end__", "on": "finished"},
        ],
        "schemas": {
            "Note": {
                "type": "object",
                "properties": {"n": {"type": "integer"}},
                "required": ["n"],
            }
        },
    }


def collected(engine: Engine, token: str = "T-1") -> list[Any]:
    return [e for e in engine.history(token) if e.kind == "event_collected"]


def claim_collector(engine: Engine, holder: str = "h1", name: str = CLAIM) -> TaskGrant:
    grant = engine.claim(holder, [name])
    assert grant is not None
    return grant


def started(**options: Any) -> tuple[Engine, Clock]:
    clock = Clock()
    engine = new_engine(document(**options), clock=clock)
    engine.start("T-1", {})
    return engine, clock


def snapshot(engine: Engine) -> tuple[Any, ...]:
    """Token state and visit, its state task, and its pending timers, as a test compares them."""
    token = engine.get("T-1")
    with engine.store.transaction(engine.clock()) as tx:
        tasks = [
            (t.id, t.status, t.attempt, t.lease_until)
            for t in tx.open_tasks("T-1")
            if t.kind == "state"
        ]
        timers = [(t.id, t.event, t.due_at) for t in tx.pending_timers("T-1")]
    return token.state, token.visit, tasks, timers


def test_an_event_a_transition_takes_is_never_collected() -> None:
    engine, _ = started(start="review")

    engine.fire("T-1", "answer_noted", NOTE)

    assert engine.get("T-1").status == "completed"
    assert not collected(engine)
    assert engine.claim("h1", [CLAIM]) is None


def test_a_fired_event_whose_guards_all_miss_is_event_not_allowed_and_never_collected() -> None:
    engine, _ = started(start="gated")

    with pytest.raises(EventNotAllowed, match="no guard matched"):
        engine.fire("T-1", "answer_noted", NOTE)

    assert not collected(engine)
    assert engine.claim("h1", [CLAIM]) is None
    assert engine.get("T-1").state == "gated"


def test_a_stateous_event_whose_guards_all_miss_is_dropped_not_collected() -> None:
    engine, clock = started(start="gated", own=("holder_quiet",))
    grant = engine.claim("h1", ["gated"])
    assert grant is not None
    engine.report(grant.task, Outcome(kind="waiting"), supervisor="h1")
    clock.advance(minutes=30)
    engine.tick()

    dropped = [e for e in engine.history("T-1") if e.kind == "event_dropped"]
    assert [e.data["event"] for e in dropped] == ["holder_quiet"]
    assert "no guard matched" in dropped[0].data["reason"]
    assert not collected(engine)
    assert engine.get("T-1").state == "gated"


def test_an_event_no_transition_takes_is_collected_and_queues_a_collector_task() -> None:
    engine, _ = started()

    engine.fire("T-1", "answer_noted", NOTE)

    (entry,) = collected(engine)
    assert entry.data == {"event": "answer_noted", "payload": NOTE, "state": "work"}
    grant = claim_collector(engine)
    assert grant.kind == "collect"
    assert grant.event == "answer_noted"
    assert grant.payload == NOTE
    assert grant.state == CLAIM
    assert grant.memory == {}
    assert grant.token == "T-1"
    assert grant.attempt == 1


def test_a_fired_event_no_state_takes_and_no_collector_wants_is_still_refused() -> None:
    engine, _ = started()

    with pytest.raises(EventNotAllowed):
        engine.fire("T-1", "approved", None)
    with pytest.raises(InvalidPayload):
        engine.fire("T-1", "answer_noted", {"n": "x"})

    assert not collected(engine)


def test_a_collected_event_never_changes_the_state_visit_timers_or_task() -> None:
    engine, _ = started()
    engine.claim("h1", ["work"])
    before = snapshot(engine)
    history = kinds(engine, "T-1")

    engine.fire("T-1", "answer_noted", NOTE)
    claim_collector(engine, "h2")

    assert snapshot(engine) == before
    assert kinds(engine, "T-1")[: len(history)] == history
    assert [k for k in kinds(engine, "T-1")[len(history) :] if k != "task_claimed"] == [
        "event_collected"
    ]


def test_a_collector_retries_and_then_writes_collect_failed_without_error() -> None:
    engine, _ = started(retries=2)
    engine.fire("T-1", "answer_noted", NOTE)

    for attempt in (1, 2, 3):
        grant = claim_collector(engine)
        assert grant.attempt == attempt
        engine.report(grant.task, Outcome(kind="failed", error="boom"), supervisor="h1")

    history = engine.history("T-1")
    assert [e.kind for e in history].count("task_retrying") == 2
    (failed,) = [e for e in history if e.kind == "collect_failed"]
    assert failed.data == {"task": grant.task, "event": "answer_noted"}
    assert engine.get("T-1").status == "active"
    assert engine.get("T-1").state == "work"
    assert not [e for e in history if e.data.get("event") == "error"]
    assert engine.claim("h1", [CLAIM]) is None


def test_a_collector_whose_lease_ends_counts_as_a_failed_attempt() -> None:
    engine, clock = started(retries=1)
    engine.fire("T-1", "answer_noted", NOTE)
    claim_collector(engine)

    clock.advance(minutes=3)
    engine.tick()
    assert claim_collector(engine).attempt == 2
    clock.advance(minutes=3)
    engine.tick()

    assert [e.kind for e in engine.history("T-1")].count("collect_failed") == 1
    assert engine.get("T-1").state == "work"


def test_an_event_collected_while_paused_is_recorded_at_once_and_claimable_after_resume() -> None:
    engine, _ = started()
    engine.pause("T-1")

    engine.fire("T-1", "answer_noted", NOTE)

    assert len(collected(engine)) == 1
    assert not [e for e in engine.history("T-1") if e.kind == "event_deferred"]
    assert engine.claim("h1", [CLAIM]) is None
    seen: list[str] = []
    engine.on_task_ready(lambda state, labels: seen.append(state))
    engine.resume("T-1")
    assert CLAIM in seen
    assert claim_collector(engine).payload == NOTE


def test_a_collector_outcome_other_than_done_is_a_failed_attempt() -> None:
    engine, _ = started(retries=0)
    engine.fire("T-1", "answer_noted", NOTE)
    grant = claim_collector(engine)

    engine.report(grant.task, Outcome(kind="event", event="done"), supervisor="h1")

    history = engine.history("T-1")
    assert [e.kind for e in history].count("collect_failed") == 1
    assert engine.get("T-1").state == "work"
    engine.fire("T-1", "answer_noted", NOTE)
    waiter = claim_collector(engine)
    engine.report(waiter.task, Outcome(kind="waiting"), supervisor="h1")
    assert [e.kind for e in engine.history("T-1")].count("collect_failed") == 2


def test_done_on_a_state_task_is_invalid_argument() -> None:
    engine, _ = started()
    grant = engine.claim("h1", ["work"])
    assert grant is not None

    with pytest.raises(InvalidArgument, match="done"):
        engine.report(grant.task, DONE, supervisor="h1")

    assert grant.kind == "state"
    assert engine.get("T-1").state == "work"


def test_a_done_report_saves_context_and_timers_in_the_current_state_and_visit() -> None:
    engine, _ = started()
    engine.fire("T-1", "answer_noted", NOTE)
    grant = claim_collector(engine)

    engine.report(
        grant.task,
        Outcome(
            kind="done",
            context={"seen": True},
            schedules=(Schedule("done", None, "10m"),),
        ),
        supervisor="h1",
    )

    assert engine.get("T-1").context == {"seen": True}
    assert "task_done" in kinds(engine, "T-1")
    assert [e.data["event"] for e in engine.history("T-1") if e.kind == "timer_set"] == ["done"]


def test_a_later_report_overwrites_the_same_top_level_context_keys() -> None:
    engine, _ = started()
    engine.fire("T-1", "answer_noted", NOTE)
    engine.fire("T-1", "answer_noted", {"n": 2})
    first, second = claim_collector(engine), claim_collector(engine, "h2")

    engine.report(second.task, Outcome(kind="done", context={"a": 2, "b": 2}), supervisor="h2")
    engine.report(first.task, Outcome(kind="done", context={"a": 1}), supervisor="h1")

    assert engine.get("T-1").context == {"a": 1, "b": 2}


def test_run_limit_handled_by_a_collector() -> None:
    engine, clock = started(start="limited", run_limit="10m", own=("run_limit",))
    task = engine.claim("h1", ["limited"])
    assert task is not None

    for _ in range(11):
        clock.advance(minutes=1)
        engine.heartbeat("h1", [task.task])
        engine.tick()

    (entry,) = collected(engine)
    assert entry.data["event"] == "run_limit"
    assert entry.data["payload"] == {"holder": "h1", "attempt": 1}
    assert engine.get("T-1").state == "limited"
    grant = claim_collector(engine, "h2", "@event:run_limit")
    assert grant.payload == {"holder": "h1", "attempt": 1}


def test_a_collector_task_has_no_memory() -> None:
    engine, _ = started()
    engine.fire("T-1", "answer_noted", NOTE)
    grant = claim_collector(engine)

    with pytest.raises(InvalidArgument, match="collector"):
        engine.set_memory(grant.task, "k", 1, supervisor="h1")

    assert grant.memory == {}
    assert "memory_set" not in kinds(engine, "T-1")


def test_a_collector_claim_by_another_holder_cannot_report() -> None:
    engine, _ = started()
    engine.fire("T-1", "answer_noted", NOTE)
    grant = claim_collector(engine)

    with pytest.raises(TaskNotHeld):
        engine.report(grant.task, DONE, supervisor="h2")


def test_an_ended_token_cancels_its_collector_tasks() -> None:
    engine, _ = started()
    engine.fire("T-1", "answer_noted", NOTE)
    engine.fire("T-1", "answer_noted", {"n": 2})
    claim_collector(engine)

    engine.cancel("T-1")

    with engine.store.transaction(engine.clock()) as tx:
        assert tx.open_tasks("T-1") == []
    assert engine.claim("h1", [CLAIM]) is None
    assert [e.kind for e in engine.history("T-1")].count("task_cancelled") >= 3


def test_leaving_the_state_keeps_the_collector_task() -> None:
    engine, _ = started()
    engine.fire("T-1", "answer_noted", NOTE)
    work = engine.claim("h1", ["work"])
    assert work is not None

    engine.report(work.task, Outcome(kind="event", event="done"), supervisor="h1")

    assert engine.get("T-1").state == "review"
    grant = claim_collector(engine, "h2")
    assert grant.state == CLAIM
    assert grant.payload == NOTE


def test_resume_readies_the_collector_claim_names() -> None:
    engine, _ = started()
    engine.pause("T-1")
    engine.fire("T-1", "answer_noted", NOTE)
    seen: list[str] = []
    engine.on_task_ready(lambda state, labels: seen.append(state))

    engine.resume("T-1")

    assert CLAIM in seen


def test_a_collector_task_is_listed_in_holder_tasks_and_counted_by_count_holder() -> None:
    engine, _ = started()
    engine.fire("T-1", "answer_noted", NOTE)
    grant = claim_collector(engine)

    _, tasks = engine.holder_view("h1", digests=None)

    assert tasks == [
        TaskRef(task=grant.task, token="T-1", state=CLAIM, status="claimed", attempt=1)
    ]
    assert engine.count_holder("h1") == 1


def test_a_collector_task_never_raises_holder_quiet() -> None:
    clock = Clock()
    engine = Engine(
        Store("sqlite://"),
        Graph(document(own=("holder_quiet",))),
        clock=clock,
        lease=timedelta(days=1),
    )
    engine.start("T-1", {})
    engine.fire("T-1", "answer_noted", NOTE)
    claim_collector(engine)

    clock.advance(minutes=30)
    contact, tasks = engine.holder_view("h1", digests=None)
    engine.tick()

    assert [task.state for task in tasks] == [CLAIM]
    assert not engine.is_quiet(contact, tasks)
    assert not [e for e in engine.history("T-1") if e.data.get("event") == "holder_quiet"]


def test_a_token_with_a_state_and_a_collector_task_has_its_state_tasks_holder() -> None:
    engine, _ = started()
    engine.claim("h1", ["work"])
    engine.fire("T-1", "answer_noted", NOTE)
    claim_collector(engine, "h2")

    assert engine.get("T-1").holder == "h1"
    with engine.store.transaction(engine.clock()) as tx:
        assert tx.current_holders(["T-1"]) == {"T-1": "h1"}


def test_a_collected_event_with_a_repeated_key_makes_one_task() -> None:
    engine, _ = started()

    first = engine.fire("T-1", "answer_noted", NOTE, key="k1")
    second = engine.fire("T-1", "answer_noted", NOTE, key="k1")

    assert not first.duplicate
    assert second.duplicate
    assert len(collected(engine)) == 1
    claim_collector(engine)
    assert engine.claim("h1", [CLAIM]) is None


def test_claiming_a_collector_task_starts_no_run_limit_and_its_lease_end_is_not_silence() -> None:
    engine, clock = started(start="limited", run_limit="10m", own=("run_limit",), on_silence="wait")
    engine.fire("T-1", "answer_noted", NOTE)  # `limited` has no transition on it: collected
    before = snapshot(engine)
    claim_collector(engine)

    assert snapshot(engine)[3] == before[3]  # no run-limit timer started
    clock.advance(minutes=3)
    engine.tick()

    assert "task_silent" not in kinds(engine, "T-1")
    assert "collect_failed" in kinds(engine, "T-1")


def test_a_held_event_with_no_transition_on_resume_goes_to_the_collector() -> None:
    engine, _ = started(start="review")
    engine.pause("T-1")
    engine.fire("T-1", "go", None)  # held: review takes it
    engine.fire("T-1", "answer_noted", NOTE, key="k9")  # held: review takes it too
    assert not collected(engine)

    engine.resume("T-1")

    assert engine.get("T-1").state == "work"
    (entry,) = collected(engine)
    assert entry.data == {"event": "answer_noted", "payload": NOTE, "state": "work"}
    assert engine.fire("T-1", "answer_noted", NOTE, key="k9").duplicate
    assert not [e for e in engine.history("T-1") if e.kind == "event_dropped"]
    assert claim_collector(engine).payload == NOTE


def test_a_collector_done_report_at_a_paused_token_applies_at_once() -> None:
    engine, _ = started()
    engine.fire("T-1", "answer_noted", NOTE)
    grant = claim_collector(engine)
    engine.pause("T-1")

    engine.report(
        grant.task,
        Outcome(kind="done", context={"seen": 1}, schedules=(Schedule("done", None, "10m"),)),
        supervisor="h1",
    )

    token = engine.get("T-1")
    assert token.status == "paused"
    assert token.context == {"seen": 1}
    assert [e.data["event"] for e in engine.history("T-1") if e.kind == "timer_set"] == ["done"]
    assert not [e for e in engine.history("T-1") if e.kind == "event_deferred"]
