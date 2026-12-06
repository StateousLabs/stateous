"""`GET /holders/{holder}`: a holder's last contact, whether it is quiet, and its tasks."""

from starlette.testclient import TestClient

from stateous.control.plane import ControlPlane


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
