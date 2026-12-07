"""Presence: a holder's contact, `holder_quiet` and `holder_back`, and the `Holder` view.

Setup note: a claimed task cannot be quiet while its lease holds, since a heartbeat is
contact, and under the default `on_silence="retry"` a lease end requeues the task, and a
queued task is not a quiet candidate. Each test names its setup: a `waiting` task (the
routine returned None) or a state with `on_silence="wait"` (a `reserved` task)."""

from datetime import datetime, timedelta
from typing import Any

import pytest

from stateous import ALL_SCOPES, ControlPlane
from stateous.control.engine import DEFAULT_QUIET_AFTER, Engine
from stateous.control.errors import Forbidden, InvalidPayload, TaskNotHeld
from stateous.control.views import Holder, TaskRef
from stateous.model.graph_file import structure
from stateous.model.wire import Outcome, TaskGrant

from .support import Clock, new_engine

QUIET, BACK = "holder_quiet", "holder_back"


def iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def document(
    *,
    quiet_after: str | None = None,
    on_silence: str | None = None,
    retries: int = 0,
    quiet_handled: bool = True,
    back_handled: bool = True,
) -> dict[str, Any]:
    """A state `work`. A transition on `holder_quiet` makes the token enter `work` again,
    which cancels the holder's task: tests that need the task to stay leave it out, and
    the event is then recorded as dropped."""
    work: dict[str, Any] = {"retries": retries, "emits": ["done"]}
    if quiet_after is not None:
        work["quiet_after"] = quiet_after
    if on_silence is not None:
        work["on_silence"] = on_silence
    transitions: list[dict[str, Any]] = [
        {"from": "__start__", "to": "work"},
        {"from": "work", "to": "__end__", "on": "done"},
        {"from": "work", "to": "__end__", "on": "error"},
        {"from": "work", "to": "work", "on": "holder_lost"},
    ]
    if quiet_handled:
        transitions.append({"from": "work", "to": "work", "on": QUIET})
    if back_handled:
        transitions.append({"from": "work", "to": "work", "on": BACK})
    return {
        "stateous": 1,
        "workflow": "w",
        "states": {"work": work},
        "events": {"done": {}},
        "transitions": transitions,
        "schemas": {},
    }


def claim(engine: Engine, holder: str = "h1") -> TaskGrant:
    grant = engine.claim(holder, ["work"])
    assert grant is not None
    return grant


def wait(engine: Engine, grant: TaskGrant, holder: str = "h1") -> None:
    """The routine returned None: the task is `waiting` with no lease."""
    engine.report(grant.task, Outcome(kind="waiting"), supervisor=holder)


def events(engine: Engine, token: str, name: str) -> list[Any]:
    outcomes = ("event_accepted", "event_dropped")
    return [e for e in engine.history(token) if e.kind in outcomes and e.data["event"] == name]


def waiting_engine(clock: Clock, **options: Any) -> tuple[Engine, TaskGrant]:
    engine = new_engine(document(**options), clock=clock)
    engine.start("T-1", {})
    grant = claim(engine)
    wait(engine, grant)
    return engine, grant


def test_contact_is_the_time_of_the_last_claim_heartbeat_report_note_or_memory() -> None:
    clock = Clock()
    engine = new_engine(document(), clock=clock)
    engine.start("T-1", {})
    start = clock.now
    assert engine.holder_view("h1", digests=None) == (None, [])

    grant = claim(engine)
    assert engine.holder_view("h1", digests=None)[0] == start
    for call in (
        lambda: engine.heartbeat("h1", [grant.task]),
        lambda: engine.note(grant.task, "x", supervisor="h1"),
        lambda: engine.set_memory(grant.task, "k", 1, supervisor="h1"),
        lambda: engine.report(grant.task, Outcome(kind="waiting"), supervisor="h1"),
    ):
        clock.advance(minutes=1)
        call()
        assert engine.holder_view("h1", digests=None)[0] == clock.now


