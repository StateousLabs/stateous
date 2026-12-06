"""`reset_counts`: `count('x')` counts from the last reset of `x` (see the spec, 6a)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from stateous import ControlPlane
from stateous.control.engine import MOST_RESET_EVENTS, Engine
from stateous.control.errors import Forbidden, InvalidArgument, TokenNotActive
from stateous.control.graph import Graph
from stateous.control.store import Store

from ...parallel import DESIGN, TOP, parallel_document
from .support import TESTS_FAILED, TICKET, Clock, kinds, new_engine, sdlc


def fail_once(engine: Engine, token: str = "T-1") -> None:
    """From `coding`: done, then failed tests; back in `coding` while `count('failed') < 3`."""
    engine.fire(token, "done", None)
    engine.fire(token, "failed", TESTS_FAILED)


def started() -> Engine:
    engine = new_engine()
    engine.start("T-1", TICKET)
    return engine


def resets(engine: Engine, token: str = "T-1") -> list[Any]:
    return [e.data for e in engine.history(token) if e.kind == "counts_reset"]


def test_a_guard_counts_from_the_last_reset() -> None:
    engine = started()
    fail_once(engine)
    fail_once(engine)

    shown = engine.reset_counts("T-1", ["failed"])

    assert shown.state == "coding"
    assert resets(engine) == [{"events": ["failed"]}]
    fail_once(engine)  # without the reset this is the third failure: it would end the token
    assert engine.get("T-1").state == "coding"
    fail_once(engine)
    fail_once(engine)  # the third since the reset
    assert engine.get("T-1").status == "completed"


def test_a_reset_names_only_what_it_names() -> None:
    engine = started()
    fail_once(engine)
    fail_once(engine)

    engine.reset_counts("T-1", ["done"])

    fail_once(engine)  # `failed` still counts its three
    assert engine.get("T-1").status == "completed"


def test_a_stateous_event_can_be_reset() -> None:
    document = sdlc()
    document["transitions"].insert(
        6, {"from": "coding", "to": "coding", "on": "run_limit", "when": "count('run_limit') < 2"}
    )
    document["transitions"].insert(7, {"from": "coding", "to": "__end__", "on": "run_limit"})
    document["states"]["coding"]["run_limit"] = "1m"
    clock = Clock()
    engine = new_engine(document, clock=clock)
    engine.start("T-1", TICKET)

    def expire() -> None:
        grant = engine.claim("h1", ["coding"])
        assert grant is not None
        for _ in range(3):
            clock.advance(minutes=1)
            engine.heartbeat("h1", [grant.task])
            engine.tick()

    expire()
    assert engine.get("T-1").status == "active"
    engine.reset_counts("T-1", ["run_limit"])
    expire()  # the second expiry since the reset takes the first transition again
    assert engine.get("T-1").status == "active"
    assert resets(engine) == [{"events": ["run_limit"]}]


def test_a_paused_token_is_reset_at_once() -> None:
    engine = started()
    engine.pause("T-1")

    shown = engine.reset_counts("T-1", ["failed"])

    assert shown.status == "paused"
    assert kinds(engine, "T-1")[-1] == "counts_reset"


def test_an_unknown_name_is_invalid_argument_and_nothing_changes() -> None:
    engine = started()
    before = kinds(engine, "T-1")

    for names in (["nope"], ["failed", "nope"], ["started"]):
        with pytest.raises(InvalidArgument, match=names[-1]):
            engine.reset_counts("T-1", names)

    assert kinds(engine, "T-1") == before


@pytest.mark.parametrize("names", [["failed", "failed"], [f"e{i}" for i in range(65)]])
def test_more_than_64_or_repeated_names_are_invalid_argument(names: list[str]) -> None:
    engine = started()
    before = kinds(engine, "T-1")

    with pytest.raises(InvalidArgument):
        engine.reset_counts("T-1", names)

    assert kinds(engine, "T-1") == before
    assert MOST_RESET_EVENTS == 64


def test_an_empty_list_is_invalid_argument() -> None:
    engine = started()
    before = kinds(engine, "T-1")

    with pytest.raises(InvalidArgument, match="at least one"):
        engine.reset_counts("T-1", [])

    assert kinds(engine, "T-1") == before


def test_an_ended_token_is_token_not_active() -> None:
    engine = started()
    engine.cancel("T-1")
    before = kinds(engine, "T-1")

    with pytest.raises(TokenNotActive):
        engine.reset_counts("T-1", ["failed"])

    assert kinds(engine, "T-1") == before


def test_a_retry_with_the_same_idempotency_key_changes_nothing() -> None:
    engine = started()
    fail_once(engine)

    first = engine.reset_counts("T-1", ["failed"], key="k-1")
    second = engine.reset_counts("T-1", ["failed"], key="k-1")

    assert second == first
    assert len(resets(engine)) == 1
    fail_once(engine)
    engine.reset_counts("T-1", ["failed"], key="k-1")  # still a duplicate: no second reset
    assert len(resets(engine)) == 1


def test_an_authorizer_refusal_changes_nothing() -> None:
    seen: list[tuple[str, Mapping[str, str]]] = []

    def authorize(caller: object, action: str, labels: Mapping[str, str]) -> bool:
        seen.append((action, labels))
        return action != "reset_counts"

    with ControlPlane(sdlc(), database="sqlite://", migrate=True, authorize=authorize) as plane:
        plane.start("T-1", TICKET, labels={"team": "a"})
        with pytest.raises(Forbidden):
            plane.reset_counts("T-1", ["failed"])

        assert ("reset_counts", {"team": "a"}) in seen
        assert "counts_reset" not in [e.kind for e in plane.history("T-1")]


def test_the_plane_resets_and_takes_a_key() -> None:
    with ControlPlane(sdlc(), database="sqlite://", migrate=True) as plane:
        plane.start("T-1", TICKET)

        plane.reset_counts("T-1", ["failed"], key="k")
        plane.reset_counts("T-1", ["failed"], key="k")

        assert [e.kind for e in plane.history("T-1")].count("counts_reset") == 1


def test_a_child_token_can_be_reset() -> None:
    engine = Engine(Store("sqlite://"), Graph(parallel_document()), clock=Clock())
    engine.start(TOP, {"repo": "acme/api"})
    engine.fire(TOP, "done", None)

    shown = engine.reset_counts(DESIGN, ["lgtm"])

    assert shown.token == DESIGN
    assert [e.kind for e in engine.history(DESIGN)].count("counts_reset") == 1
