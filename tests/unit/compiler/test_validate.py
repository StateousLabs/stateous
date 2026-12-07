"""Whole-graph checks: they run when compiling, and report every problem at once."""

from typing import Any

import pytest
from pydantic import BaseModel, create_model

from stateous import END, START, Workflow
from stateous.compiler.compile import compile_workflow
from stateous.compiler.validate import TOP_ID_ROOM, nested_workflows, validate
from stateous.model.graph_file import structure
from stateous.model.workflow import DefinitionError, State

from ...parallel import Review, parallel_workflow, review


class Ticket(BaseModel):
    repo: str
    brief: str | None = None
    points: int = 0
    priority: str = "low"


def refused(flow: Workflow) -> str:
    with pytest.raises(DefinitionError) as raised:
        validate(flow)
    return str(raised.value)


def test_a_workflow_needs_states() -> None:
    assert "workflow 'empty' has no states" in refused(Workflow("empty"))


def test_a_workflow_needs_a_way_out_of_start() -> None:
    flow = Workflow("loop")
    a = flow.state("a")
    flow.transition(a, END, on=flow.event("done"))

    assert "'loop' has no transition from START" in refused(flow)


def test_a_workflow_needs_a_way_into_end() -> None:
    flow = Workflow("loop")
    a = flow.state("a")
    flow.transition(START, a)
    flow.transition(a, a, on=flow.event("again"))

    assert "'loop' has no transition into END" in refused(flow)


def test_every_state_must_be_reachable_from_start() -> None:
    flow = Workflow("sdlc")
    a, orphan = flow.state("a"), flow.state("orphan")
    flow.transition(START, a)
    flow.transition(a, END, on=flow.event("done"))
    flow.transition(orphan, a, on=flow.event("go"))

    problem = refused(flow)

    assert "state 'orphan' cannot be reached from START" in problem
    assert "'a'" not in problem


def test_the_first_state_declared_is_not_special() -> None:
    flow = Workflow("sdlc")
    flow.state("first")
    second = flow.state("second")
    flow.transition(START, second)
    flow.transition(second, END, on=flow.event("done"))

    assert "'first' cannot be reached from START" in refused(flow)


def test_an_unguarded_transition_next_to_guards_must_say_otherwise() -> None:
    flow = Workflow("sdlc")
    testing, fixing, blocked = flow.state("testing"), flow.state("fixing"), flow.state("blocked")
    failed, passed = flow.event("failed"), flow.event("passed")
    flow.transition(START, testing)
    flow.transition(testing, fixing, on=failed, when="count('failed') < 3")
    flow.transition(testing, blocked, on=failed)
    flow.transition(testing, END, on=passed)
    flow.transition(fixing, testing, on=passed)
    flow.transition(blocked, testing, on=passed)

    assert "mark the unguarded one otherwise=True" in refused(flow)


def test_a_guarded_group_without_a_fallback_compiles() -> None:
    # At run time, an event that no guard matches is refused.
    flow = Workflow("sdlc", context=Ticket)
    testing = flow.state("testing")
    failed = flow.event("failed")
    flow.transition(START, testing)
    flow.transition(testing, testing, on=failed, when="count('failed') < 3")
    flow.transition(testing, END, on=flow.event("passed"))

    validate(flow)


def test_a_guard_may_only_read_context_keys_the_model_has() -> None:
    flow = Workflow("sdlc", context=Ticket)
    start = flow.state("start")
    flow.transition(START, start)
    flow.transition(start, END, on=flow.event("go"), when="ctx['pr_number'] == null")

    assert "reads ctx['pr_number'], which Ticket does not have" in refused(flow)


def test_without_a_context_model_a_guard_may_read_any_key() -> None:
    flow = Workflow("sdlc")
    start = flow.state("start")
    flow.transition(START, start)
    flow.transition(start, END, on=flow.event("go"), when="ctx['anything'] == 1")

    validate(flow)


