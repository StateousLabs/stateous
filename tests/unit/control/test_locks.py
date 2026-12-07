"""Locks (F6): one token at a time per lock key; the others wait in order (6.2)."""

import logging
from typing import Any

import pytest
from sqlalchemy.exc import DBAPIError

from stateous import ControlPlane
from stateous.control.engine import Engine
from stateous.control.errors import ControlPlaneError, InvalidArgument, InvalidContext, NoHolder
from stateous.control.graph import Graph
from stateous.control.store import Store
from stateous.control.views import LockState
from stateous.model.wire import Outcome

from .support import Clock, kinds

S1 = {"sprint": "s1"}
EVENTS = ("go", "merged", "abandon", "conflicted", "rebase", "green", "fixed", "finish")


def document(*, start: str = "merging", same_holder_of: bool = False) -> dict[str, Any]:
    """merging, ci and conflict hold `lane`, keyed by the label `sprint` and `ctx.repo`.
    `prep` and `after` hold nothing. With `same_holder_of`, merging is reserved for
    the holder of prep, and `holder_lost` takes it back to prep."""
    merging: dict[str, Any] = {
        "emits": ["merged", "abandon", "conflicted", "rebase"],
        "holds": "lane",
    }
    transitions: list[dict[str, Any]] = [
        {"from": "__start__", "to": start},
        {"from": "prep", "to": "merging", "on": "go"},
        {"from": "merging", "to": "ci", "on": "merged"},
        {"from": "merging", "to": "__end__", "on": "abandon"},
        {"from": "merging", "to": "conflict", "on": "conflicted"},
        {"from": "merging", "to": "merging", "on": "rebase"},
        {"from": "merging", "to": "conflict", "on": "error"},
        {"from": "ci", "to": "after", "on": "green"},
        {"from": "conflict", "to": "merging", "on": "fixed"},
        {"from": "after", "to": "__end__", "on": "finish"},
    ]
    if same_holder_of:
        merging["same_holder_of"] = "prep"
        transitions.append({"from": "merging", "to": "prep", "on": "holder_lost"})
    return {
        "stateous": 1,
        "workflow": "lanes",
        "context": "Repo",
        "locks": {"lane": {"key": "{labels.sprint}:{ctx.repo}"}},
        "states": {
            "prep": {"emits": ["go"]},
            "merging": merging,
            "ci": {"emits": ["green"], "holds": "lane"},
            "conflict": {"emits": ["fixed"], "holds": "lane"},
            "after": {"emits": ["finish"]},
        },
        "events": {name: {} for name in EVENTS},
        "transitions": transitions,
        "schemas": {
            "Repo": {
                "type": "object",
                "properties": {"repo": {"type": "string"}},
                "required": ["repo"],
            }
        },
    }


def new_engine(doc: dict[str, Any] | None = None, clock: Clock | None = None) -> Engine:
    return Engine(Store("sqlite://"), Graph(doc or document()), clock=clock or Clock())


def started(engine: Engine, *tokens: str, repo: str = "r") -> None:
    for token in tokens:
        engine.start(token, {"repo": repo}, labels=S1)


def locks(engine: Engine, token: str) -> list[dict[str, Any]]:
    return engine.get(token).locks


def lane(engine: Engine, key: str = "s1:r") -> LockState:
    return engine.lock_state("lane", key, digest="")


def data(engine: Engine, token: str, kind: str) -> list[dict[str, Any]]:
    return [e.data for e in engine.history(token) if e.kind == kind]


def task_status(engine: Engine, token: str) -> list[str]:
    with engine.store.transaction(engine.clock()) as tx:
        return [t.status for t in tx.open_tasks(token, kind="state")]


