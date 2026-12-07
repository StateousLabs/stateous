"""Release: `release_holder`, `cancel_release`, `release_all` and released holders (3.4)."""

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import pytest

from stateous import ControlPlane, ReleaseAll
from stateous.control.access import Target
from stateous.control.engine import Engine
from stateous.control.errors import (
    Forbidden,
    InvalidArgument,
    NoHolder,
    NoHolderLost,
    TokenNotActive,
)
from stateous.control.graph import Graph
from stateous.control.store import Store
from stateous.model.wire import Outcome, TaskGrant

from .support import Clock, kinds, new_engine

DONE = Outcome(kind="event", event="done")
SKIP = Outcome(kind="event", event="skip")


def document(*, on_silence: str | None = None) -> dict[str, Any]:
    """work -> review (same_holder_of work) or work -> solo. `holder_lost` takes work and
    review back to work; `solo` has no transition on it."""
    work: dict[str, Any] = {"retries": 0, "emits": ["done", "skip"]}
    if on_silence is not None:
        work["on_silence"] = on_silence
    return {
        "stateous": 1,
        "workflow": "w",
        "states": {
            "work": work,
            "review": {"emits": ["approved"], "same_holder_of": "work"},
            "solo": {"emits": ["finished"]},
        },
        "events": {"done": {}, "skip": {}, "approved": {}, "finished": {}},
        "transitions": [
            {"from": "__start__", "to": "work"},
            {"from": "work", "to": "review", "on": "done"},
            {"from": "work", "to": "solo", "on": "skip"},
            {"from": "work", "to": "work", "on": "holder_lost"},
            {"from": "review", "to": "__end__", "on": "approved"},
            {"from": "review", "to": "work", "on": "holder_lost"},
            {"from": "solo", "to": "__end__", "on": "finished"},
        ],
        "schemas": {},
    }


def long_lease(clock: Clock) -> Engine:
    """An engine whose lease outlasts the hours that a release timer test lets pass."""
    return Engine(Store("sqlite://"), Graph(document()), clock=clock, lease=timedelta(days=1))


def working(engine: Engine, token: str, holder: str = "h1", **labels: str) -> TaskGrant:
    """Start `token` and claim its work task as `holder`."""
    engine.start(token, {}, labels=labels or None)
    grant = engine.claim(holder, ["work"], labels=labels or None)
    assert grant is not None
    return grant


def lost(engine: Engine, token: str) -> list[dict[str, Any]]:
    """The `holder_lost` events that the token took, with their payloads."""
    return [
        e.data["payload"]
        for e in engine.history(token)
        if e.kind == "event_accepted" and e.data["event"] == "holder_lost"
    ]


def pending_releases(engine: Engine, clock: Clock, token: str) -> int:
    with engine.store.transaction(clock()) as tx:
        return sum(1 for t in tx.pending_timers(token) if t.kind == "release")


def is_released(engine: Engine, clock: Clock, holder: str, labels: dict[str, str]) -> bool:
    with engine.store.transaction(clock()) as tx:
        return tx.released(holder, labels)


def test_release_now_fires_holder_lost_released() -> None:
    engine = new_engine(document())
    working(engine, "T-1")

    shown = engine.release_holder("T-1")

    assert lost(engine, "T-1") == [{"holder": "h1", "reason": "released"}]
    assert (shown.state, shown.visit) == ("work", 2)  # work -> work on holder_lost


def test_release_at_sets_a_timer_and_a_second_call_replaces_it() -> None:
    clock = Clock()
    engine = long_lease(clock)
    working(engine, "T-1")
    first, second = clock.now.replace(hour=10), clock.now.replace(hour=11)

    engine.release_holder("T-1", first)
    engine.release_holder("T-1", second)

    assert pending_releases(engine, clock, "T-1") == 1
    sets = [e.data for e in engine.history("T-1") if e.kind == "release_set"]
    assert sets == [
        {"holder": "h1", "at": "2026-10-06T10:00:00Z"},
        {"holder": "h1", "at": "2026-10-06T11:00:00Z"},
    ]
    clock.advance(minutes=90)  # past the first time, before the second
    engine.tick()
    assert lost(engine, "T-1") == []
    clock.advance(minutes=60)
    engine.tick()
    assert lost(engine, "T-1") == [{"holder": "h1", "reason": "released"}]
    assert engine.get("T-1").visit == 2


