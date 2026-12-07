"""A holder's view reads tokens of several families without waiting for their locks."""

from starlette.testclient import TestClient

from stateous import ControlPlane
from stateous.control.api import create_app

from ..conftest import fresh_postgres_database, needs_postgres
from ..unit.control.test_capacity import two_states

pytestmark = needs_postgres


def test_a_holder_with_tasks_in_two_families_is_listed_and_answers_200() -> None:
    with ControlPlane(
        two_states(), database=fresh_postgres_database(), namespace="flow", migrate=True
    ) as plane:
        plane.start("T-1", {})
        plane.start("T-2", {})
        plane.claim("h1", ["work"])
        plane.claim("h1", ["work"])

        view = plane.holder("h1")
        with TestClient(create_app(plane)) as http:
            answer = http.get("/holders/h1")

    assert sorted(ref.token for ref in view.tasks) == ["T-1", "T-2"]
    assert answer.status_code == 200
    assert sorted(ref["token"] for ref in answer.json()["tasks"]) == ["T-1", "T-2"]