def test_a_refused_call_changes_no_contact() -> None:
    clock = Clock()
    engine = new_engine(document(), clock=clock)
    engine.start("T-1", {})
    grant = claim(engine)
    contact = clock.now
    clock.advance(minutes=1)

    with pytest.raises(InvalidPayload):
        engine.note(grant.task, "x" * 600, supervisor="h1")
    with pytest.raises(TaskNotHeld):
        engine.note(grant.task, "x", supervisor="h2")  # not the holder

    assert engine.holder_view("h1", digests=None)[0] == contact
    assert engine.holder_view("h2", digests=None)[0] is None


def test_an_empty_claim_keeps_contact_so_a_holder_with_only_a_waiting_task_is_not_quiet() -> None:
    clock = Clock()
    engine, _ = waiting_engine(clock)
    for _ in range(6):  # h1 polls every 5 minutes and gets nothing
        clock.advance(minutes=5)
        assert engine.claim("h1", ["work"]) is None
        engine.tick()

    assert not events(engine, "T-1", QUIET)
    assert engine.holder_view("h1", digests=None)[0] == clock.now
    engine.claim("h1", [])  # no states at all: still contact
    clock.advance(minutes=1)
    engine.claim("h1", [])
    assert engine.holder_view("h1", digests=None)[0] == clock.now


def test_contact_is_one_per_holder_across_scopes() -> None:
    clock = Clock()
    doc = document()
    doc["context"] = "C"
    doc["schemas"] = {"C": {"type": "object", "properties": {}}}
    with ControlPlane(
        doc, database="sqlite://", migrate=True, now=clock, scope=["tenant"]
    ) as plane:
        plane.start("T-1", {}, labels={"tenant": "a"}, scope={"tenant": "a"})
        grant = plane.claim("h1", ["work"], scope={"tenant": "a"})
        assert grant is not None
        clock.advance(minutes=3)
        assert plane.claim("h1", ["work"], scope={"tenant": "b"}) is None  # empty, scope b
        clock.advance(minutes=1)
        assert plane.claim("h1", ["nothing"], scope=ALL_SCOPES) is None  # empty, all scopes

        seen_by_b = plane.holder("h1", scope={"tenant": "b"})
        seen_by_a = plane.holder("h1", scope={"tenant": "a"})
        everywhere = plane.holder("h1", scope=ALL_SCOPES)

        assert seen_by_b.last_contact == seen_by_a.last_contact == clock.now
        assert seen_by_b.tasks == []
        assert [t.token for t in seen_by_a.tasks] == ["T-1"]
        assert everywhere.tasks == seen_by_a.tasks


def test_holder_quiet_fires_once_per_absence() -> None:
    clock = Clock()
    engine, _ = waiting_engine(
        clock, quiet_handled=False, back_handled=False
    )  # dropped: task stays
    claimed_at = clock.now

    clock.advance(minutes=14)
    engine.tick()
    assert not events(engine, "T-1", QUIET)
    clock.advance(minutes=2)
    engine.tick()
    for _ in range(3):
        clock.advance(minutes=5)
        engine.tick()

    [quiet] = events(engine, "T-1", QUIET)
    assert quiet.kind == "event_dropped"
    assert len(events(engine, "T-1", QUIET)) == 1  # the mark holds back the next ticks

    engine.claim("h1", [])  # contact: the holder is back, then absent again
    contact = clock.now
    engine.tick()
    assert len(events(engine, "T-1", BACK)) == 1
    clock.advance(minutes=16)
    engine.tick()
    assert len(events(engine, "T-1", QUIET)) == 2  # a second absence
    assert claimed_at < contact


def test_the_first_quiet_event_carries_the_claim_time_as_since() -> None:
    clock = Clock()
    engine, _ = waiting_engine(clock)
    claimed_at = clock.now
    clock.advance(minutes=16)
    engine.tick()

    [quiet] = events(engine, "T-1", QUIET)
    assert quiet.kind == "event_accepted"
    assert quiet.data["payload"] == {"holder": "h1", "since": iso(claimed_at)}


