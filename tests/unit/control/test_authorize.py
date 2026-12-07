"""The authorizer: one developer function decides who may do what, by labels."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from stateous import ControlPlane, ControlPlaneError, Forbidden, Target
from stateous.control.access import Action
from stateous.model.wire import Outcome

from .support import TICKET, sdlc, sqlite_url
from .test_collector import document as collector_document
from .test_release import DONE
from .test_release import document as release_document

U1 = {"user": "u1"}
U2 = {"user": "u2"}


def only_own(caller: object, action: Action, labels: Mapping[str, str]) -> bool:
    """A caller may act only on its own user's tokens; the caller is the user's id.
    A caller of None (the service itself) may do all."""
    return caller is None or labels.get("user") == caller


@pytest.fixture
def plane(tmp_path: Path) -> Iterator[ControlPlane]:
    url = sqlite_url(tmp_path / "a.db")
    with ControlPlane(sdlc(), database=url, migrate=True, authorize=only_own) as plane:
        yield plane


def test_no_authorizer_allows_everything(tmp_path: Path) -> None:
    with ControlPlane(sdlc(), database=sqlite_url(tmp_path / "n.db"), migrate=True) as plane:
        plane.start("T-1", TICKET, labels=U1, caller="u2")
        assert plane.get("T-1", caller="anyone").labels == U1


def test_start_is_checked_with_its_labels(plane: ControlPlane) -> None:
    plane.start("T-1", TICKET, labels=U1, caller="u1")

    with pytest.raises(Forbidden) as refused:
        plane.start("T-2", TICKET, labels=U1, caller="u2")

    assert refused.value.code == "forbidden"


def test_starting_a_token_of_another_tenant_again_is_forbidden(plane: ControlPlane) -> None:
    plane.start("T-1", TICKET, labels=U1, caller="u1")

    with pytest.raises(Forbidden):
        plane.start("T-1", TICKET, labels=U2, caller="u2")


def test_a_claim_with_labels_the_caller_may_not_use_is_forbidden(plane: ControlPlane) -> None:
    plane.start("T-1", TICKET, labels=U1)

    with pytest.raises(Forbidden):
        plane.claim("box-2", ["coding"], labels=U1, caller="u2")

    assert plane.claim("box-1", ["coding"], labels=U1, caller="u1") is not None


def test_a_report_is_checked_with_the_tasks_labels(plane: ControlPlane) -> None:
    plane.start("T-1", TICKET, labels=U1)
    grant = plane.claim("box-1", ["coding"], labels=U1, caller="u1")
    assert grant is not None
    outcome = Outcome(kind="event", event="stuck")

    with pytest.raises(Forbidden):
        plane.report(grant.task, outcome, supervisor="box-1", caller="u2")
    with pytest.raises(Forbidden):
        plane.note(grant.task, "x", caller="u2", supervisor="box-1")
    with pytest.raises(Forbidden):
        plane.set_memory(grant.task, "k", "v", caller="u2", supervisor="box-1")

    plane.report(grant.task, outcome, supervisor="box-1", caller="u1")
    assert plane.get("T-1").status == "completed"


def test_an_unknown_task_is_still_not_found(plane: ControlPlane) -> None:
    from stateous import TaskNotFound

    with pytest.raises(TaskNotFound):
        plane.note(999, "x", caller="u2", supervisor="box-1")


def test_a_refused_heartbeat_task_is_lost_and_not_renewed(plane: ControlPlane) -> None:
    plane.start("T-1", TICKET, labels=U1)
    plane.start("T-2", TICKET, labels=U2)
    first = plane.claim("box", ["coding"], labels=U1)
    second = plane.claim("box", ["coding"], labels=U2)
    assert first is not None and second is not None

    lost = plane.heartbeat("box", [first.task, second.task], caller="u1")

    assert lost == [second.task]


def test_a_list_skips_refused_tokens_and_still_fills_the_limit(plane: ControlPlane) -> None:
    for n in range(10):
        plane.start(f"T-{n}", TICKET, labels=U1 if n % 2 else U2)

    found = plane.tokens(limit=3, caller="u2")

    assert len(found) == 3
    assert all(token.labels == U2 for token in found)


def test_reads_and_steering_are_checked_with_the_tokens_labels(plane: ControlPlane) -> None:
    plane.start("T-1", TICKET, labels=U1)

    for call in (
        lambda: plane.get("T-1", caller="u2"),
        lambda: plane.history("T-1", caller="u2"),
        lambda: plane.pause("T-1", caller="u2"),
        lambda: plane.resume("T-1", caller="u2"),
        lambda: plane.cancel("T-1", caller="u2"),
        lambda: plane.fire("T-1", "stuck", None, caller="u2"),
    ):
        with pytest.raises(Forbidden):
            call()

    assert plane.get("T-1", caller="u1").status == "active"


def test_the_authorizer_gets_each_action_by_name(tmp_path: Path) -> None:
    seen: list[tuple[object, str]] = []

    def record(caller: object, action: Action, labels: Mapping[str, str]) -> bool:
        seen.append((caller, action))
        return True

    url = sqlite_url(tmp_path / "r.db")
    with ControlPlane(sdlc(), database=url, migrate=True, authorize=record) as plane:
        plane.start("T-1", TICKET, caller="c")
        plane.get("T-1", caller="c")
        grant = plane.claim("box", ["coding"], caller="c")
        assert grant is not None
        plane.heartbeat("box", [grant.task], caller="c")

    assert [action for _, action in seen] == ["start", "read", "claim", "heartbeat"]
    assert {caller for caller, _ in seen} == {"c"}


def test_a_list_reads_pages_until_the_limit_is_full(
    plane: ControlPlane, monkeypatch: pytest.MonkeyPatch
) -> None:
    from stateous.control import plane as plane_module

    monkeypatch.setattr(plane_module, "LIST_PAGE", 4)
    for n in range(3):
        plane.start(f"MINE-{n}", TICKET, labels=U2)
    for n in range(10):  # moved later: they come first in the list
        plane.start(f"THEIRS-{n}", TICKET, labels=U1)

    found = plane.tokens(limit=3, caller="u2")

    assert sorted(token.token for token in found) == ["MINE-0", "MINE-1", "MINE-2"]


def test_a_list_limit_out_of_range_is_refused_with_an_authorizer(plane: ControlPlane) -> None:
    from stateous import InvalidArgument

    with pytest.raises(InvalidArgument):
        plane.tokens(limit=5000, caller="u2")


def test_a_purge_is_checked_with_the_tokens_labels(plane: ControlPlane) -> None:
    plane.start("T-1", TICKET, labels=U1)
    plane.cancel("T-1")

    with pytest.raises(Forbidden):
        plane.purge("T-1", caller="u2")

    assert plane.get("T-1").status == "cancelled"
    assert plane.purge("T-1", caller="u1").purged == 1


def test_a_purge_of_an_unknown_token_needs_no_labels(plane: ControlPlane) -> None:
    assert plane.purge("NOPE", caller="u2").purged == 0


def test_the_authorizer_gets_purge_by_name(tmp_path: Path) -> None:
    seen: list[str] = []

    def record(caller: object, action: Action, labels: Mapping[str, str]) -> bool:
        seen.append(action)
        return True

    url = sqlite_url(tmp_path / "p.db")
    with ControlPlane(sdlc(), database=url, migrate=True, authorize=record) as plane:
        plane.start("T-1", TICKET, caller="c")
        plane.cancel("T-1", caller="c")
        plane.purge("T-1", caller="c")

    assert seen == ["start", "cancel", "purge"]


# ── the target (0.7, 6b) ────────────────────────────────────────────────────

HOLDER = "dev-box-1"


def device_holder(caller: object, supervisor: str) -> str:
    """The holder is the caller's device when there is one, else a name from the supervisor."""
    return caller if isinstance(caller, str) else f"dev-{supervisor}"


