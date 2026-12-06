"""The `deploys` example: its committed files are current, and the story it tells runs.

If a test of a committed file fails after a change to the compiler or the code
generator, write the files again. First run `uv run stateous compile
examples/deploys/flow.py`. Then write examples/deploys-supervisor/contract.py with
`generate_contract(load_graph(text))`, where `text` is the new graph file.

The tests that need a moment in time use a clock that they move: the run limit is 10
minutes and a re-check waits 5, and no test waits that long.
"""

from __future__ import annotations

import asyncio
import importlib
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import httpx2
import pytest

from stateous import ControlPlane, supervise
from stateous.compiler.codegen import generate_contract
from stateous.control.engine import Token
from stateous.control.inprocess import InProcess
from stateous.model.graph_file import load_graph
from stateous.model.wire import Outcome

from ..integration.test_serve_command import free, wait_for_health

ROOT = Path(__file__).parents[2]
FLOW = ROOT / "examples" / "deploys"
FOLDER = ROOT / "examples" / "deploys-supervisor"
GRAPH = FLOW / "build" / "deploys.json"
STATEOUS = [sys.executable, "-m", "stateous"]
MODULES = (
    "app",
    "contract",
    "building",
    "deploying",
    "checking",
    "promoting",
    "rolling_back",
    "fixing",
)
ACME = {"org": "acme"}
"""The labels of the example's supervisor (examples/deploys-supervisor/stateous.yaml)."""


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


def release(
    plane: ControlPlane,
    token: str,
    *,
    environment: str = "staging",
    org: str = "acme",
    flaky: int = 0,
    unhealthy: int = 0,
) -> Token:
    context = {
        "org": org,
        "service": "api",
        "version": "1.4.0",
        "environment": environment,
        "flaky": flaky,
        "unhealthy": unhealthy,
    }
    return plane.start(token, context, labels={"org": org})


def at_deploying(plane: ControlPlane, token: str, **context: object) -> Token:
    """A release that is built already: it enters `deploying` and takes its lock."""
    release(plane, token, **context)  # pyright: ignore[reportArgumentType]
    return plane.fire(token, "built").token


def run_until(plane: ControlPlane, until: Callable[[], bool], *, within: float = 40) -> None:
    """Run the example's supervisor over `plane`, in this process, until `until()`. The
    supervisor runs in a copy of its folder: it keeps its outbox beside its files."""

    async def main(folder: Path) -> int:
        stop = asyncio.Event()

        async def watch() -> None:
            while not until():
                await asyncio.sleep(0.05)
            stop.set()

        watcher = asyncio.create_task(watch())
        try:
            return await asyncio.wait_for(
                supervise(folder, InProcess(plane), stop=stop, idle=0.05), within
            )
        finally:
            watcher.cancel()

    with tempfile.TemporaryDirectory() as parent:
        folder = Path(parent) / "supervisor"
        shutil.copytree(FOLDER, folder, ignore=shutil.ignore_patterns("__pycache__", ".stateous"))
        assert asyncio.run(main(folder)) == 0


def state_of(plane: ControlPlane, token: str) -> tuple[str, str]:
    found = plane.get(token)
    return found.state, found.status


def kinds(plane: ControlPlane, token: str) -> list[str]:
    return [entry.kind for entry in plane.history(token)]


def test_the_committed_graph_file_and_contract_are_current(tmp_path: Path) -> None:
    out = tmp_path / "deploys.json"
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
        "building.py",
        "deploying.py",
        "checking.py",
        "promoting.py",
        "rolling_back.py",
        "fixing.py",
    }


def test_a_release_ships_to_staging_then_production(plane: ControlPlane) -> None:
    release(plane, "REL-1")

    run_until(plane, lambda: plane.get("REL-1").status == "completed")

    done = plane.get("REL-1")
    assert done.context["environment"] == "production"
    acquired = [e.data["key"] for e in plane.history("REL-1") if e.kind == "lock_acquired"]
    assert acquired == ["acme:staging", "acme:production"]
    released = [e.data["key"] for e in plane.history("REL-1") if e.kind == "lock_released"]
    assert released == ["acme:staging", "acme:production"]
    notes = [e.data["text"] for e in plane.history("REL-1") if e.kind == "note"]
    assert "deployed api 1.4.0 to staging" in notes
    assert "deployed api 1.4.0 to production" in notes


def test_one_deploy_per_environment_at_a_time(plane: ControlPlane) -> None:
    at_deploying(plane, "REL-1")
    at_deploying(plane, "REL-2")

    assert plane.lock("environment", "acme:staging").holder_token == "REL-1"
    assert plane.lock("environment", "acme:staging").queue == ["REL-2"]
    assert plane.claim("s1", ["deploying"], labels=ACME) is not None
    assert plane.claim("s1", ["deploying"], labels=ACME) is None  # REL-2 waits for the lock
    assert plane.get("REL-2").locks == [
        {"name": "environment", "key": "acme:staging", "position": 1}
    ]

    plane.fire("REL-1", "deployed")  # REL-1 leaves `deploying`

    assert plane.lock("environment", "acme:staging").holder_token == "REL-2"
    assert plane.lock("environment", "acme:staging").queue == []
    assert plane.claim("s2", ["deploying"], labels=ACME) is not None  # REL-2's task is queued now