def test_tokens_wait_for_a_lock_in_fifo_order() -> None:
    engine = new_engine()
    started(engine, "T-1", "T-2", "T-3")

    assert data(engine, "T-1", "lock_acquired") == [{"lock": "lane", "key": "s1:r"}]
    assert data(engine, "T-2", "lock_waiting") == [{"lock": "lane", "key": "s1:r", "position": 1}]
    assert data(engine, "T-3", "lock_waiting") == [{"lock": "lane", "key": "s1:r", "position": 2}]
    assert task_status(engine, "T-2") == ["lock_wait"]
    assert engine.claim("sup", ["merging"]) is not None  # T-1's task
    assert engine.claim("sup", ["merging"]) is None  # the waiting tasks are not claimable

    engine.fire("T-1", "merged", None)
    engine.fire("T-1", "green", None)

    assert data(engine, "T-2", "lock_acquired") == [{"lock": "lane", "key": "s1:r"}]
    assert data(engine, "T-3", "lock_acquired") == []
    assert lane(engine) == LockState(name="lane", key="s1:r", holder_token="T-2", queue=["T-3"])
    grant = engine.claim("sup", ["merging"])
    assert grant is not None and grant.token == "T-2"

    engine.fire("T-2", "abandon", None)

    assert data(engine, "T-3", "lock_acquired") == [{"lock": "lane", "key": "s1:r"}]
    assert lane(engine) == LockState(name="lane", key="s1:r", holder_token="T-3", queue=[])


def test_moving_between_holding_states_keeps_the_lock() -> None:
    engine = new_engine()
    started(engine, "T-1", "T-2")

    engine.fire("T-1", "merged", None)  # merging -> ci

    assert engine.get("T-1").state == "ci"
    assert locks(engine, "T-1") == [{"name": "lane", "key": "s1:r", "position": 0}]
    assert "lock_released" not in kinds(engine, "T-1")
    assert kinds(engine, "T-1").count("lock_acquired") == 1
    assert data(engine, "T-2", "lock_acquired") == []


def test_a_waiting_task_and_an_error_into_a_holding_state_keep_the_lock() -> None:
    engine = new_engine()
    started(engine, "T-1", "T-2")
    grant = engine.claim("sup", ["merging"])
    assert grant is not None

    engine.report(grant.task, Outcome(kind="waiting"), supervisor="sup")
    assert locks(engine, "T-1") == [{"name": "lane", "key": "s1:r", "position": 0}]
    engine.report(grant.task, Outcome(kind="failed", error="no"), supervisor="sup")

    assert engine.get("T-1").state == "conflict"  # on `error`, into a state with the lock
    assert "lock_released" not in kinds(engine, "T-1")
    assert lane(engine) == LockState(name="lane", key="s1:r", holder_token="T-1", queue=["T-2"])


def test_a_lock_wait_token_has_no_holder_to_release() -> None:
    engine = new_engine()
    started(engine, "T-1", "T-2")

    assert engine.get("T-2").holder is None
    with pytest.raises(NoHolder):
        engine.release_holder("T-2")


def test_a_self_transition_on_a_holding_state_keeps_the_lock() -> None:
    engine = new_engine()
    started(engine, "T-1")

    engine.fire("T-1", "rebase", None)

    assert engine.get("T-1").visit == 2
    assert locks(engine, "T-1") == [{"name": "lane", "key": "s1:r", "position": 0}]
    assert "lock_released" not in kinds(engine, "T-1")


def test_leaving_ending_and_cancelling_release_the_lock() -> None:
    engine = new_engine()
    started(engine, "T-1", repo="a")
    started(engine, "T-2", repo="b")
    started(engine, "T-3", repo="c")

    engine.fire("T-1", "merged", None)
    engine.fire("T-1", "green", None)  # leaves for `after`, which holds nothing
    engine.fire("T-2", "abandon", None)  # ends
    engine.cancel("T-3")

    for token, key in (("T-1", "s1:a"), ("T-2", "s1:b"), ("T-3", "s1:c")):
        assert data(engine, token, "lock_released") == [{"lock": "lane", "key": key}], token
        assert lane(engine, key).holder_token is None
        assert locks(engine, token) == []


def test_a_waiting_token_that_leaves_the_state_leaves_the_queue_and_rejoins_at_the_end() -> None:
    engine = new_engine()
    started(engine, "T-1", "T-2", "T-3")

    engine.fire("T-2", "conflicted", None)  # merging -> conflict, which holds the same lock

    assert data(engine, "T-2", "lock_waiting") == [
        {"lock": "lane", "key": "s1:r", "position": 1},
        {"lock": "lane", "key": "s1:r", "position": 2},
    ]
    assert lane(engine).queue == ["T-3", "T-2"]
    assert locks(engine, "T-3") == [{"name": "lane", "key": "s1:r", "position": 1}]
    assert locks(engine, "T-2") == [{"name": "lane", "key": "s1:r", "position": 2}]