class Recorder:
    """A 4-parameter authorizer that allows all and keeps what it was given."""

    def __init__(self) -> None:
        self.seen: list[tuple[object, Action, dict[str, str], Target]] = []

    def __call__(
        self, caller: object, action: Action, labels: Mapping[str, str], target: Target
    ) -> bool:
        self.seen.append((caller, action, dict(labels), target))
        return True

    def last(self, action: Action) -> Target:
        return [target for _, found, _, target in self.seen if found == action][-1]


def work_plane(tmp_path: Path, authorize: Recorder) -> ControlPlane:
    """A plane on the release workflow, with T-1 in `work` and its task claimed by box-1."""
    plane = ControlPlane(
        release_document(),
        database=sqlite_url(tmp_path / "t.db"),
        migrate=True,
        authorize=authorize,
        holder_of=device_holder,
    )
    plane.start("T-1", {}, labels=U1)
    assert plane.claim("box-1", ["work"], labels=U1) is not None
    return plane


def at_work(**more: Any) -> Target:
    """The target of a token in `work`, whose task `dev-box-1` holds."""
    return Target(token="T-1", state="work", holder=HOLDER, **more)


def at_task() -> Target:
    return at_work(caller_holder=HOLDER)


def test_a_three_parameter_authorizer_works_as_in_06(plane: ControlPlane) -> None:
    plane.start("T-1", TICKET, labels=U1, caller="u1")

    assert plane.get("T-1", caller="u1").labels == U1
    with pytest.raises(Forbidden):
        plane.get("T-1", caller="u2")


