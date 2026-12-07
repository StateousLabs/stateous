"""The `expense-approval` example: its committed files are current, and the story it tells runs.

If a test of a committed file fails after a change to the compiler or the code
generator, write the files again. First run `uv run stateous compile
examples/expense-approval/flow.py`. Then write
examples/expense-approval-supervisor/contract.py with
`generate_contract(load_graph(text))`, where `text` is the new graph file.

The tests that need a moment in time use a clock that they move: a reminder comes after a
day and a review times out after a week. No test waits that long.
"""

from __future__ import annotations

import asyncio
import importlib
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

from stateous import ControlPlane, Forbidden, TokenNotFound, supervise
from stateous.compiler.codegen import generate_contract
from stateous.control.inprocess import InProcess
from stateous.model.graph_file import load_graph

from ..integration.test_serve_command import free, wait_for_health

ROOT = Path(__file__).parents[2]
FLOW = ROOT / "examples" / "expense-approval"
FOLDER = ROOT / "examples" / "expense-approval-supervisor"
GRAPH = FLOW / "build" / "expense-approval.json"
STATEOUS = [sys.executable, "-m", "stateous"]
MODULES = ("app", "work", *(path.stem for path in FOLDER.glob("*.py")))
CLAIM = {"employee": "erin", "amount": 120, "description": "train to the client"}


class Clock:
    """A clock that a test moves."""

    def __init__(self) -> None:
        self.at = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.at

    def pass_days(self, days: int) -> None:
        self.at += timedelta(days=days)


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


def run_until(plane: ControlPlane, until: Callable[[], bool], *, within: float = 40) -> None:
    """Run the example's supervisor over `plane`, in this process, until `until()`. The
    supervisor runs in a copy of its folder: it keeps its outbox beside its files."""

    async def main(folder: Path) -> int:
        stop = asyncio.Event()

        async def watch() -> None:
            while not until():
                plane.tick()  # the clock of `stateous serve`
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


def notes(plane: ControlPlane, token: str) -> list[str]:
    return [e.data["text"] for e in plane.history(token) if e.kind == "note"]


def waits_for(plane: ControlPlane, token: str, who: str) -> Callable[[], bool]:
    """True when the routine of a review state has run: its note is in the history."""
    return lambda: any(text.endswith(f"waits for {who}") for text in notes(plane, token))


def test_the_committed_graph_file_and_contract_are_current(tmp_path: Path) -> None:
    out = tmp_path / "expense-approval.json"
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
        "manager_review.py",
        "finance_review.py",
        "revising.py",
        "work.py",
        "collect_comment_added.py",
        "collect_remind.py",
    }


def test_a_claim_is_approved_then_paid_then_purged(plane: ControlPlane) -> None:
    plane.start("CLAIM-1", CLAIM)
    run_until(plane, waits_for(plane, "CLAIM-1", "a manager"))
    assert state_of(plane, "CLAIM-1") == ("manager_review", "active")

    plane.fire("CLAIM-1", "approved", caller="manager")
    run_until(plane, waits_for(plane, "CLAIM-1", "finance"))
    assert state_of(plane, "CLAIM-1") == ("finance_review", "active")

    plane.fire("CLAIM-1", "paid", caller="finance")
    assert state_of(plane, "CLAIM-1")[1] == "completed"
    assert plane.purge("CLAIM-1", caller="finance").purged == 1
    with pytest.raises(TokenNotFound):
        plane.get("CLAIM-1")


def test_a_comment_is_kept_without_moving_the_claim(plane: ControlPlane) -> None:
    plane.start("CLAIM-1", CLAIM)
    run_until(plane, waits_for(plane, "CLAIM-1", "a manager"))
    before = plane.get("CLAIM-1")

    plane.fire("CLAIM-1", "comment_added", {"by": "rita", "text": "the receipt is missing"})
    plane.fire("CLAIM-1", "comment_added", {"by": "max", "text": "it is on the way"})
    run_until(plane, lambda: sum(t.startswith("comment by") for t in notes(plane, "CLAIM-1")) == 2)

    after = plane.get("CLAIM-1")
    kept = [text for text in notes(plane, "CLAIM-1") if text.startswith("comment by")]
    assert sorted(kept) == [
        "comment by max: it is on the way",
        "comment by rita: the receipt is missing",
    ]
    assert after.context == before.context  # a collector changes nothing in the claim
    assert (after.state, after.status, after.visit) == (before.state, before.status, before.visit)
    assert kinds(plane, "CLAIM-1").count("event_collected") == 2
    assert "transitioned" not in kinds(plane, "CLAIM-1")


def test_a_rejected_claim_is_resubmitted_and_its_rejection_count_starts_again(
    plane: ControlPlane,
) -> None:
    # Three rejections in a row close the claim.
    plane.start("CLAIM-1", CLAIM)
    for _ in range(2):
        plane.fire("CLAIM-1", "rejected")
        assert state_of(plane, "CLAIM-1") == ("revising", "active")
        plane.fire("CLAIM-1", "resubmitted")
    plane.fire("CLAIM-1", "rejected")
    assert state_of(plane, "CLAIM-1")[1] == "completed"

    # A resubmission with new papers starts the count again: the same three rejections
    # do not close this claim.
    plane.start("CLAIM-2", CLAIM)
    for _ in range(2):
        plane.fire("CLAIM-2", "rejected")
        plane.fire("CLAIM-2", "resubmitted")
    plane.reset_counts("CLAIM-2", ["rejected"])
    plane.fire("CLAIM-2", "rejected")
    assert state_of(plane, "CLAIM-2") == ("revising", "active")
    assert kinds(plane, "CLAIM-2").count("counts_reset") == 1


