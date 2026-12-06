"""Holders: who holds a task, as `holder_of` or the supervisor name gives it."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from stateous import ControlPlane
from stateous.control.access import HolderOf
from stateous.control.engine import Engine
from stateous.control.errors import InvalidArgument, TaskNotHeld
from stateous.control.waiting import WaitingClaims
from stateous.model.graph_file import checksum, structure
from stateous.model.wire import Outcome

from ...conftest import sdlc_workflow
from .support import Clock, new_engine, sdlc

TICKET = {"repo": "acme/api"}
STATES = ["coding", "testing"]


def plane_of(*, holder_of: HolderOf | None = None, clock: Clock | None = None) -> ControlPlane:
    return ControlPlane(
        sdlc(), database="sqlite://", migrate=True, now=clock or Clock(), holder_of=holder_of
    )


def claimed_holder(plane: ControlPlane, token: str) -> object:
    claims = [e for e in plane.history(token) if e.kind == "task_claimed"]
    return claims[-1].data["holder"]


def test_default_holder_is_the_supervisor_name() -> None:
    with plane_of() as plane:
        plane.start("T-1", TICKET)
        assert plane.claim("w-1", STATES) is not None

        assert claimed_holder(plane, "T-1") == "w-1"
        assert plane.get("T-1").holder == "w-1"


def test_holder_of_gives_the_holder_of_each_call() -> None:
    with plane_of(holder_of=lambda caller, supervisor: f"dev-{caller}") as plane:
        plane.start("T-1", TICKET)
        grant = plane.claim("w-1", STATES, caller="a")
        assert grant is not None

        assert claimed_holder(plane, "T-1") == "dev-a"
        assert plane.get("T-1").holder == "dev-a"
        plane.note(grant.task, "x", supervisor="w-1", caller="a")
        with pytest.raises(TaskNotHeld):
            plane.note(grant.task, "x", supervisor="w-1", caller="b")


def test_a_custom_holder_of_gets_the_calls_supervisor_for_note_and_memory_as_for_report() -> None:
    seen: list[tuple[object, str]] = []

    def holder_of(caller: object, supervisor: str) -> str:
        seen.append((caller, supervisor))
        return "h"

    with plane_of(holder_of=holder_of) as plane:
        plane.start("T-1", TICKET)
        grant = plane.claim("s1", STATES, caller="a")
        assert grant is not None
        plane.heartbeat("s1", [grant.task], caller="a")
        plane.note(grant.task, "x", supervisor="s1", caller="a")
        plane.set_memory(grant.task, "k", 1, supervisor="s1", caller="a")
        plane.report(grant.task, Outcome(kind="event", event="done"), supervisor="s1", caller="a")

    assert seen == [("a", "s1")] * 5


@pytest.mark.parametrize("bad", ["bad holder!", "x" * 129, ""])
def test_holder_of_invalid_value_is_refused_and_changes_nothing(bad: str) -> None:
    with plane_of(holder_of=lambda caller, supervisor: bad) as plane:
        plane.start("T-1", TICKET)
        before = [e.kind for e in plane.history("T-1")]

        with pytest.raises(InvalidArgument) as refused:
            plane.claim("w-1", STATES)

        assert refused.value.code == "invalid_argument"
        assert "[A-Za-z0-9._:-]" in str(refused.value)
        assert "128" in str(refused.value)
        assert [e.kind for e in plane.history("T-1")] == before
        assert plane.get("T-1").holder is None


def test_without_holder_of_any_supervisor_name_is_the_holder() -> None:
    with plane_of() as plane:
        for index, name in enumerate(["my laptop", "n" * 256]):
            plane.start(f"T-{index}", TICKET)
            grant = plane.claim(name, ["coding"])
            assert grant is not None
            assert plane.get(f"T-{index}").holder == name
            assert plane.heartbeat(name, [grant.task]) == []
            plane.note(grant.task, "x", supervisor=name)
            plane.set_memory(grant.task, "k", 1, supervisor=name)
            plane.report(grant.task, Outcome(kind="event", event="done"), supervisor=name)
        with pytest.raises(InvalidArgument, match="a supervisor name is 1 to 256 characters"):
            plane.claim("n" * 257, ["coding"])


def test_report_note_and_memory_from_another_holder_are_task_not_held() -> None:
    with plane_of() as plane:
        plane.start("T-1", TICKET)
        grant = plane.claim("a", STATES)
        assert grant is not None
        with pytest.raises(TaskNotHeld):
            plane.report(grant.task, Outcome(kind="event", event="done"), supervisor="b")
        with pytest.raises(TaskNotHeld):
            plane.note(grant.task, "x", supervisor="b")
        with pytest.raises(TaskNotHeld):
            plane.set_memory(grant.task, "k", 1, supervisor="b")


def test_a_heartbeat_returns_another_holders_task_in_lost_and_never_refuses() -> None:
    with plane_of() as plane:
        plane.start("T-1", TICKET)
        grant = plane.claim("a", STATES)
        assert grant is not None

        assert plane.heartbeat("b", [grant.task]) == [grant.task]
        assert plane.heartbeat("a", [grant.task]) == []


def test_the_task_keeps_its_last_holder_after_it_ends() -> None:
    engine = new_engine()
    engine.start("T-1", TICKET)
    grant = engine.claim("a", STATES)
    assert grant is not None
    engine.report(grant.task, Outcome(kind="event", event="done"), supervisor="a")

    assert engine.get("T-1").holder is None
    with engine.store.transaction(engine.clock()) as tx:
        row = tx.task(grant.task)
        assert row is not None
        assert (row.holder, row.status) == ("a", "done")


def test_token_holder_is_none_while_the_task_is_queued() -> None:
    with plane_of() as plane:
        plane.start("T-1", TICKET)

        assert plane.get("T-1").holder is None


# ── same_holder_of: reserved tasks and the claim order ────────────────────


def review_document() -> dict[str, Any]:
    """work -> review (same_holder_of work). `holder_lost` takes review back to work; a
    `timeout` of work also goes to review, to make a review whose work was never claimed."""
    return {
        "stateous": 1,
        "workflow": "w",
        "states": {
            "work": {"timeout": "1h", "retries": 1, "emits": ["done"]},
            "review": {"timeout": "3h", "emits": ["approved"], "same_holder_of": "work"},
        },
        "events": {"done": {}, "approved": {}},
        "transitions": [
            {"from": "__start__", "to": "work"},
            {"from": "work", "to": "review", "on": "done"},
            {"from": "work", "to": "review", "on": "timeout"},
            {"from": "review", "to": "__end__", "on": "approved"},
            {"from": "review", "to": "work", "on": "holder_lost"},
        ],
        "schemas": {},
    }


DONE = Outcome(kind="event", event="done")


def reviewing(engine: Engine, token: str, holder: str) -> None:
    """Start `token`, work it as `holder`, and finish: its review is now reserved."""
    engine.start(token, {})
    grant = engine.claim(holder, ["work"])
    assert grant is not None
    engine.report(grant.task, DONE, supervisor=holder)


def test_a_reserved_task_is_never_granted_to_another_holder() -> None:
    engine = new_engine(review_document())
    reviewing(engine, "T-1", "h1")

    assert engine.get("T-1").holder == "h1"  # reserved: the holder it is reserved for
    assert engine.claim("h2", ["review"]) is None
    grant = engine.claim("h1", ["review"])
    assert grant is not None
    assert grant.reserved is True
    assert engine.get("T-1").holder == "h1"


def test_an_open_task_is_granted_with_reserved_false() -> None:
    engine = new_engine(review_document())
    engine.start("T-1", {})

    grant = engine.claim("h1", ["work"])

    assert grant is not None
    assert grant.reserved is False


def test_claim_takes_reserved_tasks_first_then_open_tasks_oldest_first() -> None:
    engine = new_engine(review_document())
    engine.start("A", {})  # task 1, open
    engine.start("B", {})  # task 2, open
    engine.start("C", {}, labels={"team": "c"})  # task 3
    grant = engine.claim("h1", ["work"], labels={"team": "c"})
    assert grant is not None
    engine.report(grant.task, DONE, supervisor="h1")  # task 4: C's review, reserved for h1

    order: list[tuple[str, bool]] = []
    for _ in range(3):
        grant = engine.claim("h1", ["work", "review"])
        assert grant is not None
        order.append((grant.token, grant.reserved))

    assert order == [("C", True), ("A", False), ("B", False)]


def test_the_reservation_goes_to_the_holder_of_the_latest_task_of_the_named_state() -> None:
    engine = new_engine(review_document())
    engine.start("T-1", {})
    first = engine.claim("h1", ["work"])
    assert first is not None
    engine.report(first.task, Outcome(kind="failed", error="x"), supervisor="h1")
    # the retry is claimed by another holder: it is the holder of the latest claim
    second = engine.claim("h2", ["work"])
    assert second is not None
    engine.report(second.task, DONE, supervisor="h2")

    assert engine.claim("h1", ["review"]) is None
    assert engine.claim("h2", ["review"]) is not None


def test_a_named_state_whose_task_was_never_claimed_gives_an_open_task() -> None:
    clock = Clock()
    engine = new_engine(review_document(), clock=clock)
    engine.start("T-1", {})
    clock.advance(hours=2)
    engine.tick()  # work times out unclaimed, and the token goes to review

    assert engine.get("T-1").state == "review"
    grant = engine.claim("h2", ["review"])
    assert grant is not None
    assert grant.reserved is False


def test_count_holder_counts_claimed_waiting_and_reserved_with_labels() -> None:
    clock = Clock()
    with ControlPlane(review_document(), database="sqlite://", migrate=True, now=clock) as plane:
        plane.start("A", {}, labels={"team": "x"})
        plane.start("B", {}, labels={"team": "y"})
        plane.start("C", {}, labels={"team": "x"})
        assert plane.count_holder("h1") == 0
        a = plane.claim("h1", ["work"])  # claimed
        assert a is not None
        b = plane.claim("h1", ["work"])
        assert b is not None
        plane.report(b.task, DONE, supervisor="h1")  # B's review is reserved for h1
        assert plane.claim("h2", ["work"]) is not None  # C is h2's

        assert plane.count_holder("h1") == 2
        assert plane.count_holder("h1", {"team": "x"}) == 1
        assert plane.count_holder("h1", {"team": "y"}) == 1
        assert plane.count_holder("h2") == 1
        assert plane.count_holder("nobody") == 0
        assert plane.count_claimed({}) == 2  # unchanged: claimed tasks only


def test_a_reserved_task_is_cancelled_when_the_token_leaves_the_state() -> None:
    engine = new_engine(review_document())
    reviewing(engine, "T-1", "h1")
    review = next(
        e for e in engine.history("T-1") if e.kind == "task_queued" and e.data["state"] == "review"
    )

    engine.fire("T-1", "approved", None)

    kinds = [e.kind for e in engine.history("T-1")]
    assert kinds.count("task_cancelled") == 1
    with engine.store.transaction(engine.clock()) as tx:
        row = tx.task(review.data["task"])
        assert row is not None
        assert row.status == "cancelled"


def test_a_cancelled_token_cancels_its_reserved_task() -> None:
    engine = new_engine(review_document())
    reviewing(engine, "T-1", "h1")

    engine.cancel("T-1")

    assert engine.claim("h1", ["review"]) is None
    assert "task_cancelled" in [e.kind for e in engine.history("T-1")]


def test_a_token_that_fails_cancels_its_reserved_task() -> None:
    clock = Clock()
    engine = new_engine(review_document(), clock=clock)
    reviewing(engine, "T-1", "h1")
    clock.advance(hours=4)  # review times out, and nothing takes `timeout` there

    engine.tick()

    assert engine.get("T-1").status == "failed"
    assert engine.claim("h1", ["review"]) is None
    assert "task_cancelled" in [e.kind for e in engine.history("T-1")]


def test_a_reserved_claim_repeated_with_the_same_request_gets_reserved_again() -> None:
    engine = new_engine(review_document())
    reviewing(engine, "T-1", "h1")

    first = engine.claim("h1", ["review"], request="r1")
    again = engine.claim("h1", ["review"], request="r1")

    assert first is not None and again is not None
    assert first.reserved is True
    assert again == first
    claimed = [e for e in engine.history("T-1") if e.kind == "task_claimed"]
    assert claimed[-1].data["reserved"] is True
    assert claimed[0].data["reserved"] is False


def test_a_paused_token_with_a_reserved_task_readies_it_for_its_holder_on_resume() -> None:
    clock = Clock()
    with ControlPlane(review_document(), database="sqlite://", migrate=True, now=clock) as plane:
        heard: list[tuple[str, dict[str, str], str | None]] = []
        two: list[str] = []
        plane.on_task_ready(
            lambda state, labels, holder: heard.append((state, dict(labels), holder)), reserved=True
        )
        plane.on_task_ready(lambda state, labels: two.append(state))
        plane.start("T-1", {}, labels={"team": "x"})
        grant = plane.claim("h1", ["work"])
        assert grant is not None
        plane.report(grant.task, DONE, supervisor="h1")
        assert heard[-1] == ("review", {"team": "x"}, "h1")
        plane.pause("T-1")
        assert plane.claim("h1", ["review"]) is None  # a paused token's task waits
        heard.clear()
        two.clear()

        plane.resume("T-1")

        assert heard == [("review", {"team": "x"}, "h1")]
        assert two == ["review"]  # a 2-argument callback hears reserved tasks too
        assert plane.claim("h2", ["review"]) is None
        assert plane.claim("h1", ["review"]) is not None


def test_a_waiting_claim_of_the_holder_wakes_when_a_paused_reserved_task_resumes() -> None:
    with ControlPlane(review_document(), database="sqlite://", migrate=True, now=Clock()) as plane:
        waiting = WaitingClaims(lambda hear: plane.on_task_ready(hear, reserved=True))
        plane.start("T-1", {})
        grant = plane.claim("h1", ["work"])
        assert grant is not None
        plane.report(grant.task, DONE, supervisor="h1")
        plane.pause("T-1")

        async def main() -> tuple[bool, bool]:
            with (
                waiting.waiting(["review"], holder="h1") as mine,
                waiting.waiting(["review"], holder="h2") as other,
            ):
                plane.resume("T-1")
                await asyncio.sleep(0.1)
                return mine.is_set(), other.is_set()

        assert asyncio.run(main()) == (True, False)


def test_an_open_task_is_readied_with_no_holder() -> None:
    with ControlPlane(review_document(), database="sqlite://", migrate=True, now=Clock()) as plane:
        heard: list[str | None] = []
        plane.on_task_ready(lambda state, labels, holder: heard.append(holder), reserved=True)

        plane.start("T-1", {})

        assert heard == [None]


def test_a_task_requeued_after_a_failure_or_a_lapsed_lease_has_no_holder() -> None:
    clock = Clock()
    engine = new_engine(review_document(), clock=clock)
    engine.start("A", {})
    engine.start("B", {})
    failing = engine.claim("h1", ["work"])
    lapsing = engine.claim("h1", ["work"])
    assert failing is not None and lapsing is not None
    assert engine.get("A").holder == engine.get("B").holder == "h1"

    engine.report(failing.task, Outcome(kind="failed", error="boom"), supervisor="h1")
    clock.advance(minutes=30)  # past the lease; the task was never renewed
    engine.tick()

    for token in ("A", "B"):
        assert engine.get(token).holder is None
    rows: list[tuple[str, str | None]] = []
    for task_id in (failing.task, lapsing.task):
        with engine.store.transaction(engine.clock()) as tx:
            row = tx.task(task_id)
            assert row is not None
            rows.append((row.status, row.holder))
    assert rows == [("queued", "h1"), ("queued", "h1")]  # the holder column is kept


def test_a_06_graph_file_has_the_same_structure_and_checksum() -> None:
    from stateous.compiler.compile import compile_workflow

    built = json.loads(Path("examples/sdlc/build/sdlc.json").read_text(encoding="utf-8"))
    compiled = compile_workflow(sdlc_workflow())

    assert compiled == built
    assert checksum(compiled) == checksum(built)
    assert structure(compiled) == structure(built)