def test_the_lock_is_for_an_organisation_and_an_environment(plane: ControlPlane) -> None:
    at_deploying(plane, "ACME-1")
    at_deploying(plane, "GLOBEX-1", org="globex")  # the same environment, another organisation
    at_deploying(plane, "ACME-2")  # the same organisation and environment

    assert plane.lock("environment", "acme:staging").holder_token == "ACME-1"
    assert plane.lock("environment", "acme:staging").queue == ["ACME-2"]
    assert plane.lock("environment", "globex:staging").holder_token == "GLOBEX-1"
    assert plane.lock("environment", "globex:staging").queue == []


def test_at_most_two_deploys_per_organisation_at_once(plane: ControlPlane) -> None:
    for number in (1, 2, 3):
        at_deploying(plane, f"ACME-{number}", environment=f"env-{number}")
    at_deploying(plane, "GLOBEX-1", org="globex")

    first = plane.claim("s1", ["deploying"], labels=ACME)
    second = plane.claim("s1", ["deploying"], labels=ACME)
    third = plane.claim("s1", ["deploying"], labels=ACME)

    assert first is not None and second is not None
    assert third is None  # a third deploy of acme waits, and nothing is recorded
    other = plane.claim("s1", ["deploying"], labels={"org": "globex"})
    assert other is not None and other.token == "GLOBEX-1"
    plane.report(first.task, Outcome(kind="event", event="deployed"), supervisor="s1")
    assert plane.claim("s1", ["deploying"], labels=ACME) is not None  # a place is free again


def test_a_deploy_that_runs_too_long_hits_its_run_limit(plane: ControlPlane, clock: Clock) -> None:
    at_deploying(plane, "REL-1")
    grant = plane.claim("s1", ["deploying"], labels=ACME)
    assert grant is not None

    # A fake clock with a heartbeat each minute, not a routine that sleeps: the test cannot
    # wait 10 minutes, and one jump would end the 2-minute lease and retry the task first.
    for _ in range(9):  # the routine runs on, and each minute it heartbeats
        clock.pass_minutes(1)
        assert plane.heartbeat("s1", [grant.task]) == []
        plane.tick()
    assert state_of(plane, "REL-1") == ("deploying", "active")
    clock.pass_minutes(2)  # 11 minutes since the claim: past the run limit of 10
    plane.tick()

    assert state_of(plane, "REL-1") == ("fixing", "active")
    assert "run_limit" in [e.data.get("event") for e in plane.history("REL-1")]
    assert plane.lock("environment", "acme:staging").holder_token is None  # `fixing` holds no lock
    assert plane.heartbeat("s1", [grant.task]) == [grant.task]  # the supervisor stops the routine


def count(plane: ControlPlane, token: str, kind: str) -> int:
    return kinds(plane, token).count(kind)


def notes(plane: ControlPlane, token: str) -> list[str]:
    return [e.data["text"] for e in plane.history(token) if e.kind == "note"]


def not_healthy(plane: ControlPlane, token: str) -> int:
    return sum("is not healthy" in text for text in notes(plane, token))


def test_an_unhealthy_release_is_checked_again_then_rolled_back(
    plane: ControlPlane, clock: Clock
) -> None:
    release(plane, "REL-1", unhealthy=2)

    run_until(plane, lambda: not_healthy(plane, "REL-1") == 1)
    assert state_of(plane, "REL-1") == ("checking", "active")
    clock.pass_minutes(5)  # the re-check is due
    plane.tick()
    assert count(plane, "REL-1", "timer_fired") == 1

    run_until(plane, lambda: not_healthy(plane, "REL-1") == 2)
    clock.pass_minutes(5)
    plane.tick()
    assert state_of(plane, "REL-1") == ("rolling_back", "active")

    run_until(plane, lambda: plane.get("REL-1").status == "completed")

    notes = [e.data["text"] for e in plane.history("REL-1") if e.kind == "note"]
    assert "rolled back api 1.4.0 from staging" in notes
    assert "deployed api 1.4.0 to production" not in notes


def test_an_operator_fixes_a_failed_deploy_resets_its_count_and_retries_it(
    plane: ControlPlane,
) -> None:
    release(plane, "REL-1", flaky=4)

    run_until(plane, lambda: state_of(plane, "REL-1") == ("fixing", "active"))
    assert count(plane, "REL-1", "event_accepted") >= 3
    assert plane.lock("environment", "acme:staging").holder_token is None

    plane.reset_counts("REL-1", ["failed"])  # the fix is made: three more tries
    plane.fire("REL-1", "fixed")
    run_until(plane, lambda: plane.get("REL-1").status == "completed")

    assert count(plane, "REL-1", "counts_reset") == 1
    # without the reset, the 4th failure (count 4) would have sent it to `fixing` again
    assert plane.get("REL-1").context["environment"] == "production"
    assert plane.get("REL-1").context["flaky"] == 0


def test_the_example_serves_with_app_from_its_folder(tmp_path: Path) -> None:
    port = free()
    url = f"http://127.0.0.1:{port}"
    process = subprocess.Popen(
        [*STATEOUS, "serve", "--app", "app:plane", "--listen", f"127.0.0.1:{port}"],
        cwd=FLOW,
        env={
            **os.environ,
            "STATEOUS_EXAMPLE_DB": f"sqlite:///{(tmp_path / 'deploys.db').as_posix()}",
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        wait_for_health(url, process)
        answer = httpx2.get(f"{url}/health", timeout=5)
        assert answer.status_code == 200
        assert answer.json()["workflow"] == "deploys"
        process.terminate()
        _, err = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()

    assert "Traceback" not in err
    assert not (FLOW / "deploys.db").exists()
