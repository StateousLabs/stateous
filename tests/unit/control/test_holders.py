"""Holders: who holds a task, as `holder_of` or the supervisor name gives it."""

import pytest

from stateous import ControlPlane
from stateous.control.access import HolderOf
from stateous.control.errors import InvalidArgument, TaskNotHeld
from stateous.model.wire import Outcome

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