def test_a_guard_may_only_count_events_that_exist() -> None:
    flow = Workflow("sdlc")
    start = flow.state("start", timeout="1h")
    flow.transition(START, start)
    flow.transition(start, END, on=flow.event("go"), when="count('faild') < 3")
    flow.transition(start, END, on="timeout", when="count('timeout') > 2")

    problem = refused(flow)

    assert "counts 'faild', which is not an event" in problem
    assert "'timeout', which" not in problem


def test_two_models_with_one_name_are_refused() -> None:
    first = create_model("Report", passed=(int, ...))
    second = create_model("Report", failed=(int, ...))
    flow = Workflow("sdlc")
    a = flow.state("a")
    flow.transition(START, a)
    flow.transition(a, END, on=flow.event("passed", payload=first))
    flow.transition(a, END, on=flow.event("failed", payload=second))

    assert "two different models are named 'Report'" in refused(flow)


def test_start_guards_must_be_exclusive() -> None:
    flow = Workflow("sdlc", context=Ticket)
    a, b = flow.state("a"), flow.state("b")
    flow.transition(START, a, when="ctx['points'] > 5")
    flow.transition(START, b, when="ctx['points'] > 3")
    done = flow.event("done")
    flow.transition(a, END, on=done)
    flow.transition(b, END, on=done)

    assert "START: the guards \"ctx['points'] > 5\" and \"ctx['points'] > 3\" can both" in (
        refused(flow)
    )


def test_exclusive_start_guards_compile() -> None:
    flow = Workflow("sdlc", context=Ticket)
    a, b = flow.state("a"), flow.state("b")
    flow.transition(START, a, when="ctx['points'] > 5")
    flow.transition(START, b, when="ctx['points'] <= 5")
    done = flow.event("done")
    flow.transition(a, END, on=done)
    flow.transition(b, END, on=done)

    validate(flow)


def test_a_start_may_have_no_fallback() -> None:
    flow = Workflow("sdlc", context=Ticket)
    urgent = flow.state("urgent")
    flow.transition(START, urgent, when="ctx['priority'] == 'high'")
    flow.transition(urgent, END, on=flow.event("done"))

    validate(flow)  # the caller of `start` is told when no guard holds


def test_all_problems_are_reported_together() -> None:
    flow = Workflow("sdlc")
    flow.state("start")
    flow.state("orphan")

    problem = refused(flow)

    assert problem.startswith("workflow 'sdlc' is not valid:\n  - ")
    assert "cannot be reached" in problem
    assert "no transition from START" in problem
    assert "no transition into END" in problem


# ── child workflows ────────────────────────────────────


def with_child(child: Workflow, *, inputs: tuple[str, ...] = ("repo",)) -> Workflow:
    """`sdlc`, whose one state runs `child` and ends on `joined`."""
    flow = Workflow("sdlc", context=Ticket)
    reviews = flow.state("reviews", parallel=[child], inputs=inputs)
    flow.transition(START, reviews)
    flow.transition(reviews, END, on="joined")
    return flow


def test_the_design_example_is_valid() -> None:
    flow = parallel_workflow()

    validate(flow)

    assert [child.name for child in nested_workflows(flow)] == ["security", "design"]


def test_a_child_workflow_gets_the_same_checks() -> None:
    child = Workflow("review")
    child.state("waiting")

    problem = refused(with_child(child, inputs=()))

    assert "in child workflow 'review': workflow 'review' has no transition from START" in problem


def test_a_child_workflows_start_needs_a_fallback() -> None:
    child = Workflow("review", context=Ticket)
    urgent, calm = child.state("urgent"), child.state("calm")
    child.transition(START, urgent, when="ctx['priority'] == 'high'")
    child.transition(START, calm, when="ctx['priority'] == 'low'")
    done = child.event("done")
    child.transition(urgent, END, on=done)
    child.transition(calm, END, on=done)

    problem = refused(with_child(child))

    assert (
        "in child workflow 'review': START has no fallback: a child workflow is started by "
        "the state that runs it"
    ) in problem


