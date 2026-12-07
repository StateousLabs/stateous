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
import time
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
from stateous.model.wire import Outcome, TaskGrant

from ..integration.test_serve_command import free, wait_for_health

ROOT = Path(__file__).parents[2]
FLOW = ROOT / "examples" / "render-farm"
FOLDER = ROOT / "examples" / "render-farm-supervisor"
GRAPH = FLOW / "build" / "render-farm.json"
STATEOUS = [sys.executable, "-m", "stateous"]
MODULES = ("app", "machine", *(path.stem for path in FOLDER.glob("*.py")))
NORTH = {"team": "north"}
SOUTH = {"team": "south"}
CHILD = "JOB-1.render.1.shard-1"
"""The id of the first shard of the job `JOB-1`."""
CHILD_2 = "JOB-1.render.1.shard-2"
RENDERING = "shard-1/rendering"
RENDERING_2 = "shard-2/rendering"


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
def plane(clock: Clock, on_path: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[ControlPlane]:
    monkeypatch.setenv("RENDER_FARM_FRAME_SECONDS", "0")  # a frame takes no time in a test
    monkeypatch.setenv("RENDER_FARM_QUIET_AFTER", "10m")  # whatever the developer exported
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
    tasks: int = 3,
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
                plane.tick()  # the clock of `stateous serve`
                await asyncio.sleep(0.05)
            stop.set()

        runs: list[asyncio.Task[int]] = []
        for machine in machines:
            folder = parent / machine
            shutil.copytree(
                FOLDER, folder, ignore=shutil.ignore_patterns("__pycache__", ".stateous")
            )
            (folder / "stateous.yaml").write_text(
                f"url: http://127.0.0.1:1\nname: {machine}\ntasks: {tasks}\n", encoding="utf-8"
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
        "work.py",
        *(
            f"shard_{number}_{state}.py"
            for number in (1, 2)
            for state in ("rendering", "packaging")
        ),
        *(
            f"collect_shard_{number}_{event}.py"
            for number in (1, 2)
            for event in ("holder_quiet", "holder_back", "remind")
        ),
    }


def test_a_job_renders_its_shards_and_packages_each_on_its_machine(plane: ControlPlane) -> None:
    start_job(plane, frames=3)
    # Each machine takes one shard. Then each runs its own routines, and the control plane
    # keeps the packaging of a shard for the machine that rendered it.
    for machine, owner, claim, token in (
        ("machine-a", "alice", RENDERING, CHILD),
        ("machine-b", "bob", RENDERING_2, CHILD_2),
    ):
        grant = plane.claim(machine, [claim], labels=NORTH, caller=owner)
        assert grant is not None and grant.token == token
        plane.report(
            grant.task, Outcome(kind="event", event="rendered"), supervisor=machine, caller=owner
        )

    run_until(
        plane,
        lambda: plane.get("JOB-1").status == "completed",
        machines=("machine-a", "machine-b"),
    )

    assert plane.get(CHILD).context["package"] == "JOB-1-1.zip"
    assert plane.get(CHILD_2).context["package"] == "JOB-1-2.zip"
    assert claimed_by(plane, CHILD, "packaging") == ["machine-a"]
    assert claimed_by(plane, CHILD_2, "packaging") == ["machine-b"]
    for shard in (CHILD, CHILD_2):
        reserved = [e.data["reserved"] for e in plane.history(shard) if e.kind == "task_claimed"]
        assert reserved == [False, True]  # packaging was reserved for the rendering machine
        assert plane.get(shard).labels == NORTH


def test_two_machines_that_compete_take_a_shard_each_and_render_its_frames(
    plane: ControlPlane, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RENDER_FARM_FRAME_SECONDS", "0.3")  # long enough for the other machine
    start_job(plane, frames=3)

    run_until(
        plane,
        lambda: plane.get("JOB-1").status == "completed",
        machines=("machine-a", "machine-b"),
        tasks=1,  # a machine renders one shard at a time
    )

    first = claimed_by(plane, CHILD, "rendering")
    second = claimed_by(plane, CHILD_2, "rendering")
    assert len(first) == len(second) == 1
    assert {first[0], second[0]} == {"machine-a", "machine-b"}  # two machines, one shard each
    for shard in (CHILD, CHILD_2):
        assert plane.get(shard).context["rendered"] == 3
        assert claimed_by(plane, shard, "packaging") == claimed_by(plane, shard, "rendering")
    assert "JOB-1: shard 1 rendered frames 1 to 3" in notes(plane, CHILD)
    assert "JOB-1: shard 2 rendered frames 4 to 6" in notes(plane, CHILD_2)


def test_a_claim_with_no_owner_is_refused_with_the_owner_header_message(
    plane: ControlPlane,
) -> None:
    with pytest.raises(Forbidden, match="x-machine-owner"):
        plane.holder_for("machine-a", caller="")
    with pytest.raises(Forbidden, match="x-machine-owner"):
        plane.claim("machine-a", [RENDERING], caller="")


def test_an_owner_may_use_only_the_names_of_their_own_machines(plane: ControlPlane) -> None:
    start_job(plane)

    with pytest.raises(Forbidden, match="machine-b is not a machine of alice"):
        plane.claim("machine-b", [RENDERING], labels=NORTH, caller="alice")  # bob's machine
    with pytest.raises(Forbidden, match="not a machine of"):
        plane.claim("my-laptop", [RENDERING], labels=NORTH, caller="alice")
    assert kinds(plane, CHILD) == ["started", "event_accepted", "entered", "task_queued"]
    grant = plane.claim("machine-a", [RENDERING], labels=NORTH, caller="alice")  # her own
    assert grant is not None
    assert claimed_by(plane, CHILD, "rendering") == ["machine-a"]
    with pytest.raises(Forbidden):  # nor may she report, or beat the heart, for bob's machine
        plane.heartbeat("machine-b", [grant.task], caller="alice")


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
    plane: ControlPlane, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    start_job(plane, frames=4)
    grant = claim_by_hand(plane, "machine-a")
    plane.set_memory(grant.task, "frames", 2, supervisor="machine-a", caller="alice")
    go_silent(plane, clock)  # machine-a goes away after two frames
    clock.pass_minutes(10)  # and it is quiet: the plane's `quiet_after` is 10 minutes
    plane.tick()
    assert "event_collected" in kinds(plane, CHILD)
    # A frame takes a moment, so the clock ticks between the claim and the end of the render.
    monkeypatch.setenv("RENDER_FARM_FRAME_SECONDS", "0.3")

    run_until(plane, lambda: plane.get("JOB-1").status == "completed", machines=("machine-a",))

    shard = plane.get(CHILD)
    assert shard.context["rendered"] == 4
    assert "JOB-1: shard 1 resumed after frame 2" in notes(plane, CHILD)
    quiet = [text for text in notes(plane, CHILD) if "has been quiet since" in text]
    back = [text for text in notes(plane, CHILD) if text.startswith("machine-a is back")]
    assert len(quiet) == 1 and len(back) == 1  # it was told quiet, and then back, once each
    assert claimed_by(plane, CHILD, "rendering") == ["machine-a", "machine-a"]
    assert "task_failed" not in kinds(plane, CHILD)  # silence is not a failure
    assert claimed_by(plane, CHILD, "packaging") == ["machine-a"]


def test_the_owner_of_a_lost_machine_releases_it_with_a_deadline(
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
    assert "holder_lost" not in events_of(plane, CHILD)

    clock.pass_minutes(121)
    plane.tick()
    assert "holder_lost" in events_of(plane, CHILD)  # the release fired
    assert state_of(plane, CHILD) == ("rendering", "active")  # a new visit, open to every machine
    assert plane.heartbeat("machine-a", [grant.task], caller="alice") == [grant.task]

    run_until(plane, lambda: plane.get("JOB-1").status == "completed", machines=("machine-b",))

    assert "JOB-1: shard 1 resumed after frame 2" in notes(plane, CHILD)  # machine-b went on
    assert claimed_by(plane, CHILD, "rendering")[-1] == "machine-b"
    assert claimed_by(plane, CHILD, "packaging") == ["machine-b"]


def events_of(plane: ControlPlane, token: str) -> list[object]:
    """The events that the token accepted, in order."""
    return [e.data.get("event") for e in plane.history(token) if e.kind == "event_accepted"]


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

    assert "holder_lost" in events_of(plane, CHILD)


def test_teams_never_see_each_others_jobs(plane: ControlPlane) -> None:
    start_job(plane, "JOB-1", team="north")
    start_job(plane, "JOB-1", team="south", frames=2)  # the same id in another team
    start_job(plane, "NORTH-ONLY", team="north")

    assert {t.token for t in plane.tokens(caller="carol")} == {"JOB-1", CHILD, CHILD_2}
    assert {t.token for t in plane.tokens(caller="alice")} == {
        "JOB-1",
        CHILD,
        CHILD_2,
        "NORTH-ONLY",
        "NORTH-ONLY.render.1.shard-1",
        "NORTH-ONLY.render.1.shard-2",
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


def test_a_caller_that_is_not_a_known_owner_is_refused_in_process(plane: ControlPlane) -> None:
    start_job(plane)

    with pytest.raises(Forbidden, match="mallory is not a known owner"):
        plane.get("JOB-1", caller="mallory")
    with pytest.raises(Forbidden, match="x-machine-owner"):
        plane.get("JOB-1", caller="")
    assert plane.get("JOB-1").status == "active"  # the service itself, with no caller, may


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
            "RENDER_FARM_QUIET_AFTER": "10m",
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


JOB = {"token": "JOB-1", "context": {"team": "north", "job": "JOB-1"}, "labels": NORTH}
ALICE = {"x-machine-owner": "alice"}


def test_the_example_serves_with_app_from_its_folder(tmp_path: Path) -> None:
    with served(tmp_path) as url:
        answer = httpx2.get(f"{url}/health", timeout=5)

    assert answer.status_code == 200
    assert answer.json()["workflow"] == "render-farm"


def test_over_http_only_the_owner_may_release_a_machines_claim(tmp_path: Path) -> None:
    claim = {"supervisor": "machine-a", "states": [RENDERING], "labels": NORTH}
    with served(tmp_path) as url, httpx2.Client(base_url=url, timeout=5) as http:
        assert http.post("/tokens", json=JOB, headers=ALICE).status_code == 201
        assert http.post("/tasks/claim", json=claim, headers=ALICE).status_code == 200
        path = f"/tokens/{CHILD}/release"
        teammate = http.post(path, json={}, headers={"x-machine-owner": "bob"})
        other_team = http.post(path, json={}, headers={"x-machine-owner": "carol"})
        nobody = http.post(path, json={})
        owner = http.post(path, json={}, headers=ALICE)

    assert (teammate.status_code, other_team.status_code, nobody.status_code) == (403, 404, 403)
    assert owner.status_code == 200


def test_over_http_only_the_owner_may_release_all_of_a_machines_claims(tmp_path: Path) -> None:
    claim = {"supervisor": "machine-a", "states": [RENDERING], "labels": NORTH}
    with served(tmp_path) as url, httpx2.Client(base_url=url, timeout=5) as http:
        assert http.post("/tokens", json=JOB, headers=ALICE).status_code == 201
        assert http.post("/tasks/claim", json=claim, headers=ALICE).status_code == 200
        path = "/holders/machine-a/release-all"
        teammate = http.post(path, json={}, headers={"x-machine-owner": "bob"})
        owner = http.post(path, json={}, headers=ALICE)

    assert teammate.status_code == 403
    assert teammate.json()["code"] == "forbidden"
    assert owner.status_code == 200
    assert owner.json()["refused"] == []


def test_over_http_a_request_with_no_owner_or_an_unknown_owner_is_refused(tmp_path: Path) -> None:
    claim = {"supervisor": "machine-a", "states": [RENDERING], "labels": NORTH}
    with served(tmp_path) as url, httpx2.Client(base_url=url, timeout=5) as http:
        assert http.post("/tokens", json=JOB, headers=ALICE).status_code == 201
        mallory = {"x-machine-owner": "mallory"}
        refused = {
            "start": http.post("/tokens", json={**JOB, "token": "JOB-2"}),
            "cancel": http.post("/tokens/JOB-1/cancel", json={}),
            "claim": http.post("/tasks/claim", json=claim),
            "list": http.get("/tokens"),
            "unknown start": http.post("/tokens", json={**JOB, "token": "JOB-2"}, headers=mallory),
            "unknown claim": http.post("/tasks/claim", json=claim, headers=mallory),
        }
        no_labels = http.post("/tokens", json={"token": "JOB-3", "context": {}})
        still_there = http.get("/tokens/JOB-1", headers=ALICE)

    for what, answer in refused.items():
        assert answer.status_code == 403, what
        assert answer.json()["code"] == "forbidden", what
    assert "x-machine-owner" in refused["start"].json()["error"]
    assert "mallory is not a known owner" in refused["unknown claim"].json()["error"]
    assert no_labels.status_code == 422  # the labels are checked first, then the owner
    assert still_there.status_code == 200
    assert still_there.json()["status"] == "active"  # the refused cancel changed nothing


def test_machines_over_http_render_a_job_as_their_owners(tmp_path: Path) -> None:
    """The real thing: `serve --app` and two `machine.py` processes. Each machine reaches
    the control plane over HTTP with the header of its owner, and claims its team's work."""
    environment = {**os.environ, "RENDER_FARM_FRAME_SECONDS": "0", "RENDER_FARM_QUIET_AFTER": "10m"}
    machines: list[subprocess.Popen[str]] = []
    status = ""
    with served(tmp_path) as url, httpx2.Client(base_url=url, timeout=5) as http:
        try:
            for machine in ("machine-a", "machine-b"):
                machines.append(
                    subprocess.Popen(
                        [sys.executable, str(FLOW / "machine.py"), machine, "--url", url],
                        cwd=tmp_path,
                        env=environment,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                )
            assert http.post("/tokens", json=JOB, headers=ALICE).status_code == 201
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline:
                status = http.get("/tokens/JOB-1", headers=ALICE).json()["status"]
                if status == "completed":
                    break
                time.sleep(0.2)
            history = http.get(f"/tokens/{CHILD}/history", headers=ALICE).json()
        finally:
            for process in machines:
                process.terminate()
            errors: list[str] = []
            for process in machines:
                try:
                    errors.append(process.communicate(timeout=30)[1])
                except subprocess.TimeoutExpired:
                    process.kill()
                    errors.append(process.communicate()[1])

    assert status == "completed", errors
    held = [e["data"]["holder"] for e in history if e["kind"] == "task_claimed"]
    assert held[0] == held[1] and held[0] in ("machine-a", "machine-b")
