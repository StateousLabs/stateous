"""Hard capacity (F9, spec 6c): `Limit`, checked inside the claim's transaction."""

from collections.abc import Mapping
from typing import Any

import pytest

from stateous import ControlPlane, Limit
from stateous.control.capacity import capacity_lock_name, checked_limits
from stateous.control.engine import Engine
from stateous.control.errors import InvalidArgument
from stateous.model.wire import Outcome

from .support import new_engine
from .test_collector import NOTE
from .test_collector import document as collector_document
from .test_holders import review_document as holders_document
from .test_holders import reviewing

TEAM_A = {"team": "a"}
TEAM_B = {"team": "b"}


def two_states() -> dict[str, Any]:
    return {
        "stateous": 1,
        "workflow": "w",
        "states": {"work": {"emits": ["done"]}, "check": {"emits": ["ok"]}},
        "events": {"done": {}, "ok": {}},
        "transitions": [
            {"from": "__start__", "to": "work"},
            {"from": "work", "to": "check", "on": "done"},
            {"from": "check", "to": "__end__", "on": "ok"},
        ],
        "schemas": {},
    }


def started(engine: Engine, count: int, labels: dict[str, str] | None = None) -> None:
    for n in range(count):
        engine.start(f"T-{n}-{labels and labels['team']}", {}, labels=labels)


def history_kinds(engine: Engine, token: str) -> list[str]:
    return [e.kind for e in engine.history(token)]


def test_a_limit_of_0_blocks_and_the_claim_answers_as_if_nothing_were_queued() -> None:
    engine = new_engine(two_states())
    engine.start("T-1", {})
    before = history_kinds(engine, "T-1")

    assert engine.claim("h1", ["work"], limits=[Limit("all", 0)]) is None

    assert history_kinds(engine, "T-1") == before
    assert engine.claim("h1", ["work"]) is not None  # nothing was held


def test_a_limit_stops_at_max_and_counts_claimed_tasks() -> None:
    engine = new_engine(two_states())
    started(engine, 3)
    limit = [Limit("all", 2)]

    assert engine.claim("h1", ["work"], limits=limit) is not None
    assert engine.claim("h2", ["work"], limits=limit) is not None
    assert engine.claim("h3", ["work"], limits=limit) is None


def test_a_limit_that_does_not_match_the_task_does_not_block_it() -> None:
    engine = new_engine(two_states())
    started(engine, 1, TEAM_B)

    grant = engine.claim("h1", ["work"], labels=TEAM_B, limits=[Limit("a", 0, labels=TEAM_A)])

    assert grant is not None


def test_a_limit_with_labels_counts_only_tokens_that_have_them() -> None:
    engine = new_engine(two_states())
    started(engine, 2, TEAM_A)
    started(engine, 2, TEAM_B)
    limit = [Limit("a", 1, labels=TEAM_A)]

    assert engine.claim("h1", ["work"], labels=TEAM_A, limits=limit) is not None
    assert engine.claim("h2", ["work"], labels=TEAM_A, limits=limit) is None
    assert engine.claim("h2", ["work"], labels=TEAM_B, limits=limit) is not None  # not counted


def test_the_states_filter_counts_only_those_states() -> None:
    engine = new_engine(two_states())
    engine.start("T-1", {})
    engine.start("T-2", {})
    first = engine.claim("h1", ["work"])
    assert first is not None
    engine.report(first.task, Outcome(kind="event", event="done"), supervisor="h1")  # T-1 -> check
    check = engine.claim("h1", ["check"])
    assert check is not None  # one claimed task in `check`
    only_check = Limit("check", 1, states=("check",))
    only_work = Limit("work", 1, states=("work",))

    assert engine.claim("h2", ["work"], limits=[only_check]) is not None  # work: not counted
    assert engine.claim("h3", ["work"], limits=[only_work]) is None  # work: one claimed now


def test_a_limit_on_an_event_claim_name_limits_collector_tasks() -> None:
    engine = new_engine(collector_document())
    engine.start("T-1", {})
    engine.fire("T-1", "answer_noted", NOTE)
    engine.fire("T-1", "answer_noted", {"n": 2})
    limit = [Limit("collect", 1, states=("@event:answer_noted",))]

    first = engine.claim("h1", ["@event:answer_noted"], limits=limit)
    assert first is not None and first.kind == "collect"
    assert engine.claim("h2", ["@event:answer_noted"], limits=limit) is None  # held back
    # a state task of the same token is not counted for the event limit
    assert engine.claim("h3", ["work"], limits=limit) is not None