def test_a_child_workflows_start_with_a_fallback_is_valid() -> None:
    child = Workflow("review", context=Ticket)
    urgent, calm = child.state("urgent"), child.state("calm")
    child.transition(START, urgent, when="ctx['priority'] == 'high'")
    child.transition(START, calm, otherwise=True)
    done = child.event("done")
    child.transition(urgent, END, on=done)
    child.transition(calm, END, on=done)

    validate(with_child(child))


def test_guards_in_a_child_workflow_are_checked_too() -> None:
    child = Workflow("review", context=Ticket)
    waiting = child.state("waiting")
    child.transition(START, waiting)
    child.transition(waiting, END, on=child.event("done"), when="ctx['points'] > 5")
    child.transition(waiting, END, on="done", when="ctx['points'] > 3")

    assert "in child workflow 'review': 'done' from 'waiting': the guards" in refused(
        with_child(child)
    )


def test_inputs_must_give_each_required_field_of_a_childs_context() -> None:
    problem = refused(with_child(review("security"), inputs=("repo",)))

    assert (
        "state 'reviews' does not hand on 'branch', which 'security' requires; add it to inputs"
    ) in problem


def test_inputs_must_be_keys_of_the_parents_context() -> None:
    problem = refused(with_child(review("security"), inputs=("repo", "branch", "nothing")))

    assert "state 'reviews' hands on 'branch', which Ticket does not have" in problem
    assert "state 'reviews' hands on 'nothing', which Ticket does not have" in problem


def test_a_workflow_cannot_run_itself_further_down() -> None:
    top, middle = Workflow("top"), Workflow("middle")
    outer = top.state("outer", parallel=[middle])
    top.transition(START, outer)
    top.transition(outer, END, on="joined")
    inner = middle.state("inner", parallel=[top])
    middle.transition(START, inner)
    middle.transition(inner, END, on="joined")

    problem = refused(top)

    assert "state 'inner' of 'middle' runs 'top', which runs 'middle' in turn" in problem


def test_two_different_workflows_with_one_name_are_refused() -> None:
    flow = Workflow("sdlc", context=Review)
    first = flow.state("first", parallel=[review("check")], inputs=("repo", "branch"))
    second = flow.state("second", parallel=[review("check")], inputs=("repo", "branch"))
    flow.transition(START, first)
    flow.transition(first, second, on="joined")
    flow.transition(second, END, on="joined")

    assert "two different workflows are named 'check'" in refused(flow)


def test_one_child_workflow_in_two_states_is_valid() -> None:
    check = review("check")
    flow = Workflow("sdlc", context=Review)
    first = flow.state("first", parallel=[check], inputs=("repo", "branch"))
    second = flow.state("second", parallel=[check], inputs=("repo", "branch"))
    flow.transition(START, first)
    flow.transition(first, second, on="joined")
    flow.transition(second, END, on="joined")

    validate(flow)

    assert nested_workflows(flow) == [check]


def test_a_nesting_that_leaves_too_little_room_for_the_top_id_is_refused() -> None:
    child = Workflow("c" * 40, context=Review)
    waiting = child.state("waiting")
    child.transition(START, waiting)
    child.transition(waiting, END, on=child.event("done"))
    flow = Workflow("sdlc", context=Review)
    long_state = flow.state("s" * 30, parallel=[child], inputs=("repo", "branch"))
    flow.transition(START, long_state)
    flow.transition(long_state, END, on="joined")

    problem = refused(flow)

    # "." + 30 + "." + 3 (the visit) + "." + 40 = 76, more than 128 - 64.
    assert "the child token ids can be 76 characters longer than the top token's id" in problem
    assert f"a top id of {TOP_ID_ROOM} characters" in problem


def test_two_models_with_one_name_in_a_parent_and_a_child_are_refused() -> None:
    other = create_model("Ticket", repo=(str, ...))
    child = Workflow("review", context=other)
    waiting = child.state("waiting")
    child.transition(START, waiting)
    child.transition(waiting, END, on=child.event("done"))

    assert "two different models are named 'Ticket'" in refused(with_child(child))