def test_a_free_lock_with_waiters_is_not_taken_by_a_newcomer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = new_engine()
    started(engine, "T-1", "T-2")

    def no_grant(*_: Any) -> bool:
        return False  # the grant is not made yet

    monkeypatch.setattr(engine, "_grant_lock", no_grant)

    engine.fire("T-1", "abandon", None)
    started(engine, "T-4")

    assert lane(engine) == LockState(
        name="lane", key="s1:r", holder_token=None, queue=["T-2", "T-4"]
    )
    assert data(engine, "T-4", "lock_waiting") == [{"lock": "lane", "key": "s1:r", "position": 2}]
    monkeypatch.undo()
    engine.tick()
    assert lane(engine).holder_token == "T-2"


def test_a_grant_that_fails_on_one_key_does_not_stop_the_clock_granting_another(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    engine = new_engine()
    started(engine, "A-1", "A-2", repo="a")
    started(engine, "B-1", "B-2", repo="b")
    grant = engine._grant_lock  # pyright: ignore[reportPrivateUsage]

    def no_grant(*_: Any) -> bool:
        return False  # the grants are left to the clock

    monkeypatch.setattr(engine, "_grant_lock", no_grant)
    engine.fire("A-1", "abandon", None)
    engine.fire("B-1", "abandon", None)

    def broken_on_a(scope: str, name: str, key: str) -> bool:
        if key == "s1:a":
            raise RuntimeError("a bug on key a")
        return grant(scope, name, key)

    monkeypatch.setattr(engine, "_grant_lock", broken_on_a)
    with caplog.at_level(logging.ERROR):
        engine.tick()
        engine.tick()

    assert lane(engine, "s1:b").holder_token == "B-2"
    assert lane(engine, "s1:a") == LockState(
        name="lane", key="s1:a", holder_token=None, queue=["A-2"]
    )
    assert "granting lock 'lane' failed" in caplog.text
    monkeypatch.undo()
    engine.tick()
    assert lane(engine, "s1:a").holder_token == "A-2"


def test_a_key_change_while_held_is_refused_invalid_context() -> None:
    engine = new_engine()
    started(engine, "T-1")
    grant = engine.claim("sup", ["merging"])
    assert grant is not None
    before = engine.get("T-1")

    with pytest.raises(InvalidContext) as raised:
        engine.report(
            grant.task,
            Outcome(kind="event", event="merged", context={"repo": "b"}),
            supervisor="sup",
        )

    assert str(raised.value) == "lock 'lane': the key changed from 's1:r' to 's1:b' while held"
    after = engine.get("T-1")
    assert (after.state, after.visit, after.context) == (before.state, before.visit, before.context)
    assert data(engine, "T-1", "event_rejected")[-1]["reason"] == str(raised.value)
    assert locks(engine, "T-1") == [{"name": "lane", "key": "s1:r", "position": 0}]


def test_a_rendered_key_over_256_characters_is_invalid_context() -> None:
    engine = new_engine(document(start="prep"))
    engine.start("T-1", {"repo": "r" * 300}, labels=S1)

    with pytest.raises(InvalidContext, match="lock 'lane': the key is 303 characters"):
        engine.fire("T-1", "go", None)

    assert engine.get("T-1").state == "prep"
    assert kinds(engine, "T-1")[-1] == "event_rejected"
    with pytest.raises(InvalidContext, match="lock 'lane'"):
        new_engine().start("T-2", {"repo": "r" * 300}, labels=S1)


def test_a_lock_key_that_names_a_missing_label_is_invalid_context() -> None:
    engine = new_engine(document(start="prep"))
    engine.start("T-1", {"repo": "r"})

    with pytest.raises(InvalidContext, match="label 'sprint'"):
        engine.fire("T-1", "go", None)

    assert engine.get("T-1").state == "prep"


def test_the_grant_happens_before_the_releasing_call_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = new_engine()
    started(engine, "T-1", "T-2")
    seen: list[tuple[list[str], list[str]]] = []
    grant_lock = engine._grant_lock  # pyright: ignore[reportPrivateUsage]

    def spying(scope: str, name: str, key: str) -> bool:
        # A transaction of its own can start here: the releasing one has committed.
        seen.append((kinds(engine, "T-1"), kinds(engine, "T-2")))
        return grant_lock(scope, name, key)

    monkeypatch.setattr(engine, "_grant_lock", spying)

    engine.fire("T-1", "abandon", None)

    assert len(seen) == 1
    released_by_then, waiter_by_then = seen[0]
    assert "lock_released" in released_by_then
    assert "lock_acquired" not in waiter_by_then
    assert data(engine, "T-2", "lock_acquired") == [{"lock": "lane", "key": "s1:r"}]
    assert task_status(engine, "T-2") == ["queued"]


class _Deadlock(Exception):
    sqlstate = "40P01"


@pytest.mark.parametrize(
    "failure",
    [DBAPIError("SELECT 1", {}, _Deadlock("deadlock")), ControlPlaneError("broken")],
    ids=["database", "other"],
)
def test_the_tick_grants_a_free_lock_that_has_waiters(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, failure: Exception
) -> None:
    engine = new_engine()
    started(engine, "T-1", "T-2")
    calls: list[str] = []

    def failing(*_: Any) -> bool:
        calls.append("grant")
        raise failure

    monkeypatch.setattr(engine, "_grant_lock", failing)

    with caplog.at_level(logging.ERROR, logger="stateous.engine"):
        engine.fire("T-1", "abandon", None)  # returns normally

    assert calls == ["grant"]
    assert kinds(engine, "T-1").count("event_accepted") == 2  # __started__, abandon: once
    assert "granting lock 'lane' failed" in caplog.text
    assert lane(engine) == LockState(name="lane", key="s1:r", holder_token=None, queue=["T-2"])
    monkeypatch.undo()

    engine.tick()

    assert data(engine, "T-2", "lock_acquired") == [{"lock": "lane", "key": "s1:r"}]
    assert lane(engine).holder_token == "T-2"


def prepared(engine: Engine, token: str, holder: str) -> None:
    """Start `token` in prep, claim prep as `holder`, report `go`: into merging."""
    engine.start(token, {"repo": "r"}, labels=S1)
    grant = engine.claim(holder, ["prep"])
    assert grant is not None and grant.token == token
    engine.report(grant.task, Outcome(kind="event", event="go"), supervisor=holder)


def test_a_grant_into_a_same_holder_of_state_reserves_the_task() -> None:
    engine = new_engine(document(start="prep", same_holder_of=True))
    prepared(engine, "T-1", "h1")
    prepared(engine, "T-2", "h2")
    assert task_status(engine, "T-2") == ["lock_wait"]

    engine.fire("T-1", "abandon", None)

    assert data(engine, "T-2", "lock_acquired") == [{"lock": "lane", "key": "s1:r"}]
    assert task_status(engine, "T-2") == ["reserved"]
    assert engine.claim("h3", ["merging"]) is None
    grant = engine.claim("h2", ["merging"])
    assert grant is not None and grant.token == "T-2" and grant.reserved is True


def test_a_lock_wait_token_whose_holder_was_released_gets_holder_lost_when_granted() -> None:
    engine = new_engine(document(start="prep", same_holder_of=True))
    prepared(engine, "T-1", "h1")
    prepared(engine, "T-2", "h2")

    result = engine.release_all("h2")  # T-2's lock_wait task has no holder: not reached

    assert (result.released, result.skipped) == ((), ())
    engine.fire("T-1", "abandon", None)

    found = kinds(engine, "T-2")
    granted = found.index("lock_acquired")
    # cancelled at once, never left open; then holder_lost moves the token to prep
    assert found[granted : granted + 4] == [
        "lock_acquired", "task_cancelled", "event_accepted", "lock_released",
    ]  # fmt: skip
    assert engine.get("T-2").state == "prep"
    accepted = [d for d in data(engine, "T-2", "event_accepted") if d["event"] == "holder_lost"]
    assert accepted[0]["payload"] == {"holder": "h2", "reason": "revoked"}
    assert data(engine, "T-2", "lock_released") == [{"lock": "lane", "key": "s1:r"}]


def test_a_lock_wait_task_is_cancelled_when_the_token_leaves_the_state() -> None:
    engine = new_engine()
    started(engine, "T-1", "T-2")

    engine.fire("T-2", "abandon", None)

    assert task_status(engine, "T-2") == []
    assert kinds(engine, "T-2").count("task_cancelled") == 1
    assert "lock_released" not in kinds(engine, "T-2")
    assert lane(engine).queue == []


def test_a_lock_wait_task_is_not_counted_as_held() -> None:
    engine = new_engine(document(start="prep", same_holder_of=True))
    prepared(engine, "T-1", "h1")
    prepared(engine, "T-2", "h2")

    assert engine.count_holder("h2") == 0
    assert engine.holder_view("h2", digests=None)[1] == []

    engine.fire("T-1", "abandon", None)

    assert engine.count_holder("h2") == 1  # reserved for it now


def test_a_paused_token_keeps_its_lock() -> None:
    clock = Clock()
    doc = document()
    doc["states"]["merging"]["timeout"] = "24h"
    engine = new_engine(doc, clock=clock)
    started(engine, "T-1", "T-2")

    engine.pause("T-1")
    engine.tick()
    clock.advance(hours=48)  # past the timeout: a paused token's timer stands still
    engine.tick()

    # T-1 keeps the lock. T-2's timeout counts its wait: it failed, and left the queue.
    assert lane(engine) == LockState(name="lane", key="s1:r", holder_token="T-1", queue=[])
    assert engine.get("T-2").status == "failed"
    assert locks(engine, "T-1") == [{"name": "lane", "key": "s1:r", "position": 0}]
    engine.resume("T-1")
    engine.tick()
    assert engine.get("T-1").state == "merging"
    assert engine.get("T-1").status == "active"
    started(engine, "T-3")
    engine.fire("T-1", "abandon", None)
    assert lane(engine).holder_token == "T-3"


def test_a_grant_to_a_paused_waiter_queues_its_task_for_the_resume() -> None:
    engine = new_engine()
    started(engine, "T-1", "T-2")
    engine.pause("T-2")

    engine.fire("T-1", "abandon", None)

    assert lane(engine).holder_token == "T-2"
    assert task_status(engine, "T-2") == ["queued"]
    assert engine.claim("sup", ["merging"]) is None  # paused: not claimable
    engine.resume("T-2")
    assert engine.claim("sup", ["merging"]) is not None


def test_token_locks_show_position_0_for_the_holder() -> None:
    engine = new_engine()
    started(engine, "T-1", "T-2")

    assert locks(engine, "T-1") == [{"name": "lane", "key": "s1:r", "position": 0}]
    assert locks(engine, "T-2") == [{"name": "lane", "key": "s1:r", "position": 1}]
    listed = {token.token: token.locks for token in engine.tokens()}
    assert listed["T-2"] == [{"name": "lane", "key": "s1:r", "position": 1}]
    engine.fire("T-1", "abandon", None)
    assert locks(engine, "T-1") == []


def test_controlplane_lock_returns_the_lock_state_and_refuses_an_unknown_lock() -> None:
    with ControlPlane(document(), database="sqlite://", migrate=True) as plane:
        plane.start("T-1", {"repo": "r"}, labels=S1)
        plane.start("T-2", {"repo": "r"}, labels=S1)

        assert plane.lock("lane", "s1:r") == LockState(
            name="lane", key="s1:r", holder_token="T-1", queue=["T-2"]
        )
        assert plane.lock("lane", "s1:other") == LockState(
            name="lane", key="s1:other", holder_token=None, queue=[]
        )
        with pytest.raises(InvalidArgument, match="no lock 'nope'"):
            plane.lock("nope", "s1:r")
        with pytest.raises(InvalidArgument, match="a lock key is 1 to 256 characters"):
            plane.lock("lane", "")


def test_locks_are_kept_for_each_scope() -> None:
    with ControlPlane(document(), database="sqlite://", migrate=True, scope=["sprint"]) as plane:
        s2 = {"sprint": "s2"}
        plane.start("T-1", {"repo": "r"}, labels=S1, scope=S1)
        plane.start("T-2", {"repo": "r"}, labels=s2, scope=s2)
        plane.start("T-3", {"repo": "r"}, labels=S1, scope=S1)

        assert plane.lock("lane", "s1:r", scope=S1).holder_token == "T-1"
        assert plane.lock("lane", "s1:r", scope=S1).queue == ["T-3"]
        assert plane.lock("lane", "s2:r", scope=s2).holder_token == "T-2"
        assert plane.lock("lane", "s1:r", scope=s2).holder_token is None