def test_only_finance_may_fire_paid(plane: ControlPlane) -> None:
    plane.start("CLAIM-1", CLAIM)
    plane.fire("CLAIM-1", "approved", caller="manager")

    for caller in ("manager", "erin", None):
        with pytest.raises(Forbidden):
            plane.fire("CLAIM-1", "paid", caller=caller)
    assert state_of(plane, "CLAIM-1") == ("finance_review", "active")  # nothing changed
    assert "paid" not in [e.data.get("event") for e in plane.history("CLAIM-1")]
    plane.fire("CLAIM-1", "paid", caller="finance")
    assert state_of(plane, "CLAIM-1")[1] == "completed"


def test_a_review_that_waits_too_long_sends_a_reminder(plane: ControlPlane, clock: Clock) -> None:
    plane.start("CLAIM-1", CLAIM)
    run_until(plane, waits_for(plane, "CLAIM-1", "a manager"))
    assert not any(text.startswith("reminder:") for text in notes(plane, "CLAIM-1"))

    clock.pass_days(1)  # the reminder is due
    plane.tick()
    run_until(plane, lambda: reminders(plane, "CLAIM-1") == 1)
    assert state_of(plane, "CLAIM-1") == ("manager_review", "active")  # nothing moved

    clock.pass_days(1)  # and another one each day
    plane.tick()
    run_until(plane, lambda: reminders(plane, "CLAIM-1") == 2)


def reminders(plane: ControlPlane, token: str) -> int:
    return sum(text.startswith("reminder:") for text in notes(plane, token))


def timers_for_reminders(plane: ControlPlane, token: str) -> int:
    return sum(e.kind == "timer_set" and e.data["event"] == "remind" for e in plane.history(token))


def test_a_review_that_nobody_decides_goes_back_to_the_employee(
    plane: ControlPlane, clock: Clock
) -> None:
    plane.start("CLAIM-1", CLAIM)
    run_until(plane, waits_for(plane, "CLAIM-1", "a manager"))

    clock.pass_days(7)  # a week: the review times out
    plane.tick()

    assert state_of(plane, "CLAIM-1") == ("revising", "active")  # not closed, and not paid
    assert "timeout" in [e.data.get("event") for e in plane.history("CLAIM-1")]
    plane.fire("CLAIM-1", "resubmitted")  # the employee sends it again
    assert state_of(plane, "CLAIM-1") == ("manager_review", "active")


@pytest.mark.parametrize("moved_to", ["finance_review", "revising"])
def test_a_reminder_of_an_earlier_review_does_nothing(plane: ControlPlane, moved_to: str) -> None:
    plane.start("CLAIM-1", CLAIM)
    run_until(plane, waits_for(plane, "CLAIM-1", "a manager"))
    first_review = plane.get("CLAIM-1").context["review_task"]
    if moved_to == "finance_review":
        plane.fire("CLAIM-1", "approved", caller="manager")
        run_until(plane, waits_for(plane, "CLAIM-1", "finance"))
    else:
        plane.fire("CLAIM-1", "rejected")
        run_until(plane, lambda: plane.get("CLAIM-1").context["review_task"] is None)
    assert state_of(plane, "CLAIM-1")[0] == moved_to
    set_before = timers_for_reminders(plane, "CLAIM-1")

    # The reminder of the manager's review reaches a collector after the claim moved on.
    done_before = kinds(plane, "CLAIM-1").count("task_done")
    plane.fire("CLAIM-1", "remind", {"task": first_review})
    run_until(plane, lambda: kinds(plane, "CLAIM-1").count("task_done") > done_before)

    assert reminders(plane, "CLAIM-1") == 0
    assert timers_for_reminders(plane, "CLAIM-1") == set_before  # no second chain
    assert state_of(plane, "CLAIM-1")[0] == moved_to


def test_a_paused_claim_holds_its_events_until_resumed(plane: ControlPlane) -> None:
    plane.start("CLAIM-1", CLAIM)
    plane.pause("CLAIM-1")

    plane.fire("CLAIM-1", "approved", caller="manager")
    assert state_of(plane, "CLAIM-1") == ("manager_review", "paused")  # held, not applied

    plane.resume("CLAIM-1")
    assert state_of(plane, "CLAIM-1") == ("finance_review", "active")
    assert kinds(plane, "CLAIM-1").index("paused") < kinds(plane, "CLAIM-1").index("resumed")


def test_the_example_serves_from_its_graph_file_with_no_authorizer(tmp_path: Path) -> None:
    """`stateous serve GRAPH`, as the README starts it: no `app.py`, so no authorizer."""
    port = free()
    url = f"http://127.0.0.1:{port}"
    database = tmp_path / "expense-approval.db"
    process = subprocess.Popen(
        [
            *STATEOUS,
            "serve",
            str(GRAPH),
            "--db",
            f"sqlite:///{database.as_posix()}",
            "--listen",
            f"127.0.0.1:{port}",
        ],
        cwd=FLOW,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        wait_for_health(url, process)
        with httpx2.Client(base_url=url, timeout=5) as http:
            health = http.get("/health")
            started = http.post("/tokens", json={"token": "CLAIM-1", "context": CLAIM})
            approved = http.post("/tokens/CLAIM-1/events/approved", json={})
            paid = http.post("/tokens/CLAIM-1/events/paid", json={})  # anyone: no authorizer
            status = http.get("/tokens/CLAIM-1").json()["status"]
        process.terminate()
        _, err = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()

    assert health.json()["workflow"] == "expense-approval"
    assert (started.status_code, approved.status_code, paid.status_code) == (201, 200, 200)
    assert status == "completed"
    assert "Traceback" not in err
    assert not (FLOW / "expense-approval.db").exists()
