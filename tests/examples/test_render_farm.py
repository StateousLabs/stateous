"""The `render-farm` example: its committed files are current, and the story it tells runs.

If a test of a committed file fails after a change to the compiler or the code
generator, write the files again. First run `uv run stateous compile
examples/render-farm/flow.py`. Then write examples/render-farm-supervisor/contract.py with
`generate_contract(load_graph(text))`, where `text` is the new graph file.

The tests that need a moment in time use a clock that they move: a lease lasts 2 minutes,
a machine is quiet after 10, and a reminder comes after an hour. No test waits that long.
A test that needs a machine to stop in the middle of a render plays that machine by hand
with the control plane's calls, and then lets the example's own routines go on.
"""

from __future__ import annotations

import asyncio
import importlib
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import httpx2
import pytest

from stateous import ControlPlane, Forbidden, TokenNotFound, supervise
from stateous.compiler.codegen import generate_contract
from stateous.control.inprocess import InProcess
from stateous.model.graph_file import load_graph
from stateous.model.wire import TaskGrant

from ..integration.test_serve_command import free, wait_for_health

ROOT = Path(__file__).parents[2]
FLOW = ROOT / "examples" / "render-farm"
FOLDER = ROOT / "examples" / "render-farm-supervisor"
GRAPH = FLOW / "build" / "render-farm.json"
STATEOUS = [sys.executable, "-m", "stateous"]
MODULES = (
    "app",
    "contract",
    "shard_rendering",
    "shard_packaging",
    "collect_shard_holder_quiet",
    "collect_shard_remind",
)
NORTH = {"team": "north"}
SOUTH = {"team": "south"}
CHILD = "JOB-1.render.1.shard"
"""The id of the shard that the job `JOB-1` starts."""
RENDERING = "shard/rendering"


class Clock:
    """A clock that a test moves."""

    def __init__(self) -> None:
        self.at = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.at

    def pass_minutes(self, minutes: int) -> None:
        self.at += timedelta(minutes=minutes)