def test_a_guard_on_joined_may_count_joined() -> None:
    flow = Workflow("sdlc", context=Review)
    reviews = flow.state("reviews", parallel=[review("security")], inputs=("repo", "branch"))
    flow.transition(START, reviews)
    flow.transition(reviews, END, on="joined", when="count('joined') >= 2")
    flow.transition(reviews, reviews, on="joined", otherwise=True)

    validate(flow)


# ── a parallel state's own exits ───────────────────────


def test_a_parallel_state_without_a_transition_on_joined_is_refused() -> None:
    flow = Workflow("sdlc", context=Review)
    reviews = flow.state("reviews", parallel=[review("security")], inputs=("repo", "branch"))
    flow.transition(START, reviews)
    flow.transition(reviews, END, on="timeout")

    assert "parallel state 'reviews' needs a transition on 'joined'" in refused(flow)


def test_a_parallel_state_with_a_transition_on_error_is_refused() -> None:
    flow = Workflow("sdlc", context=Review)
    reviews = flow.state("reviews", parallel=[review("security")], inputs=("repo", "branch"))
    flow.transition(START, reviews)
    flow.transition(reviews, END, on="joined")
    flow.transition(reviews, END, on="error")

    problem = refused(flow)

    assert (
        "parallel state 'reviews' has no task, so 'error' can never fire; "
        "check 'branches' on 'joined'"
    ) in problem


def nested_in_review() -> tuple[Workflow, Workflow, State]:
    """`sdlc`, whose child `review` has its own parallel state `inner`, running
    `security`. Both parent and child pass `repo` and `branch` along."""
    child = Workflow("review", context=Review)
    inner = child.state("inner", parallel=[review("security")], inputs=("repo", "branch"))
    child.transition(START, inner)
    flow = Workflow("sdlc", context=Review)
    reviews = flow.state("reviews", parallel=[child], inputs=("repo", "branch"))
    flow.transition(START, reviews)
    flow.transition(reviews, END, on="joined")
    return flow, child, inner


def test_a_parallel_state_in_a_child_workflow_also_needs_joined() -> None:
    flow, child, inner = nested_in_review()
    child.transition(inner, END, on="timeout")

    problem = refused(flow)

    assert (
        "in child workflow 'review': parallel state 'inner' needs a transition on 'joined'"
    ) in problem


def test_a_parallel_state_in_a_child_workflow_also_refuses_error() -> None:
    flow, child, inner = nested_in_review()
    child.transition(inner, END, on="joined")
    child.transition(inner, END, on="error")

    problem = refused(flow)

    assert (
        "in child workflow 'review': parallel state 'inner' has no task, so 'error' can "
        "never fire; check 'branches' on 'joined'"
    ) in problem


def test_a_start_guard_that_reads_a_missing_key_names_the_start_transition() -> None:
    flow = Workflow("w", context=Ticket)
    a = flow.state("a")
    flow.transition(START, a, when="ctx['nothing'] == 1")
    flow.transition(START, a, otherwise=True)
    flow.transition(a, END, on=flow.event("done"))

    with pytest.raises(DefinitionError) as caught:
        validate(flow)

    assert "transition START --> 'a' reads ctx['nothing'], which Ticket does not have" in str(
        caught.value
    )


def test_a_branch_guard_reads_only_a_field_of_a_childs_context() -> None:
    flow = Workflow("sdlc", context=Review)
    reviews = flow.state("reviews", parallel=[review("security")], inputs=("repo", "branch"))
    flow.transition(START, reviews)
    flow.transition(reviews, END, on="joined", when="branches.all(context.nope == 1)")
    flow.transition(reviews, reviews, on="joined", otherwise=True)

    problem = refused(flow)

    assert "no child workflow of 'reviews' has the context field 'nope'" in problem


def test_a_branch_guard_may_read_a_field_of_a_childs_context() -> None:
    flow = Workflow("sdlc", context=Review)
    reviews = flow.state("reviews", parallel=[review("security")], inputs=("repo", "branch"))
    flow.transition(START, reviews)
    flow.transition(reviews, END, on="joined", when="branches.all(context.repo != null)")
    flow.transition(reviews, reviews, on="joined", otherwise=True)

    validate(flow)