def two(caller: object, action: Action) -> bool:
    return True


def five(
    caller: object, action: Action, labels: Mapping[str, str], target: Target, more: int
) -> bool:
    return True


def many(*args: object) -> bool:
    return True


def keyword(caller: object, action: Action, labels: Mapping[str, str], *, key: str) -> bool:
    return True


class Unreadable:
    __signature__ = "not a signature"

    def __call__(self, caller: object, action: Action, labels: Mapping[str, str]) -> bool:
        return True


@pytest.mark.parametrize("make", [two, five, many, keyword])
def test_an_authorizer_with_another_arity_raises_type_error(tmp_path: Path, make: Any) -> None:
    with pytest.raises(TypeError, match="3 or 4 parameters"):
        ControlPlane(sdlc(), database=sqlite_url(tmp_path / "x.db"), migrate=True, authorize=make)


def test_an_authorizer_whose_parameters_cannot_be_read_raises_type_error(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="cannot read the parameters of authorize"):
        ControlPlane(
            sdlc(), database=sqlite_url(tmp_path / "u.db"), migrate=True, authorize=Unreadable()
        )


def test_a_four_parameter_authorizer_may_have_defaults(tmp_path: Path) -> None:
    seen: list[Target | None] = []

    def with_defaults(
        caller: object,
        action: Action,
        labels: Mapping[str, str],
        target: Target | None = None,
        *,
        note: str = "x",
    ) -> bool:
        seen.append(target)
        return True

    with ControlPlane(
        sdlc(), database=sqlite_url(tmp_path / "w.db"), migrate=True, authorize=with_defaults
    ) as plane:
        plane.start("T-1", TICKET)

    assert seen[0] == Target(token="T-1")


def test_a_generated_start_id_is_not_in_the_target(tmp_path: Path) -> None:
    rec = Recorder()
    with ControlPlane(
        sdlc(), database=sqlite_url(tmp_path / "g.db"), migrate=True, authorize=rec
    ) as plane:
        plane.start(None, TICKET)

    assert rec.last("start") == Target()


def test_a_collector_task_has_its_own_holder(tmp_path: Path) -> None:
    rec = Recorder()
    with ControlPlane(
        collector_document(), database=sqlite_url(tmp_path / "h.db"), migrate=True, authorize=rec
    ) as plane:
        plane.start("T-1", {})
        assert plane.claim("h1", ["work"]) is not None
        plane.fire("T-1", "answer_noted", {"n": 1})
        grant = plane.claim("h2", ["@event:answer_noted"])
        assert grant is not None

        plane.heartbeat("h2", [grant.task])
        assert rec.last("heartbeat").holder == "h2"
        plane.note(grant.task, "x", supervisor="h2")
        assert rec.last("note").holder == "h2"
        with pytest.raises(ControlPlaneError):  # a collector task has no memory
            plane.set_memory(grant.task, "k", "v", supervisor="h2")
        assert rec.last("memory").holder == "h2"
        plane.report(grant.task, Outcome(kind="done"), supervisor="h2")
        assert rec.last("report").holder == "h2"
        assert rec.last("report").state == "@event:answer_noted"
        assert plane.get("T-1").holder == "h1"


