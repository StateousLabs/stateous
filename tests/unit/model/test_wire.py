"""What crosses the network between the control plane and a supervisor."""

import json
from typing import Any

import pytest

from stateous.model.wire import EventRecord, Outcome, Schedule, TaskGrant, WireError

GRANT = TaskGrant(
    task=7,
    token="TICKET-1",
    state="testing",
    visit=2,
    attempt=1,
    context={"repo": "acme/api"},
    memory={"dev": "session-1"},
    entered_by=EventRecord("failed", {"passed": 3, "failed": 1}),
)


def trip(data: dict[str, Any]) -> Any:
    return json.loads(json.dumps(data))


def test_a_grant_survives_the_trip() -> None:
    assert TaskGrant.from_json(trip(GRANT.to_json())) == GRANT


def test_a_grant_keys_are_its_field_names() -> None:
    assert GRANT.to_json() == {
        "task": 7,
        "token": "TICKET-1",
        "state": "testing",
        "visit": 2,
        "attempt": 1,
        "context": {"repo": "acme/api"},
        "memory": {"dev": "session-1"},
        "reserved": False,
        "entered_by": {"name": "failed", "payload": {"passed": 3, "failed": 1}},
    }


def test_a_grant_says_reserved_and_reads_a_missing_flag_as_false() -> None:
    body = trip(GRANT.to_json())
    del body["reserved"]
    reserved = TaskGrant(7, "T-1", "review", 1, 1, {}, {}, entered_by=None, reserved=True)

    assert TaskGrant.from_json(body).reserved is False
    assert reserved.to_json()["reserved"] is True
    assert TaskGrant.from_json(trip(reserved.to_json())) == reserved


def test_none_fields_are_left_out() -> None:
    first = TaskGrant(7, "T-1", "coding", 1, 1, {}, {}, entered_by=None)

    assert "entered_by" not in first.to_json()
    assert TaskGrant.from_json(trip(first.to_json())) == first
    assert EventRecord("done").to_json() == {"name": "done"}
    assert Schedule("remind", None, "1d").to_json() == {"event": "remind", "after": "1d"}


@pytest.mark.parametrize(
    "outcome",
    [
        Outcome("event", event="passed", payload={"passed": 3, "failed": 0}),
        Outcome("event", event="done"),
        Outcome("waiting", context={"pr": 88}),
        Outcome("failed", error="RuntimeError: boom"),
        Outcome("event", event="done", attempt=2),
        Outcome(
            "waiting",
            schedules=(
                Schedule("remind", {"who": "alex"}, "1d"),
                Schedule("escalate", None, "30m"),
            ),
        ),
    ],
)
def test_every_outcome_survives_the_trip(outcome: Outcome) -> None:
    assert Outcome.from_json(trip(outcome.to_json())) == outcome


def test_an_outcome_always_carries_its_context_and_schedules() -> None:
    assert Outcome("waiting").to_json() == {"kind": "waiting", "context": {}, "schedules": []}


def test_an_outcome_carries_its_attempt_only_when_it_has_one() -> None:
    assert Outcome("waiting", attempt=3).to_json()["attempt"] == 3
    assert "attempt" not in Outcome("waiting").to_json()


def test_a_minimal_outcome_is_read_with_defaults() -> None:
    assert Outcome.from_json({"kind": "waiting"}) == Outcome("waiting")


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        ([], "an outcome must be a JSON object"),
        ({"kind": "exploded"}, "'kind' must be 'event', 'waiting', 'failed' or 'done'"),
        ({"kind": "event"}, "an 'event' outcome needs 'event' as a string"),
        ({"kind": "failed"}, "a 'failed' outcome needs 'error' as a string"),
        ({"kind": "waiting", "context": [1]}, "'context' must be a JSON object or null"),
        ({"kind": "waiting", "payload": "x"}, "'payload' must be a JSON object or null"),
        ({"kind": "waiting", "schedules": {"event": "x"}}, "'schedules' must be a list"),
        ({"kind": "waiting", "schedules": [{"event": "x"}]}, "a schedule needs 'after'"),
        (
            {"kind": "waiting", "schedules": [{"event": "x", "after": "soon"}]},
            "'soon' is not a duration",
        ),
        ({"kind": "waiting", "schedules": [{"event": 3, "after": "1h"}]}, "needs 'event'"),
        ({"kind": "waiting", "attempt": "2"}, "an outcome needs 'attempt' as a whole number"),
        ({"kind": "waiting", "attempt": True}, "an outcome needs 'attempt' as a whole number"),
        ({"kind": "waiting", "attempt": 0}, "an outcome's 'attempt' is 1 or more"),
    ],
)
def test_a_malformed_outcome_is_refused_with_a_reason(data: Any, reason: str) -> None:
    with pytest.raises(WireError, match=reason):
        Outcome.from_json(data)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"task": "7"}, "a task grant needs 'task' as a whole number"),
        ({"task": True}, "a task grant needs 'task' as a whole number"),
        ({"token": None}, "a task grant needs 'token' as a string"),
        ({"context": None}, "a task grant needs 'context' as a JSON object"),
        ({"memory": []}, "'memory' must be a JSON object or null"),
        ({"entered_by": {"payload": {}}}, "an event record needs 'name' as a string"),
    ],
)
def test_a_malformed_grant_is_refused_with_a_reason(change: dict[str, Any], reason: str) -> None:
    data = {**GRANT.to_json(), **change}

    with pytest.raises(WireError, match=reason):
        TaskGrant.from_json(data)


def test_a_wire_error_is_a_value_error() -> None:
    assert issubclass(WireError, ValueError)


def test_a_grant_says_its_kind_event_and_payload_only_when_it_is_a_collector_task() -> None:
    state = TaskGrant(7, "T-1", "work", 1, 1, {}, {}, entered_by=None)
    collect = TaskGrant(
        8, "T-1", "@event:noted", 1, 1, {}, {}, entered_by=None,
        kind="collect", event="noted", payload={"n": 1},
    )  # fmt: skip

    assert state.kind == "state"
    assert (state.event, state.payload) == (None, None)
    assert "kind" not in state.to_json()
    assert collect.to_json()["kind"] == "collect"
    assert collect.to_json()["event"] == "noted"
    assert collect.to_json()["payload"] == {"n": 1}
    assert TaskGrant.from_json(trip(collect.to_json())) == collect
    assert TaskGrant.from_json(trip(state.to_json())) == state


def test_a_malformed_grant_kind_is_refused() -> None:
    with pytest.raises(WireError, match="'kind' must be 'state' or 'collect'"):
        TaskGrant.from_json({**GRANT.to_json(), "kind": "other"})


def test_a_done_outcome_survives_the_trip() -> None:
    done = Outcome(kind="done", context={"a": 1}, schedules=(Schedule("x", None, "1h"),))

    assert Outcome.from_json(trip(done.to_json())) == done
    assert Outcome.from_json({"kind": "done"}) == Outcome(kind="done")