# ── same_holder_of and holder_lost ────────────────────────────────────────


def holder_flow(*, skip: bool = False, lost: bool = True) -> tuple[Workflow, State, State, State]:
    """work -> review (same_holder_of work); with `skip`, triage -> review skips work."""
    flow = Workflow("w")
    triage = flow.state("triage")
    work = flow.state("work")
    review_ = flow.state("review", same_holder_of=work)
    done = flow.event("done")
    flow.transition(START, triage)
    flow.transition(triage, review_ if skip else work, on=done)
    if not skip:
        flow.transition(work, review_, on=done)
    flow.transition(review_, END, on=done)
    if lost:
        flow.transition(review_, work, on=flow.event("redo"))
    return flow, work, review_, triage


def test_same_holder_of_passes_when_every_path_passes_the_named_state() -> None:
    flow, work, review_, _ = holder_flow()
    flow.transition(review_, work, on="holder_lost")

    validate(flow)


def test_same_holder_of_is_refused_when_a_path_skips_the_named_state() -> None:
    flow, work, review_, _ = holder_flow(skip=True)
    flow.transition(review_, work, on="holder_lost")

    assert (
        "state 'review': a path from START reaches it without passing 'work' (same_holder_of): "
        "START -> triage -> review"
    ) in refused(flow)


def test_a_state_with_same_holder_of_needs_a_holder_lost_transition() -> None:
    flow, *_ = holder_flow()

    assert "state 'review': add a transition on 'holder_lost'" in refused(flow)


def test_a_holder_lost_with_only_guards_is_refused_and_one_with_no_guard_is_accepted() -> None:
    flow, work, review_, _ = holder_flow()
    flow.transition(review_, work, on="holder_lost", when="count('holder_lost') < 3")

    assert (
        "state 'review': add a transition on 'holder_lost' with no guard; a guard that "
        "does not hold would leave the token with a holder that is lost"
    ) in refused(flow)

    flow.transition(review_, work, on="holder_lost", otherwise=True)
    validate(flow)


def test_on_silence_wait_with_only_a_guarded_holder_lost_is_refused() -> None:
    flow = Workflow("w")
    work = flow.state("work", on_silence="wait")
    flow.transition(START, work)
    flow.transition(work, END, on=flow.event("done"))
    flow.transition(work, work, on="holder_lost", when="count('holder_lost') < 3")

    assert "state 'work': add a transition on 'holder_lost' with no guard" in refused(flow)


@pytest.mark.parametrize("shape", ["self", "two_states"])
def test_holder_lost_that_can_loop_through_same_holder_of_states_is_refused(shape: str) -> None:
    flow = Workflow("w")
    work = flow.state("work")
    review_ = flow.state("review", same_holder_of=work)
    check = flow.state("check", same_holder_of=work)
    done = flow.event("done")
    flow.transition(START, work)
    flow.transition(work, review_, on=done)
    flow.transition(review_, check, on=done)
    flow.transition(check, END, on=done)
    flow.transition(work, work, on="holder_lost")
    if shape == "self":
        flow.transition(review_, review_, on="holder_lost")
        flow.transition(check, work, on="holder_lost")
        expected = "review -> review"
    else:
        flow.transition(review_, check, on="holder_lost")
        flow.transition(check, review_, on="holder_lost")
        expected = "review -> check -> review"

    problems = [line.strip() for line in refused(flow).splitlines() if "can loop back" in line]
    assert problems == [
        f"- state 'review': its holder_lost transitions can loop back through "
        f"same_holder_of states: {expected}"
    ]


def test_holder_lost_through_a_state_without_same_holder_of_is_not_a_loop() -> None:
    flow, work, review_, _ = holder_flow()
    flow.transition(review_, work, on="holder_lost")
    flow.transition(work, work, on="holder_lost")

    validate(flow)