def test_a_state_limit_does_not_count_collector_tasks() -> None:
    engine = new_engine(collector_document())
    engine.start("T-1", {})
    engine.fire("T-1", "answer_noted", NOTE)
    assert engine.claim("h1", ["@event:answer_noted"]) is not None

    grant = engine.claim("h2", ["work"], limits=[Limit("w", 1, states=("work",))])

    assert grant is not None


def test_held_counting_counts_reserved_tasks_and_a_reserved_task_of_the_holder_adds_0() -> None:
    engine = new_engine(holders_document())
    reviewing(engine, "T-1", "h1")  # T-1's review is reserved for h1
    engine.start("T-2", {})  # open `work`
    held = [Limit("held", 1, counting="held")]
    claimed = [Limit("claimed", 1)]

    # the reserved task counts as held, so an open task is blocked ...
    assert engine.claim("h2", ["work"], limits=held) is None
    # the reserved task adds 0 for its own holder: 1 held, max 1, still allowed
    grant = engine.claim("h1", ["review"], limits=held)
    assert grant is not None and grant.reserved is True
    assert engine.claim("h2", ["work"], limits=claimed) is None  # now it is claimed: counted


def test_a_task_that_already_counts_is_never_blocked_even_over_max() -> None:
    engine = new_engine(holders_document())
    reviewing(engine, "T-1", "h1")
    reviewing(engine, "T-2", "h1")  # two reservations for h1: count 2 under max 1
    engine.start("T-3", {})
    held = [Limit("held", 1, counting="held")]

    first = engine.claim("h1", ["review"], limits=held)
    assert first is not None and first.reserved is True
    assert engine.claim("h1", ["work"], limits=held) is None  # a new task is still refused
    second = engine.claim("h1", ["review"], limits=held)
    assert second is not None and second.reserved is True


def test_limits_of_one_key_agree_whatever_the_order_of_states() -> None:
    engine = new_engine(two_states())
    engine.start("T-1", {})

    grant = engine.claim(
        "h1", ["work"], limits=[Limit("k", 1, states=("a", "b")), Limit("k", 1, states=("b", "a"))]
    )

    assert grant is not None


def test_held_counting_without_a_reservation_counts_waiting_tasks() -> None:
    engine = new_engine(two_states())
    started(engine, 2)
    first = engine.claim("h1", ["work"])
    assert first is not None
    engine.report(first.task, Outcome(kind="waiting"), supervisor="h1")

    assert engine.claim("h2", ["work"], limits=[Limit("c", 1)]) is not None  # waiting: not claimed
    assert engine.claim("h3", ["work"], limits=[Limit("h", 1, counting="held")]) is None


def test_a_lock_wait_task_adds_0() -> None:
    document: dict[str, Any] = {
        "stateous": 1,
        "workflow": "w",
        "context": "Repo",
        "locks": {"lane": {"key": "{ctx.repo}"}},
        "states": {"work": {"emits": ["done"], "holds": "lane"}},
        "events": {"done": {}},
        "transitions": [
            {"from": "__start__", "to": "work"},
            {"from": "work", "to": "__end__", "on": "done"},
        ],
        "schemas": {
            "Repo": {
                "type": "object",
                "properties": {"repo": {"type": "string"}},
                "required": ["repo"],
            }
        },
    }
    engine = new_engine(document)
    engine.start("T-1", {"repo": "r"})
    engine.start("T-2", {"repo": "r"})  # waits for the lock: its task is lock_wait
    limit = [Limit("held", 1, counting="held")]

    assert engine.claim("h1", ["work"], limits=limit) is not None  # T-1; T-2 added 0
    assert history_kinds(engine, "T-2")[-1] == "lock_waiting"  # T-2 never claimed or held


def test_per_holder_counts_only_the_claims_holder() -> None:
    engine = new_engine(two_states())
    started(engine, 4)
    limit = [Limit("mine", 1, per_holder=True)]

    assert engine.claim("h1", ["work"], limits=limit) is not None
    assert engine.claim("h1", ["work"], limits=limit) is None  # h1 has one
    assert engine.claim("h2", ["work"], limits=limit) is not None  # h2 has none


def test_limits_that_share_a_key_share_one_count() -> None:
    engine = new_engine(two_states())
    started(engine, 3)

    assert engine.claim("h1", ["work"], limits=[Limit("k", 2)]) is not None
    assert engine.claim("h2", ["work"], limits=[Limit("k", 2), Limit("k", 2)]) is not None
    assert engine.claim("h3", ["work"], limits=[Limit("k", 2)]) is None