def test_a_release_time_needs_a_zone() -> None:
    engine = new_engine(document())
    working(engine, "T-1")

    with pytest.raises(InvalidArgument):
        engine.release_holder("T-1", Clock().now.replace(tzinfo=None))

    assert "release_set" not in kinds(engine, "T-1")


def test_cancel_release_removes_the_pending_release() -> None:
    clock = Clock()
    engine = long_lease(clock)
    working(engine, "T-1")
    engine.release_holder("T-1", clock.now.replace(hour=10))

    engine.cancel_release("T-1")

    assert [e.data for e in engine.history("T-1") if e.kind == "release_cancelled"] == [
        {"holder": "h1"}
    ]
    assert pending_releases(engine, clock, "T-1") == 0
    clock.advance(hours=2)
    engine.tick()
    assert lost(engine, "T-1") == []


def test_cancel_release_with_nothing_pending_returns_the_token_and_writes_no_history() -> None:
    engine = new_engine(document())
    working(engine, "T-1")
    before = len(engine.history("T-1"))

    shown = engine.cancel_release("T-1")

    assert (shown.token, shown.state, shown.holder) == ("T-1", "work", "h1")
    assert len(engine.history("T-1")) == before


def test_release_refusals() -> None:
    engine = new_engine(document())
    working(engine, "T-1")
    engine.cancel("T-1")
    grant = working(engine, "T-2")
    engine.report(grant.task, SKIP, supervisor="h1")  # solo: no holder_lost
    assert engine.claim("h1", ["solo"]) is not None
    engine.start("T-0", {})  # queued: no holder
    before = {t: len(engine.history(t)) for t in ("T-0", "T-1", "T-2")}

    with pytest.raises(TokenNotActive):
        engine.release_holder("T-1")
    with pytest.raises(NoHolder):
        engine.release_holder("T-0")
    with pytest.raises(NoHolderLost):
        engine.release_holder("T-2")

    assert {t: len(engine.history(t)) for t in before} == before


def test_cancel_release_has_the_same_refusals() -> None:
    engine = new_engine(document())
    working(engine, "T-1")
    engine.cancel("T-1")
    grant = working(engine, "T-2")
    engine.report(grant.task, SKIP, supervisor="h1")
    assert engine.claim("h1", ["solo"]) is not None
    engine.start("T-0", {})

    with pytest.raises(TokenNotActive):
        engine.cancel_release("T-1")
    with pytest.raises(NoHolder):
        engine.cancel_release("T-0")
    with pytest.raises(NoHolderLost):
        engine.cancel_release("T-2")


def test_a_release_timer_is_dropped_when_the_token_leaves_the_visit() -> None:
    clock = Clock()
    engine = long_lease(clock)
    grant = working(engine, "T-1")
    engine.release_holder("T-1", clock.now.replace(hour=10))

    engine.report(grant.task, DONE, supervisor="h1")  # work -> review
    clock.advance(hours=2)
    engine.tick()

    assert lost(engine, "T-1") == []
    assert engine.get("T-1").state == "review"
    assert pending_releases(engine, clock, "T-1") == 0


def test_holder_lost_cancels_a_claimed_task_and_the_next_heartbeat_lists_it_lost() -> None:
    engine = new_engine(document())
    grant = working(engine, "T-1")

    engine.release_holder("T-1")

    assert engine.heartbeat("h1", [grant.task]) == [grant.task]
    assert "task_cancelled" in kinds(engine, "T-1")


def plane_of(
    clock: Clock,
    authorize: Any = None,
    *,
    on_silence: str | None = None,
) -> ControlPlane:
    return ControlPlane(
        document(on_silence=on_silence),
        database="sqlite://",
        migrate=True,
        now=clock,
        authorize=authorize,
    )