def test_guards_may_count_the_new_own_events() -> None:
    from stateous.compiler.compile import compile_workflow

    flow = Workflow("w")
    work = flow.state("work")
    done = flow.event("done")
    flow.transition(START, work)
    flow.transition(work, END, on=done, when="count('holder_lost') < 1")
    flow.transition(work, END, on=done, otherwise=True)

    validate(flow)
    document = compile_workflow(flow)
    guards = [t.get("when") for t in document["transitions"]]
    assert "count('holder_lost') < 1" in guards


def test_on_silence_wait_needs_a_holder_lost_transition() -> None:
    flow = Workflow("w")
    work = flow.state("work", on_silence="wait")
    flow.transition(START, work)
    flow.transition(work, END, on=flow.event("done"))

    assert "state 'work': add a transition on 'holder_lost'" in refused(flow)

    flow.transition(work, work, on="holder_lost")
    validate(flow)


# ── run_limit ─────────────────────────────────────────────────────────────


def test_run_limit_without_a_transition_is_refused() -> None:
    flow = Workflow("w")
    work = flow.state("work", run_limit="60m")
    flow.transition(START, work)
    flow.transition(work, END, on=flow.event("done"))

    assert "state 'work': handle 'run_limit' with a transition or a collector" in refused(flow)

    flow.transition(work, END, on="run_limit")
    validate(flow)


def test_run_limit_on_a_parallel_state_is_refused() -> None:
    child = Workflow("child")
    step = child.state("step")
    child.transition(START, step)
    child.transition(step, END, on=child.event("done"))
    flow = Workflow("w")
    with pytest.raises(DefinitionError, match="run_limit is for a state with a routine"):
        flow.state("fan", parallel=[child], run_limit="1h")


def test_run_limit_must_be_a_duration() -> None:
    with pytest.raises(DefinitionError, match="state 'work': run_limit"):
        Workflow("w").state("work", run_limit="soon")


def test_run_limit_is_operational() -> None:
    def graph(limit: str | None) -> dict[str, Any]:
        flow = Workflow("w")
        work = flow.state("work", run_limit=limit)
        flow.transition(START, work)
        flow.transition(work, END, on=flow.event("done"))
        flow.transition(work, END, on="run_limit")
        return compile_workflow(flow)

    short, long, none = graph("10m"), graph("2h"), graph(None)
    assert short != long
    assert structure(short) == structure(long) == structure(none)


def test_quiet_after_is_operational() -> None:
    def graph(quiet_after: str | None) -> dict[str, Any]:
        flow = Workflow("w")
        work = flow.state("work", quiet_after=quiet_after)
        flow.transition(START, work)
        flow.transition(work, END, on=flow.event("done"))
        return compile_workflow(flow)

    short, long, none = graph("5m"), graph("2h"), graph(None)
    assert short != long
    assert structure(short) == structure(long) == structure(none)


def test_quiet_after_must_be_a_duration() -> None:
    with pytest.raises(DefinitionError, match="state 'work': quiet_after"):
        Workflow("w").state("work", quiet_after="soon")


def test_a_run_limit_state_is_handled_by_a_collector_too() -> None:
    flow = Workflow("w")
    work = flow.state("work", run_limit="60m")
    flow.transition(START, work)
    flow.transition(work, END, on=flow.event("done"))
    assert "handle 'run_limit' with a transition or a collector" in refused(flow)

    flow.collect("run_limit", retries=1)

    validate(flow)
    document = compile_workflow(flow)
    assert document["collect"] == {"run_limit": {"retries": 1}}


def test_a_collected_event_compiles_with_its_options() -> None:
    flow = Workflow("w")
    work = flow.state("work")
    flow.transition(START, work)
    flow.transition(work, END, on=flow.event("done"))
    flow.event("noted", collect=True, retries=2)
    flow.event("plain")

    document = compile_workflow(flow)

    assert document["events"]["noted"] == {"collect": True, "retries": 2}
    assert document["events"]["plain"] == {}
    assert "collect" not in document


# ── locks ─────────────────────────────────────────────────────────────────