def test_a_reserved_task_under_wait_is_told_quiet() -> None:
    clock = Clock()
    engine = new_engine(document(on_silence="wait"), clock=clock)
    engine.start("T-1", {})
    claim(engine)
    clock.advance(minutes=3)
    engine.tick()  # the lease ends under wait: reserved for h1
    clock.advance(minutes=14)
    engine.tick()

    [quiet] = events(engine, "T-1", QUIET)
    assert quiet.data["payload"]["holder"] == "h1"


def test_a_per_state_quiet_after_overrides_the_plane_default() -> None:
    clock = Clock()
    engine, _ = waiting_engine(clock, quiet_after="5m")
    clock.advance(minutes=4)
    engine.tick()
    assert not events(engine, "T-1", QUIET)
    clock.advance(minutes=1)
    engine.tick()
    assert len(events(engine, "T-1", QUIET)) == 1

    other = new_engine(document(), clock=clock)  # plane default: 15 minutes
    other.start("T-1", {})
    wait(other, claim(other))
    clock.advance(minutes=14)
    other.tick()
    assert not events(other, "T-1", QUIET)
    assert timedelta(minutes=15) == DEFAULT_QUIET_AFTER


def test_a_claimed_task_whose_lease_ended_under_retry_is_not_told_quiet() -> None:
    clock = Clock()
    engine = new_engine(document(retries=1), clock=clock)
    engine.start("T-1", {})
    claim(engine)  # default on_silence: the lease (2 minutes) is not renewed

    clock.advance(minutes=16)
    engine.tick()

    assert not events(engine, "T-1", QUIET)
    assert engine.get("T-1").status == "active"  # the lease end requeued the task


def test_quiet_after_is_operational() -> None:
    assert structure(document(quiet_after="5m")) == structure(document(quiet_after="2h"))
    assert structure(document(quiet_after="5m")) == structure(document())


def test_a_holder_in_contact_with_every_task_busy_is_not_quiet() -> None:
    clock = Clock()
    engine = new_engine(document(), clock=clock)
    engine.start("T-1", {})
    grant = claim(engine)
    for _ in range(40):
        clock.advance(minutes=1)
        assert engine.heartbeat("h1", [grant.task]) == []
        engine.tick()

    assert not events(engine, "T-1", QUIET)
    assert engine.holder_view("h1", digests=None)[1][0].status == "claimed"


def test_holder_back_fires_only_on_tokens_told_quiet() -> None:
    clock = Clock()
    engine = new_engine(document(quiet_handled=False), clock=clock)
    engine.start("T-1", {})
    wait(engine, claim(engine))
    clock.advance(minutes=16)
    engine.tick()  # t1 told quiet (dropped: its task stays)
    engine.start("T-2", {})
    second = claim(engine)  # t2 claimed later: not told, since the holder is in contact
    since = "2026-10-06T09:00:00Z"  # the claim: the holder's last contact

    clock.advance(minutes=1)
    engine.heartbeat("h1", [second.task])
    assert not events(engine, "T-1", BACK)  # the clock's next tick fires it, not the call
    engine.tick()

    [back] = events(engine, "T-1", BACK)
    assert back.data["payload"] == {"holder": "h1", "quiet_since": since}
    assert not events(engine, "T-2", BACK)
    engine.tick()
    assert len(events(engine, "T-1", BACK)) == 1  # the mark is gone


def test_holder_back_skips_a_token_whose_task_has_another_holder_now() -> None:
    def run(*, hand_over: bool) -> int:
        clock = Clock()
        engine = new_engine(document(on_silence="wait", quiet_handled=False), clock=clock)
        engine.start("T-1", {})
        claim(engine)
        clock.advance(minutes=3)
        engine.tick()  # reserved for h1
        clock.advance(minutes=14)
        engine.tick()  # told quiet
        assert len(events(engine, "T-1", QUIET)) == 1
        if hand_over:
            with engine.store.transaction(clock()) as tx:
                task = tx.open_tasks("T-1")[0]
                task.reserved_for = "h2"
        engine.claim("h1", [])  # contact
        engine.tick()
        with engine.store.transaction(clock()) as tx:
            assert tx.back_marks() == []  # the mark is deleted either way
        return len(events(engine, "T-1", BACK))

    assert run(hand_over=False) == 1  # control
    assert run(hand_over=True) == 0


