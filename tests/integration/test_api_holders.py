"""`GET /holders/{holder}`: a holder's last contact, whether it is quiet, and its tasks."""

from starlette.testclient import TestClient

from stateous.control.api import create_app
from stateous.control.plane import ControlPlane

from .conftest import SDLC


def test_get_holders_answers_holder_last_contact_quiet_and_tasks(
    http: TestClient, engine: ControlPlane
) -> None:
    unknown = http.get("/holders/nobody")
    assert unknown.status_code == 200
    assert unknown.json() == {"holder": "nobody", "last_contact": None, "quiet": False, "tasks": []}

    http.post("/tokens", json={"token": "T-1", "context": {"repo": "acme/api"}})
    claimed = http.post("/tasks/claim", json={"supervisor": "my laptop", "states": ["coding"]})
    task = claimed.json()["task"]

    answer = http.get("/holders/my%20laptop")

    assert answer.status_code == 200
    body = answer.json()
    assert body["holder"] == "my laptop"
    assert body["quiet"] is False
    assert body["last_contact"].endswith("Z")
    assert body["tasks"] == [
        {"task": task, "token": "T-1", "state": "coding", "status": "claimed", "attempt": 1}
    ]
    assert engine.holder("my laptop").tasks[0].task == task


def test_a_refused_read_of_a_holder_is_403() -> None:
    with (
        ControlPlane(
            SDLC, database="sqlite://", migrate=True, authorize=lambda _c, _a, _l: False
        ) as plane,
        TestClient(create_app(plane)) as http,
    ):
        assert http.get("/holders/h1").status_code == 403