def lane_flow(key: str, context: type[BaseModel] | None = Ticket) -> Workflow:
    """merging and ci hold the lock `lane` with `key`."""
    flow = Workflow("w", context=context)
    lane = flow.lock("lane", key=key)
    merging = flow.state("merging", holds=lane)
    ci = flow.state("ci", holds=lane)
    flow.transition(START, merging)
    flow.transition(merging, ci, on=flow.event("merged"))
    flow.transition(ci, END, on=flow.event("green"))
    return flow


def test_a_lock_key_names_a_string_context_field_and_a_literal_label() -> None:
    document = compile_workflow(lane_flow("{labels.sprint}:{ctx.repo}"))

    assert document["locks"] == {"lane": {"key": "{labels.sprint}:{ctx.repo}"}}
    assert document["states"]["merging"]["holds"] == "lane"
    assert document["states"]["ci"]["holds"] == "lane"
    assert "holds" not in compile_workflow(sdlc_like())["states"]["coding"]

    assert "lock 'lane': ctx.nope is not a field of Ticket" in refused(lane_flow("{ctx.nope}"))
    assert "lock 'lane': ctx.points is not a string field of Ticket" in refused(
        lane_flow("{ctx.points}")
    )
    assert "lock 'lane': ctx.brief is not a string field of Ticket" in refused(
        lane_flow("{ctx.brief}")
    )
    assert "lock 'lane' reads ctx.repo, but the workflow has no context model" in refused(
        lane_flow("{ctx.repo}", context=None)
    )
    validate(lane_flow("{labels.sprint}", context=None))


def sdlc_like() -> Workflow:
    flow = Workflow("w", context=Ticket)
    coding = flow.state("coding")
    flow.transition(START, coding)
    flow.transition(coding, END, on=flow.event("done"))
    return flow


def test_a_lock_key_template_is_checked_when_declared() -> None:
    flow = Workflow("w")
    with pytest.raises(DefinitionError, match="lock 'lane': the key"):
        flow.lock("lane", key="{repo}")
    with pytest.raises(DefinitionError, match="lock name 'Lane' is not valid"):
        flow.lock("Lane", key="x")
    flow.lock("lane", key="x")
    with pytest.raises(DefinitionError, match="lock 'lane' is already declared"):
        flow.lock("lane", key="y")


def test_holds_names_a_lock_of_this_workflow_and_not_a_parallel_state() -> None:
    other = Workflow("other")
    elsewhere = other.lock("lane", key="x")
    flow = Workflow("w")
    with pytest.raises(DefinitionError, match="holds must name a lock of 'w'"):
        flow.state("merging", holds=elsewhere)
    lane = flow.lock("lane", key="x")
    child = Workflow("child")
    step = child.state("step")
    child.transition(START, step)
    child.transition(step, END, on=child.event("done"))
    with pytest.raises(DefinitionError, match="holds is for a state with a routine"):
        flow.state("fan", parallel=[child], holds=lane)


def test_one_lock_name_has_one_key_across_the_document() -> None:
    child = Workflow("child", context=Ticket)
    step = child.state("step", holds=child.lock("lane", key="{ctx.priority}"))
    child.transition(START, step)
    child.transition(step, END, on=child.event("done"))
    flow = Workflow("w", context=Ticket)
    fan = flow.state("fan", parallel=[child], inputs=["repo"], holds=None)
    work = flow.state("work", holds=flow.lock("lane", key="{ctx.repo}"))
    flow.transition(START, work)
    flow.transition(work, fan, on=flow.event("go"))
    flow.transition(fan, END, on="joined")

    assert (
        "lock 'lane' has the key '{ctx.repo}' in 'w' and '{ctx.priority}' in 'child'; "
        "one lock name has one key" in refused(flow)
    )


def test_a_lock_key_and_holds_of_the_wrong_type_are_refused() -> None:
    flow = Workflow("w")
    with pytest.raises(DefinitionError, match="the key is a template string"):
        flow.lock("lane", key=3)  # pyright: ignore[reportArgumentType]
    with pytest.raises(DefinitionError, match="holds must name a lock of 'w'"):
        flow.state("merging", holds="lane")  # pyright: ignore[reportArgumentType]