@pytest.mark.parametrize(
    "other",
    [
        Limit("k", 1, labels=TEAM_A),
        Limit("k", 1, states=("work",)),
        Limit("k", 1, per_holder=True),
        Limit("k", 1, counting="held"),
    ],
)
def test_limits_that_disagree_for_one_key_are_invalid_argument(other: Limit) -> None:
    engine = new_engine(two_states())
    engine.start("T-1", {})

    with pytest.raises(InvalidArgument, match="'k'"):
        engine.claim("h1", ["work"], limits=[Limit("k", 1), other])

    assert engine.claim("h1", ["work"]) is not None  # the refused claim took nothing


def test_the_plane_refuses_disagreeing_limits_with_invalid_argument() -> None:
    def capacity(caller: object, labels: Mapping[str, str]) -> list[Limit]:
        return [Limit("k", 1), Limit("k", 1, per_holder=True)]

    with ControlPlane(two_states(), database="sqlite://", migrate=True, capacity=capacity) as plane:
        plane.start("T-1", {})
        with pytest.raises(InvalidArgument):
            plane.claim("h1", ["work"])


@pytest.mark.parametrize(
    "bad",
    [
        Limit("", 1),
        Limit("x" * 257, 1),
        Limit("k", -1),
        Limit("k", True),
        Limit("k", 1, counting="all"),  # type: ignore[arg-type]
        Limit("k", 1, states=("a", 1)),  # type: ignore[arg-type]
        Limit("k", 1, labels={"a": 1}),  # type: ignore[dict-item]
        Limit("k", 1, per_holder=1),  # type: ignore[arg-type]
    ],
)
def test_a_malformed_limit_is_invalid_argument(bad: Limit) -> None:
    with pytest.raises(InvalidArgument):
        checked_limits([bad])


def test_the_next_task_in_claim_order_is_tried_when_one_is_held_back() -> None:
    engine = new_engine(two_states())
    engine.start("T-1", {}, labels=TEAM_A)  # the older task: blocked
    engine.start("T-2", {}, labels=TEAM_B)
    limit = [Limit("a", 0, labels=TEAM_A)]

    grant = engine.claim("h1", ["work"], limits=limit)

    assert grant is not None and grant.token == "T-2"


def test_the_plane_calls_capacity_with_the_caller_and_the_claims_labels() -> None:
    seen: list[tuple[object, dict[str, str]]] = []

    def capacity(caller: object, labels: Mapping[str, str]) -> list[Limit]:
        seen.append((caller, dict(labels)))
        return [Limit("a", 1, labels=TEAM_A)]

    with ControlPlane(two_states(), database="sqlite://", migrate=True, capacity=capacity) as plane:
        plane.start("T-1", {}, labels=TEAM_A)
        plane.start("T-2", {}, labels=TEAM_A)

        assert plane.claim("h1", ["work"], labels=TEAM_A, caller="alice") is not None
        assert plane.claim("h2", ["work"], labels=TEAM_A, caller="bob") is None

    assert seen == [("alice", TEAM_A), ("bob", TEAM_A)]


def test_capacity_lock_names_carry_the_scope_digest_only_with_every_scope_key() -> None:
    plain = capacity_lock_name(Limit("sub:ACME", 1), ())
    scoped = capacity_lock_name(Limit("sub:ACME", 1, labels={"org": "o1"}), ("org",))
    partial = capacity_lock_name(Limit("sub:ACME", 1), ("org",))

    assert plain == "capacity:/sub:ACME"
    assert partial == plain
    assert scoped.startswith("capacity:") and scoped.endswith("/sub:ACME") and scoped != plain
    assert capacity_lock_name(Limit("a", 1, labels={"org": "o1"}), ("org",)) != (
        capacity_lock_name(Limit("a", 1, labels={"org": "o2"}), ("org",))
    )


def starved_claims(url: str, **options: Any) -> list[str | None]:
    """25 tasks of org A, then one of org B, each org limited to 1: the tokens that three
    claims are granted."""

    def capacity(caller: object, labels: Mapping[str, str]) -> list[Limit]:
        return [Limit(key=f"org:{org}", max=1, labels={"org": org}) for org in ("A", "B")]

    with ControlPlane(
        two_states(), database=url, migrate=True, capacity=capacity, **options
    ) as plane:
        for n in range(25):
            plane.start(f"A-{n}", {}, labels={"org": "A"})
        plane.start("B-1", {}, labels={"org": "B"})
        grants = [plane.claim(f"s{n}", ["work"]) for n in range(3)]
    return [None if grant is None else grant.token for grant in grants]


def test_a_task_behind_twenty_held_back_ones_is_still_granted() -> None:
    assert starved_claims("sqlite://") == ["A-0", "B-1", None]