def start_claimed(plane: ControlPlane, token: str, holder: str, **labels: str) -> TaskGrant:
    plane.start(token, {}, labels=labels or None)
    grant = plane.claim(holder, ["work"], labels=labels or None)
    assert grant is not None
    return grant


def test_release_all_fires_revoked_on_tokens_with_the_labels_and_lists_released_and_skipped() -> (
    None
):
    with plane_of(Clock()) as plane:
        start_claimed(plane, "T-1", "h1", team="a")
        grant = start_claimed(plane, "T-2", "h1", team="a")
        plane.report(grant.task, SKIP, supervisor="h1")  # solo takes no holder_lost
        assert plane.claim("h1", ["solo"]) is not None
        start_claimed(plane, "T-3", "h2", team="a")  # another holder
        start_claimed(plane, "T-4", "h1", team="b")  # other labels

        result = plane.release_all("h1", labels={"team": "a"})

        assert result == ReleaseAll(released=("T-1",), skipped=("T-2",))
        history = [(e.kind, e.data.get("payload")) for e in plane.history("T-1")]
        assert ("event_accepted", {"holder": "h1", "reason": "revoked"}) in history
        assert plane.get("T-1").visit == 2
        assert (plane.get("T-3").visit, plane.get("T-4").visit) == (1, 1)


def test_release_all_lists_tokens_the_authorizer_refuses_in_refused() -> None:
    def authorize(caller: object, action: str, labels: Mapping[str, str]) -> bool:
        return not (action == "release" and labels.get("id") == "2")

    with plane_of(Clock(), authorize) as plane:
        start_claimed(plane, "T-1", "h1", id="1")
        start_claimed(plane, "T-2", "h1", id="2")

        result = plane.release_all("h1")

        assert result == ReleaseAll(released=("T-1",), refused=("T-2",))
        assert plane.get("T-2").visit == 1
        assert lost_of(plane, "T-2") == []


def refuse_release_all(
    caller: object, action: str, labels: Mapping[str, str], target: Target
) -> bool:
    """Refuse `release` for the holder as a whole, the one check that comes first."""
    return not (action == "release" and target.token is None and caller == "mallory")


def released_rows(plane: ControlPlane) -> int:
    """How many `release_all` rows are stored, for any holder."""
    with plane._engine.store.transaction(Clock()()) as tx:  # pyright: ignore[reportPrivateUsage]
        return len(tx._released_rows("h1")) + len(tx._released_rows("nobody"))  # pyright: ignore[reportPrivateUsage]


def test_a_refused_release_all_with_no_matching_token_writes_no_released_row() -> None:
    with plane_of(Clock(), refuse_release_all) as plane:
        with pytest.raises(Forbidden):
            plane.release_all("nobody", caller="mallory")

        assert released_rows(plane) == 0


def test_a_refused_release_all_with_matching_tokens_writes_no_row_and_moves_no_token() -> None:
    with plane_of(Clock(), refuse_release_all) as plane:
        start_claimed(plane, "T-1", "h1", team="a")

        with pytest.raises(Forbidden):
            plane.release_all("h1", labels={"team": "a"}, caller="mallory")

        assert released_rows(plane) == 0
        assert (plane.get("T-1").visit, plane.get("T-1").holder) == (1, "h1")
        assert lost_of(plane, "T-1") == []


def test_an_allowed_release_all_asks_once_first_with_the_holder_target() -> None:
    seen: list[tuple[str, Target]] = []

    def authorize(caller: object, action: str, labels: Mapping[str, str], target: Target) -> bool:
        seen.append((action, target))
        return True

    with plane_of(Clock(), authorize) as plane:
        start_claimed(plane, "T-1", "h1")
        seen.clear()

        result = plane.release_all("h1", caller="alice")

        assert result.released == ("T-1",)
        assert seen[0] == ("release", Target(holder="h1"))
        assert released_rows(plane) == 1