@pytest.fixture
def on_path(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The two folders first on sys.path, as `serve --app` and the supervisor have them;
    the example's modules imported fresh, and removed again after the test."""
    saved = {name: sys.modules.pop(name) for name in MODULES if name in sys.modules}
    monkeypatch.syspath_prepend(str(FOLDER))  # pyright: ignore[reportUnknownMemberType]
    monkeypatch.syspath_prepend(str(FLOW))  # pyright: ignore[reportUnknownMemberType]
    yield
    for name in MODULES:
        sys.modules.pop(name, None)
    sys.modules.update(saved)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def plane(clock: Clock, on_path: None) -> Iterator[ControlPlane]:
    build = cast("Callable[..., ControlPlane]", importlib.import_module("app").build)
    with build("sqlite://", now=clock) as made:
        yield made


def start_job(
    plane: ControlPlane, token: str = "JOB-1", *, team: str = "north", frames: int = 4
) -> None:
    plane.start(token, {"team": team, "job": token, "frames": frames}, labels={"team": team})


def run_until(
    plane: ControlPlane,
    until: Callable[[], bool],
    *,
    machines: tuple[str, ...] = ("machine-a",),
    within: float = 40,
) -> None:
    """Run the example's supervisor over `plane`, in this process, once for each machine,
    until `until()`. A machine is a copy of the folder with its own name in `stateous.yaml`
    (its holder) and its own outbox. It calls the plane as its owner does."""
    owners = cast("dict[str, str]", importlib.import_module("app").OWNERS)
    teams = cast("dict[str, str]", importlib.import_module("app").TEAMS)

    async def main(parent: Path) -> list[int]:
        stop = asyncio.Event()

        async def watch() -> None:
            while not until():
                await asyncio.sleep(0.05)
            stop.set()

        runs: list[asyncio.Task[int]] = []
        for machine in machines:
            folder = parent / machine
            shutil.copytree(
                FOLDER, folder, ignore=shutil.ignore_patterns("__pycache__", ".stateous")
            )
            (folder / "stateous.yaml").write_text(
                f"url: http://127.0.0.1:1\nname: {machine}\n", encoding="utf-8"
            )
            owner = owners[machine]
            labels = {"team": teams[owner]}
            runs.append(
                asyncio.create_task(
                    supervise(
                        folder, InProcess(plane, caller=owner), stop=stop, idle=0.05, labels=labels
                    )
                )
            )
            await asyncio.sleep(0.2)  # each folder is loaded before the next one is
        watcher = asyncio.create_task(watch())
        try:
            return await asyncio.wait_for(asyncio.gather(*runs), within)
        finally:
            watcher.cancel()

    with tempfile.TemporaryDirectory() as parent:
        assert asyncio.run(main(Path(parent))) == [0] * len(machines)


def claim_by_hand(plane: ControlPlane, machine: str = "machine-a") -> TaskGrant:
    """A machine claims the render of the shard and stops there: it sends no heartbeat."""
    owners = cast("dict[str, str]", importlib.import_module("app").OWNERS)
    grant = plane.claim(machine, [RENDERING], labels=NORTH, caller=owners[machine])
    assert grant is not None
    return grant


def go_silent(plane: ControlPlane, clock: Clock) -> None:
    """The lease of the claimed task ends: under `on_silence="wait"` that is silence."""
    clock.pass_minutes(3)
    plane.tick()


def state_of(plane: ControlPlane, token: str) -> tuple[str, str]:
    found = plane.get(token)
    return found.state, found.status


def kinds(plane: ControlPlane, token: str) -> list[str]:
    return [entry.kind for entry in plane.history(token)]


def notes(plane: ControlPlane, token: str) -> list[str]:
    return [e.data["text"] for e in plane.history(token) if e.kind == "note"]


def claimed_by(plane: ControlPlane, token: str, state: str) -> list[str]:
    """The holders of the claims of the token's tasks of `state`, in order."""
    history = plane.history(token)
    queued = {
        e.data["task"] for e in history if e.kind == "task_queued" and e.data["state"] == state
    }
    return [
        e.data["holder"] for e in history if e.kind == "task_claimed" and e.data["task"] in queued
    ]


def test_the_committed_graph_file_and_contract_are_current(tmp_path: Path) -> None:
    out = tmp_path / "render-farm.json"
    done = subprocess.run(
        [*STATEOUS, "compile", str(FLOW / "flow.py"), "--out", str(out)],
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert out.read_text(encoding="utf-8") == GRAPH.read_text(encoding="utf-8")
    contract = (FOLDER / "contract.py").read_text(encoding="utf-8")
    assert contract == generate_contract(load_graph(GRAPH.read_text(encoding="utf-8")))
    names = {path.name for path in FOLDER.iterdir()} - {"__pycache__", ".stateous"}
    assert names == {
        "contract.py",
        "stateous.yaml",
        "shard_rendering.py",
        "shard_packaging.py",
        "collect_shard_holder_quiet.py",
        "collect_shard_remind.py",
    }


def test_a_job_renders_its_shards_and_packages_each_on_its_machine(plane: ControlPlane) -> None:
    start_job(plane, frames=3)

    # Two machines of the team compete for the shard. The one that renders it packages it.
    run_until(
        plane, lambda: plane.get("JOB-1").status == "completed", machines=("machine-a", "machine-b")
    )

    shard = plane.get(CHILD)
    assert shard.status == "completed"
    assert shard.context["rendered"] == 3
    assert shard.context["package"] == "JOB-1.zip"
    rendered_by = claimed_by(plane, CHILD, "rendering")
    packaged_by = claimed_by(plane, CHILD, "packaging")
    assert len(rendered_by) == 1
    assert packaged_by == rendered_by  # the package is made where the frames are
    reserved = [e.data["reserved"] for e in plane.history(CHILD) if e.kind == "task_claimed"]
    assert reserved == [False, True]  # packaging was reserved for the machine that rendered
    assert plane.get("JOB-1").labels == NORTH
    assert shard.labels == NORTH


def test_a_machine_that_goes_quiet_gets_a_note_and_a_reminder(
    plane: ControlPlane, clock: Clock
) -> None:
    start_job(plane)
    claim_by_hand(plane, "machine-a")
    go_silent(plane, clock)
    assert "task_silent" in kinds(plane, CHILD)
    clock.pass_minutes(10)  # the machine is quiet after 10 minutes
    plane.tick()

    assert "event_collected" in kinds(plane, CHILD)
    assert state_of(plane, CHILD) == ("rendering", "active")  # nothing moved
    # Another machine of the team runs the collector. It cannot take the render: that is
    # kept for the machine that went quiet.
    run_until(
        plane,
        lambda: any("has been quiet since" in text for text in notes(plane, CHILD)),
        machines=("machine-b",),
    )
    assert state_of(plane, CHILD) == ("rendering", "active")
    assert claimed_by(plane, CHILD, "rendering") == ["machine-a"]

    clock.pass_minutes(60)  # the reminder is due
    plane.tick()
    run_until(
        plane,
        lambda: any(text.startswith("reminder:") for text in notes(plane, CHILD)),
        machines=("machine-b",),
    )

    assert state_of(plane, CHILD) == ("rendering", "active")
    assert "machine-a has been quiet since" in " ".join(notes(plane, CHILD))
    assert plane.get("JOB-1").status == "active"


def test_a_machine_that_comes_back_resumes_its_render_from_memory(
    plane: ControlPlane, clock: Clock
) -> None:
    start_job(plane, frames=4)
    grant = claim_by_hand(plane, "machine-a")
    plane.set_memory(grant.task, "frames", 2, supervisor="machine-a", caller="alice")
    go_silent(plane, clock)  # machine-a goes away after two frames

    run_until(plane, lambda: plane.get("JOB-1").status == "completed", machines=("machine-a",))

    shard = plane.get(CHILD)
    assert shard.context["rendered"] == 4
    assert "JOB-1: resumed after frame 2 of 4" in notes(plane, CHILD)
    assert claimed_by(plane, CHILD, "rendering") == ["machine-a", "machine-a"]
    assert "task_failed" not in kinds(plane, CHILD)  # silence is not a failure
    assert claimed_by(plane, CHILD, "packaging") == ["machine-a"]


def test_an_operator_releases_a_lost_machine_with_a_deadline(
    plane: ControlPlane, clock: Clock
) -> None:
    start_job(plane, frames=4)
    grant = claim_by_hand(plane, "machine-a")
    plane.set_memory(grant.task, "frames", 2, supervisor="machine-a", caller="alice")
    go_silent(plane, clock)
    deadline = clock.at + timedelta(hours=2)

    # The owner of the lost machine gives it two hours, then lets another machine go on.
    plane.release_holder(CHILD, deadline, caller="alice", scope=NORTH)
    assert "release_set" in kinds(plane, CHILD)
    assert plane.claim("machine-b", [RENDERING], labels=NORTH, caller="bob") is None  # still kept

    clock.pass_minutes(121)
    plane.tick()
    assert "release_set" in kinds(plane, CHILD)
    assert state_of(plane, CHILD) == ("rendering", "active")  # a new visit, open to every machine
    assert plane.heartbeat("machine-a", [grant.task], caller="alice") == [grant.task]

    run_until(plane, lambda: plane.get("JOB-1").status == "completed", machines=("machine-b",))

    assert "JOB-1: resumed after frame 2 of 4" in notes(plane, CHILD)  # machine-b went on
    assert claimed_by(plane, CHILD, "rendering")[-1] == "machine-b"
    assert claimed_by(plane, CHILD, "packaging") == ["machine-b"]


def test_only_the_owner_may_release_a_machines_claim(plane: ControlPlane) -> None:
    start_job(plane)
    claim_by_hand(plane, "machine-a")
    before = kinds(plane, CHILD)

    with pytest.raises(Forbidden):
        plane.release_holder(CHILD, caller="bob", scope=NORTH)  # a teammate, not the owner
    with pytest.raises(Forbidden):
        plane.release_holder(CHILD, caller=None, scope=NORTH)  # the service itself
    with pytest.raises(Forbidden):
        plane.release_holder(CHILD, caller="carol", scope=NORTH)  # another team
    assert kinds(plane, CHILD) == before  # a refusal changes nothing

    plane.release_holder(CHILD, caller="alice", scope=NORTH)

    assert "holder_lost" in [e.data.get("event") for e in plane.history(CHILD)]


def test_teams_never_see_each_others_jobs(plane: ControlPlane) -> None:
    start_job(plane, "JOB-1", team="north")
    start_job(plane, "JOB-1", team="south", frames=2)  # the same id in another team
    start_job(plane, "NORTH-ONLY", team="north")

    assert {t.token for t in plane.tokens(caller="carol")} == {"JOB-1", CHILD}
    assert {t.token for t in plane.tokens(caller="alice")} == {
        "JOB-1",
        CHILD,
        "NORTH-ONLY",
        "NORTH-ONLY.render.1.shard",
    }
    assert plane.get("JOB-1", caller="carol").context["frames"] == 2
    assert plane.get("JOB-1", caller="alice").context["frames"] == 4
    with pytest.raises(TokenNotFound):
        plane.get("NORTH-ONLY", caller="carol")
    grant = plane.claim("machine-c", [RENDERING], caller="carol")
    assert grant is not None and grant.labels == SOUTH
    assert plane.claim("machine-c", [RENDERING], caller="carol") is None  # north's are not hers
    north = plane.claim("machine-a", [RENDERING], caller="alice")
    assert north is not None and north.labels == NORTH
    with pytest.raises(Forbidden):  # a team cannot start a job for another
        plane.start("JOB-9", {"team": "north", "job": "x"}, labels=NORTH, caller="carol")


@contextmanager
def served(tmp_path: Path) -> Generator[str]:
    """`stateous serve --app app:plane` from the example's folder, over a database under
    `tmp_path`. Yields its URL, and checks that it stops cleanly."""
    port = free()
    url = f"http://127.0.0.1:{port}"
    process = subprocess.Popen(
        [*STATEOUS, "serve", "--app", "app:plane", "--listen", f"127.0.0.1:{port}"],
        cwd=FLOW,
        env={
            **os.environ,
            "STATEOUS_EXAMPLE_DB": f"sqlite:///{(tmp_path / 'render-farm.db').as_posix()}",
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        wait_for_health(url, process)
        yield url
        process.terminate()
        _, err = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()

    assert "Traceback" not in err
    assert not (FLOW / "render-farm.db").exists()


def test_the_example_serves_with_app_from_its_folder(tmp_path: Path) -> None:
    with served(tmp_path) as url:
        answer = httpx2.get(f"{url}/health", timeout=5)

    assert answer.status_code == 200
    assert answer.json()["workflow"] == "render-farm"


def test_over_http_only_the_owner_may_release_a_machines_claim(tmp_path: Path) -> None:
    job = {"token": "JOB-1", "context": {"team": "north", "job": "JOB-1"}, "labels": NORTH}
    claim = {"supervisor": "machine-a", "states": [RENDERING], "labels": NORTH}
    with served(tmp_path) as url, httpx2.Client(base_url=url, timeout=5) as http:
        alice = {"x-machine-owner": "alice"}
        assert http.post("/tokens", json=job, headers=alice).status_code == 201
        assert http.post("/tasks/claim", json=claim, headers=alice).status_code == 200
        path = f"/tokens/{CHILD}/release"
        teammate = http.post(path, json={}, headers={"x-machine-owner": "bob"})
        other_team = http.post(path, json={}, headers={"x-machine-owner": "carol"})
        nobody = http.post(path, json={})
        owner = http.post(path, json={}, headers=alice)

    assert (teammate.status_code, other_team.status_code, nobody.status_code) == (403, 404, 403)
    assert owner.status_code == 200
