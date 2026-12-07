"""The release routes: `POST` and `DELETE /tokens/{id}/release`, and `POST
/holders/{holder}/release-all`."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from starlette.testclient import TestClient

from stateous.control.api import create_app
from stateous.control.plane import ControlPlane

DOCUMENT: dict[str, Any] = {
    "stateous": 1,
    "workflow": "w",
    "states": {
        "work": {"emits": ["done", "skip"]},
        "solo": {"emits": ["finished"]},
    },
    "events": {"done": {}, "skip": {}, "finished": {}},
    "transitions": [
        {"from": "__start__", "to": "work"},
        {"from": "work", "to": "__end__", "on": "done"},
        {"from": "work", "to": "solo", "on": "skip"},
        {"from": "work", "to": "work", "on": "holder_lost"},
        {"from": "solo", "to": "__end__", "on": "finished"},
    ],
    "schemas": {},
}


@pytest.fixture
def plane() -> Iterator[ControlPlane]:
    with ControlPlane(DOCUMENT, database="sqlite://", migrate=True) as found:
        yield found


@pytest.fixture
def http(plane: ControlPlane) -> Iterator[TestClient]:
    with TestClient(create_app(plane)) as client:
        yield client


def claimed(http: TestClient, token: str, holder: str = "h1") -> int:
    assert http.post("/tokens", json={"token": token, "context": {}}).status_code == 201
    answer = http.post("/tasks/claim", json={"supervisor": holder, "states": ["work"]})
    task: int = answer.json()["task"]
    return task


def test_release_routes_answer_the_token_and_release_all_answers_released_skipped_and_refused(
    http: TestClient,
) -> None:
    claimed(http, "T-1")
    now = http.post("/tokens/T-1/release", json={})
    assert now.status_code == 200
    assert (now.json()["state"], now.json()["visit"]) == ("work", 2)
    http.post("/tokens/T-1/cancel")  # so that the next claim gets the next token

    claimed(http, "T-2")
    later = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    assert http.post("/tokens/T-2/release", json={"at": later}).status_code == 200
    cancelled = http.delete("/tokens/T-2/release")
    assert cancelled.status_code == 200
    assert cancelled.json()["token"] == "T-2"
    assert http.delete("/tokens/T-2/release").status_code == 200  # nothing pending: a no-op

    task = claimed(http, "T-3")
    http.post(f"/tasks/{task}/report", json={"kind": "event", "event": "skip", "supervisor": "h1"})
    http.post("/tasks/claim", json={"supervisor": "h1", "states": ["solo"]})

    answer = http.post("/holders/h1/release-all", json={})

    assert answer.status_code == 200
    assert answer.json() == {"released": ["T-2"], "skipped": ["T-3"], "refused": []}
    # T-1 took holder_lost above and was queued again: no holder now.
    assert http.post("/holders/h1/release-all", json={"labels": {"a": "b"}}).json() == {
        "released": [],
        "skipped": [],
        "refused": [],
    }
    assert http.post("/holders/h1/release-all", json={"labels": "x"}).status_code == 422
    assert http.post("/holders/" + "x" * 257 + "/release-all", json={}).status_code == 422


def test_release_at_needs_a_zone_and_a_past_time_fires_at_the_next_tick(
    http: TestClient, plane: ControlPlane
) -> None:
    claimed(http, "T-1")
    for bad in ("2030-01-01T09:00:00", "tomorrow", 5):
        answer = http.post("/tokens/T-1/release", json={"at": bad})
        assert answer.status_code == 422
        assert answer.json()["code"] == "invalid_argument"
    assert not [e for e in plane.history("T-1") if e.kind == "release_set"]

    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    assert http.post("/tokens/T-1/release", json={"at": past}).status_code == 200
    assert plane.get("T-1").visit == 1

    plane.tick()

    assert plane.get("T-1").visit == 2
    accepted = [e for e in plane.history("T-1") if e.data.get("event") == "holder_lost"]
    assert accepted[-1].data["payload"] == {"holder": "h1", "reason": "released"}


def test_no_holder_and_no_holder_lost_are_409(http: TestClient) -> None:
    task = claimed(http, "T-1")
    http.post(f"/tasks/{task}/report", json={"kind": "event", "event": "skip", "supervisor": "h1"})
    http.post("/tasks/claim", json={"supervisor": "h1", "states": ["solo"]})
    lost = http.post("/tokens/T-1/release", json={})
    assert (lost.status_code, lost.json()["code"]) == (409, "no_holder_lost")
    assert http.delete("/tokens/T-1/release").json()["code"] == "no_holder_lost"

    http.post("/tokens", json={"token": "T-0", "context": {}})  # queued: no holder
    none = http.post("/tokens/T-0/release", json={})
    assert (none.status_code, none.json()["code"]) == (409, "no_holder")

    http.post("/tokens/T-1/cancel")
    ended = http.post("/tokens/T-1/release", json={})
    assert (ended.status_code, ended.json()["code"]) == (409, "token_not_active")