def lost_of(plane: ControlPlane, token: str) -> list[Any]:
    return [
        e.data["payload"]
        for e in plane.history(token)
        if e.kind == "event_accepted" and e.data["event"] == "holder_lost"
    ]


def test_release_all_on_a_paused_token_holds_holder_lost_and_applies_it_on_resume() -> None:
    with plane_of(Clock()) as plane:
        start_claimed(plane, "T-1", "h1")
        plane.pause("T-1")

        result = plane.release_all("h1")

        assert result.released == ("T-1",)
        assert plane.get("T-1").status == "paused"
        assert plane.get("T-1").visit == 1
        plane.resume("T-1")
        assert lost_of(plane, "T-1") == [{"holder": "h1", "reason": "revoked"}]
        assert plane.get("T-1").visit == 2


def test_release_all_argument_is_1_to_256_characters() -> None:
    engine = new_engine(document())
    for bad in ("", "x" * 257):
        with pytest.raises(InvalidArgument):
            engine.release_all(bad)
    assert engine.release_all("x" * 256) == ReleaseAll()


def test_the_authorizer_decides_release_with_the_tokens_labels() -> None:
    seen: list[tuple[object, str, dict[str, str]]] = []
    allow = {"ok": False}

    def authorize(caller: object, action: str, labels: Mapping[str, str]) -> bool:
        if action == "release":
            seen.append((caller, action, dict(labels)))
            return allow["ok"]
        return True

    with plane_of(Clock(), authorize) as plane:
        start_claimed(plane, "T-1", "h1", team="a")

        with pytest.raises(Forbidden):
            plane.release_holder("T-1", caller="alice")
        with pytest.raises(Forbidden):
            plane.cancel_release("T-1", caller="alice")
        assert plane.get("T-1").visit == 1
        assert "release_set" not in [e.kind for e in plane.history("T-1")]
        assert seen == [("alice", "release", {"team": "a"})] * 2

        allow["ok"] = True
        assert plane.release_holder("T-1", caller="alice").visit == 2


def test_entering_a_same_holder_of_state_for_a_released_holder_fires_holder_lost_at_once() -> None:
    allow = {"release": False}

    def authorize(caller: object, action: str, labels: Mapping[str, str], target: Target) -> bool:
        """The check of the holder as a whole passes; the check of each token follows `allow`."""
        return allow["release"] if action == "release" and target.token else True

    with plane_of(Clock(), authorize) as plane:
        grant = start_claimed(plane, "T-1", "h1")
        assert plane.release_all("h1").refused == ("T-1",)  # remembered, token not changed

        plane.report(grant.task, DONE, supervisor="h1")  # work -> review, reserved for h1

        entries = plane.history("T-1")
        review = next(
            e.data["task"]
            for e in entries
            if e.kind == "task_queued" and e.data["state"] == "review"
        )
        with plane._engine.store.transaction(plane._engine.clock()) as tx:  # pyright: ignore[reportPrivateUsage]
            task = tx.task(review)
            assert task is not None
            assert task.status == "cancelled"
        order = [(e.kind, e.data.get("task") or e.data.get("event")) for e in entries]
        assert order.index(("task_cancelled", review)) < order.index(
            ("event_accepted", "holder_lost")
        )
        assert lost_of(plane, "T-1") == [{"holder": "h1", "reason": "revoked"}]
        assert plane.get("T-1").state == "work"  # review took holder_lost back to work
        assert plane.claim("h2", ["review"]) is None  # never open to other holders
        assert plane.claim("h2", ["work"]) is not None


def test_a_claim_in_the_released_scope_clears_the_memory_and_one_outside_does_not() -> None:
    clock = Clock()
    engine = new_engine(document(), clock=clock)
    engine.release_all("h1", {"team": "a"})
    engine.release_all("h1", {"team": "a"})  # a second call replaces the row
    assert is_released(engine, clock, "h1", {"team": "a", "x": "1"})
    assert not is_released(engine, clock, "h1", {"team": "b"})

    engine.claim("h1", ["work"], labels={"team": "b"})
    assert is_released(engine, clock, "h1", {"team": "a"})
    engine.claim("h2", ["work"], labels={"team": "a"})  # another holder
    assert is_released(engine, clock, "h1", {"team": "a"})
    engine.claim("h1", ["work"], labels={"team": "a"})
    assert not is_released(engine, clock, "h1", {"team": "a"})