def test_an_unhandled_holder_quiet_is_recorded_event_dropped_and_the_token_stays() -> None:
    clock = Clock()
    engine, _ = waiting_engine(clock, quiet_handled=False)
    clock.advance(minutes=16)
    engine.tick()

    [dropped] = events(engine, "T-1", QUIET)
    assert dropped.kind == "event_dropped"
    assert "no transition for 'holder_quiet' from 'work'" in dropped.data["reason"]
    assert engine.get("T-1").state == "work"
    assert engine.get("T-1").status == "active"

    handled, _ = waiting_engine(clock)  # control: with a transition the token moves
    clock.advance(minutes=16)
    handled.tick()
    assert events(handled, "T-1", QUIET)[0].kind == "event_accepted"


def test_holder_lists_its_tasks_as_taskrefs_with_their_fields() -> None:
    clock = Clock()
    with ControlPlane(document(), database="sqlite://", migrate=True, now=clock) as plane:
        plane.start("T-1", {})
        grant = plane.claim("h1", ["work"])
        assert grant is not None

        view = plane.holder("h1")

        assert view == Holder(
            holder="h1",
            last_contact=clock.now,
            quiet=False,
            tasks=[TaskRef(task=1, token="T-1", state="work", status="claimed", attempt=1)],
        )
        unknown = plane.holder("nobody")
        assert (unknown.last_contact, unknown.quiet, unknown.tasks) == (None, False, [])


def test_holder_quiet_is_true_when_a_listed_tasks_state_quiet_after_has_passed() -> None:
    clock = Clock()
    with ControlPlane(
        document(quiet_after="5m", quiet_handled=False),
        database="sqlite://",
        migrate=True,
        now=clock,
    ) as plane:
        plane.start("T-1", {})
        grant = plane.claim("h1", ["work"])
        assert grant is not None
        plane.report(grant.task, Outcome(kind="waiting"), supervisor="h1")

        clock.advance(minutes=4)
        assert plane.holder("h1").quiet is False
        clock.advance(minutes=2)
        plane.tick()
        assert [e.kind for e in plane.history("T-1")][-1] == "event_dropped"
        assert plane.holder("h1").quiet is True
        assert plane.holder("h1").last_contact is not None


def test_the_planes_quiet_after_applies_where_a_state_sets_none() -> None:
    clock = Clock()
    with ControlPlane(
        document(), database="sqlite://", migrate=True, now=clock, quiet_after="3m"
    ) as plane:
        plane.start("T-1", {})
        grant = plane.claim("h1", ["work"])
        assert grant is not None
        plane.report(grant.task, Outcome(kind="waiting"), supervisor="h1")
        clock.advance(minutes=2)
        assert plane.holder("h1").quiet is False
        clock.advance(minutes=1)
        assert plane.holder("h1").quiet is True


def test_a_claim_naming_another_scope_is_contact_only_when_the_authorizer_allows() -> None:
    clock = Clock()
    doc = document()
    doc["context"] = "C"
    doc["schemas"] = {"C": {"type": "object", "properties": {}}}
    allowed = {"yes": True}

    def authorize(caller: object, action: str, labels: Any) -> bool:
        return allowed["yes"]

    with ControlPlane(
        doc, database="sqlite://", migrate=True, now=clock, scope=["tenant"], authorize=authorize
    ) as plane:
        mismatch = {"tenant": "other"}
        allowed["yes"] = False
        with pytest.raises(Forbidden):
            plane.claim("h1", ["work"], labels=mismatch, scope={"tenant": "a"})
        allowed["yes"] = True
        assert plane.holder("h1", scope={"tenant": "a"}).last_contact is None

        assert plane.claim("h1", ["work"], labels=mismatch, scope={"tenant": "a"}) is None
        assert plane.holder("h1", scope={"tenant": "a"}).last_contact == clock.now


def test_a_refused_read_of_a_holder_is_forbidden() -> None:
    with (
        ControlPlane(
            document(), database="sqlite://", migrate=True, authorize=lambda _c, _a, _l: False
        ) as plane,
        pytest.raises(Forbidden),
    ):
        plane.holder("h1")
