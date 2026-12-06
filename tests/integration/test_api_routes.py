"""`create_app(routes="tasks")`: the routes of a supervisor, and no others."""

import asyncio
from collections.abc import Iterator
from pathlib import Path

import httpx2
import pytest
from starlette.routing import Route
from starlette.testclient import TestClient

from stateous import ControlPlane, supervise
from stateous.control.api import create_app
from stateous.supervisor.remote import HttpTransport

from .supervising import compile_flow, database, init_folder
from .test_supervise_api import FLOW, WORK

TASK_PATHS = {
    ("POST", "/tasks/claim"),
    ("POST", "/tasks/heartbeat"),
    ("POST", "/tasks/{task:int}/report"),
    ("POST", "/tasks/{task:int}/note"),
    ("PUT", "/tasks/{task:int}/memory"),
    ("GET", "/health"),
}


def other_routes() -> list[tuple[str, str]]:
    """Every route of the full app but the six, built from its route table."""
    with ControlPlane(
        {
            "stateous": 1,
            "workflow": "w",
            "context": "C",
            "states": {"a": {"emits": ["e"]}},
            "events": {"e": {}},
            "transitions": [
                {"from": "__start__", "to": "a"},
                {"from": "a", "to": "__end__", "on": "e"},
            ],
            "schemas": {"C": {"type": "object", "properties": {}}},
        },
        database="sqlite://",
        migrate=True,
    ) as plane:
        app = create_app(plane)
    found: list[tuple[str, str]] = []
    for route in app.routes:
        assert isinstance(route, Route)
        for method in sorted(route.methods or ()):
            if method != "HEAD" and (method, route.path) not in TASK_PATHS:
                found.append((method, route.path))
    return found


@pytest.fixture
def tasks_app(engine: ControlPlane) -> Iterator[TestClient]:
    with TestClient(create_app(engine, routes="tasks")) as client:
        yield client


@pytest.mark.parametrize(("method", "path"), other_routes())
def test_a_tasks_app_answers_404_not_found_on(
    tasks_app: TestClient, method: str, path: str
) -> None:
    url = path.replace("{token}", "T-1").replace("{event}", "done")
    answer = tasks_app.request(method, url, json={})

    assert answer.status_code == 404


def test_a_tasks_app_serves_claim_heartbeat_report_note_memory_and_health(
    engine: ControlPlane, tasks_app: TestClient
) -> None:
    engine.start("T-1", {"repo": "r"})
    assert tasks_app.get("/health").status_code == 200
    granted = tasks_app.post("/tasks/claim", json={"supervisor": "s", "states": ["coding"]})
    assert granted.status_code == 200
    task = granted.json()["task"]
    assert tasks_app.post("/tasks/heartbeat", json={"supervisor": "s", "tasks": [task]}).json() == {
        "lost": []
    }
    assert (
        tasks_app.post(f"/tasks/{task}/note", json={"supervisor": "s", "text": "x"}).status_code
        == 204
    )
    memory = tasks_app.put(
        f"/tasks/{task}/memory", json={"supervisor": "s", "key": "k", "value": 1}
    )
    assert memory.status_code == 204
    done = tasks_app.post(
        f"/tasks/{task}/report", json={"supervisor": "s", "kind": "event", "event": "done"}
    )
    assert done.status_code == 200
    assert done.json()["holder"] is None


def test_create_app_refuses_an_unknown_routes_value(engine: ControlPlane) -> None:
    with pytest.raises(ValueError, match="routes"):
        create_app(engine, routes="some")  # type: ignore[arg-type]


def test_a_remote_supervisor_runs_against_a_tasks_app(tmp_path: Path) -> None:
    graph = compile_flow(tmp_path, FLOW)
    folder = tmp_path / "job-supervisor"
    init_folder(str(graph), folder)
    (folder / "work.py").write_text(WORK, encoding="utf-8")

    async def main() -> str:
        with ControlPlane(graph, database=database(tmp_path), migrate=True) as plane:
            plane.start("J-1", {"title": "first"})
            client = httpx2.AsyncClient(
                base_url="http://testserver",
                transport=httpx2.ASGITransport(app=create_app(plane, routes="tasks")),
            )
            stop = asyncio.Event()

            async def stop_when_done() -> None:
                while plane.get("J-1").status != "completed":
                    await asyncio.sleep(0.05)
                stop.set()

            watcher = asyncio.create_task(stop_when_done())
            await asyncio.wait_for(
                supervise(folder, HttpTransport("http://testserver", client=client), stop=stop),
                timeout=30,
            )
            await watcher
            return plane.get("J-1").status

    assert asyncio.run(main()) == "completed"