def test_another_holders_reservation_is_unaffected_by_a_release_all() -> None:
    engine = new_engine(document())
    for token, holder in (("T-1", "h1"), ("T-2", "h2")):
        grant = working(engine, token, holder)
        engine.report(grant.task, DONE, supervisor=holder)  # review reserved for the holder

    result = engine.release_all("h1")

    assert result.released == ("T-1",)
    assert engine.get("T-2").holder == "h2"
    grant = engine.claim("h2", ["review"])
    assert grant is not None
    assert (grant.token, grant.reserved) == ("T-2", True)


def test_a_silent_released_holder_keeps_its_reservation_at_silence() -> None:
    clock = Clock()
    allow = {"release": False}

    def authorize(caller: object, action: str, labels: Mapping[str, str], target: Target) -> bool:
        """The check of the holder as a whole passes; the check of each token follows `allow`."""
        return allow["release"] if action == "release" and target.token else True

    with plane_of(clock, authorize, on_silence="wait") as plane:
        start_claimed(plane, "T-1", "h1")
        assert plane.release_all("h1").refused == ("T-1",)

        clock.advance(minutes=3)  # past the lease
        plane.tick()

        kept = [e.kind for e in plane.history("T-1")]
        assert "task_silent" in kept
        assert lost_of(plane, "T-1") == []
        assert plane.get("T-1").holder == "h1"
        grant = plane.claim("h1", ["work"])
        assert grant is not None
        assert grant.reserved is True


def test_release_all_on_a_scoped_plane_stores_the_labels_and_the_scope_pairs() -> None:
    clock = Clock()
    doc = document()
    doc["context"] = "C"
    doc["schemas"] = {"C": {"type": "object", "properties": {}}}
    with ControlPlane(
        doc, database="sqlite://", migrate=True, now=clock, scope=["tenant"]
    ) as plane:
        plane.release_all("h1", labels={"team": "x"}, scope={"tenant": "a"})

        def released(labels: dict[str, str]) -> bool:
            with plane._engine.store.transaction(clock()) as tx:  # pyright: ignore[reportPrivateUsage]
                return tx.released("h1", labels)

        assert released({"tenant": "a", "team": "x"})
        assert not released({"tenant": "a"})  # the row keeps the given labels
        assert not released({"team": "x"})  # and the scope pair
        assert not released({"tenant": "b", "team": "x"})


def test_release_all_checks_the_holder_before_the_scope_of_its_labels() -> None:
    doc = document()
    doc["context"] = "C"
    doc["schemas"] = {"C": {"type": "object", "properties": {}}}
    with (
        ControlPlane(
            doc, database="sqlite://", migrate=True, now=Clock(), scope=["tenant"]
        ) as plane,
        pytest.raises(InvalidArgument),
    ):
        plane.release_all("", labels={"tenant": "b"}, scope={"tenant": "a"})


def test_a_refused_release_all_naming_another_scope_is_forbidden_too() -> None:
    """The labels name the tenant `b`, the call's scope is `a`: no token can match, but
    the one check still comes first."""
    seen: list[Target] = []

    def authorize(caller: object, action: str, labels: Mapping[str, str], target: Target) -> bool:
        seen.append(target)
        return False

    doc = document()
    doc["context"] = "C"
    doc["schemas"] = {"C": {"type": "object", "properties": {}}}
    with (
        ControlPlane(
            doc,
            database="sqlite://",
            migrate=True,
            now=Clock(),
            scope=["tenant"],
            authorize=authorize,
        ) as plane,
        pytest.raises(Forbidden),
    ):
        plane.release_all("h1", labels={"tenant": "b"}, scope={"tenant": "a"})

    assert seen == [Target(holder="h1")]