@pytest.mark.parametrize(
    "action",
    [
        "claim", "heartbeat", "report", "note", "memory", "start", "fire", "pause", "resume",
        "cancel", "purge", "read", "release", "reset_counts",
    ],
)  # fmt: skip
def test_the_target_has_every_field_of_its_action(tmp_path: Path, action: Action) -> None:
    rec = Recorder()
    plane = work_plane(tmp_path, rec)
    task = plane.holder(HOLDER).tasks[0].task
    calls: dict[str, tuple[Callable[[], object], Target]] = {
        "claim": (
            lambda: plane.claim("box-2", ["solo", "review"]),
            Target(states=("solo", "review"), caller_holder="dev-box-2"),
        ),
        "heartbeat": (lambda: plane.heartbeat("box-1", [task]), at_task()),
        "note": (lambda: plane.note(task, "x", supervisor="box-1"), at_task()),
        "memory": (lambda: plane.set_memory(task, "k", "v", supervisor="box-1"), at_task()),
        "start": (lambda: plane.start("T-2", {}, labels=U1), Target(token="T-2")),
        "fire": (lambda: plane.fire("T-1", "skip"), at_work(event="skip")),
        "pause": (lambda: plane.pause("T-1"), at_work()),
        "resume": (lambda: (plane.pause("T-1"), plane.resume("T-1")), at_work()),
        "read": (lambda: plane.get("T-1"), at_work()),
        "release": (lambda: plane.release_holder("T-1"), at_work()),
        "reset_counts": (
            lambda: plane.reset_counts("T-1", ["done", "skip"]),
            at_work(events=("done", "skip")),
        ),
        "report": (lambda: plane.report(task, DONE, supervisor="box-1"), at_task()),
        "cancel": (lambda: plane.cancel("T-1"), at_work()),
        "purge": (
            lambda: (plane.cancel("T-1"), plane.purge("T-1")),
            Target(token="T-1"),
        ),
    }
    call, expected = calls[action]

    call()

    assert rec.last(action) == expected
    plane.close()


def test_a_list_read_names_the_token_but_not_its_state(tmp_path: Path) -> None:
    rec = Recorder()
    plane = work_plane(tmp_path, rec)

    plane.tokens()

    assert rec.last("read") == Target(token="T-1", holder=HOLDER)
    plane.close()


def test_holder_and_lock_reads_have_an_empty_target(tmp_path: Path) -> None:
    rec = Recorder()
    plane = work_plane(tmp_path, rec)

    plane.holder(HOLDER)

    assert rec.last("read") == Target()
    plane.close()


def test_release_all_gives_each_token_its_target(tmp_path: Path) -> None:
    rec = Recorder()
    plane = work_plane(tmp_path, rec)

    plane.release_all(HOLDER)

    assert rec.last("release") == at_work()
    plane.close()


def test_a_collector_task_has_the_event_claim_as_its_state(tmp_path: Path) -> None:
    rec = Recorder()
    plane = ControlPlane(
        collector_document(),
        database=sqlite_url(tmp_path / "c.db"),
        migrate=True,
        authorize=rec,
        holder_of=device_holder,
    )
    plane.start("T-1", {})
    plane.fire("T-1", "answer_noted", {"n": 1})
    grant = plane.claim("box-1", ["@event:answer_noted"])
    assert grant is not None
    assert rec.last("claim") == Target(states=("@event:answer_noted",), caller_holder=HOLDER)

    plane.note(grant.task, "x", supervisor="box-1")

    assert rec.last("note").state == "@event:answer_noted"
    assert rec.last("note").token == "T-1"
    plane.close()


def test_a_release_is_refused_for_a_caller_whose_device_is_not_the_holder(tmp_path: Path) -> None:
    def own_device(
        caller: object, action: Action, labels: Mapping[str, str], target: Target
    ) -> bool:
        return action != "release" or caller == target.holder

    plane = ControlPlane(
        release_document(),
        database=sqlite_url(tmp_path / "d.db"),
        migrate=True,
        authorize=own_device,
        holder_of=device_holder,
    )
    plane.start("T-1", {})
    assert plane.claim("box", ["work"], caller="laptop") is not None

    with pytest.raises(Forbidden):
        plane.release_holder("T-1", caller="phone")
    with pytest.raises(Forbidden):  # the one check, first: nothing is written
        plane.release_all("laptop", caller="phone")
    plane.release_holder("T-1", caller="laptop")

    assert plane.get("T-1").state == "work"
    plane.close()


def test_the_claim_authorizer_runs_once_before_a_task_is_chosen(tmp_path: Path) -> None:
    rec = Recorder()
    plane = work_plane(tmp_path, rec)
    plane.start("T-2", {}, labels=U1)
    plane.start("T-3", {}, labels=U1)
    rec.seen.clear()

    assert plane.claim("box-2", ["work"]) is not None

    assert [action for _, action, _, _ in rec.seen] == ["claim"]
    plane.close()
