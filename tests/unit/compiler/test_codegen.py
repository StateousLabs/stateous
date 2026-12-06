"""The graph document -> contract.py and a stub per state."""

import importlib.util
import json
import subprocess
import sys
from collections.abc import Iterator
from enum import Enum
from pathlib import Path
from types import ModuleType
from typing import Any, Literal

import pytest
from pydantic import BaseModel, Field

from stateous import END, START, OutcomeError, StateRef, Workflow
from stateous.compiler.codegen import (
    CodegenError,
    collector_names,
    generate_collector_stub,
    generate_contract,
    generate_stub,
    routine_states,
)
from stateous.compiler.compile import compile_workflow
from stateous.model.contract import collector_of, implementation_of
from stateous.model.graph_file import checksum

from ...parallel import parallel_document

STUB_HINT = (
    '    # Read and write the context: ctx["key"], ctx["key"] = value.\n'
    "    # Then return the event that names your decision, e.g. events.<event>(...).\n"
)
"""The two comment lines above the `raise` of each stub routine."""

EXPECTED = """\
# GENERATED from the `sdlc` workflow — do not edit.
# <checksum>
from __future__ import annotations

from pydantic import BaseModel

from stateous import Context, Occurrence, StateRef

__workflow__ = "sdlc"
__checksum__ = "<checksum>"


class Tests(BaseModel):
    passed: int
    failed: int


class Ticket(BaseModel):
    repo: str


TicketContext = Context[Ticket]


class events:
    class done(Occurrence[None]):
        name = "done"

    class stuck(Occurrence[None]):
        name = "stuck"

    class passed(Occurrence[Tests]):
        name = "passed"

    class failed(Occurrence[Tests]):
        name = "failed"


class states:
    coding = StateRef("coding", emits=(events.done, events.stuck))
    testing = StateRef("testing", emits=(events.passed, events.failed))
"""


@pytest.fixture(autouse=True)
def forget_generated_modules() -> Iterator[None]:
    yield
    for name in ("contract", "stub"):
        sys.modules.pop(name, None)


def load(tmp_path: Path, name: str, source: str) -> ModuleType:
    """Write `source` as `<name>.py` and import it as `name`."""
    path = tmp_path / f"{name}.py"
    path.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def ruff_formatted(path: Path) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, "-m", "ruff", "format", "--isolated", "--line-length", "100"]
    return subprocess.run(
        [*command, "--check", str(path)], capture_output=True, text=True, check=False
    )


def pyright_errors(folder: Path) -> list[str]:
    """Strict pyright on the files in `folder`: one `file:line: message` per error."""
    config = {"typeCheckingMode": "strict", "pythonVersion": "3.12"}
    (folder / "pyrightconfig.json").write_text(json.dumps(config), encoding="utf-8")
    command = [sys.executable, "-m", "pyright", "--outputjson", "--pythonpath", sys.executable]
    result = subprocess.run(
        [*command, "--project", str(folder)],
        capture_output=True,
        text=True,
        check=False,
        cwd=folder,
    )
    report: dict[str, Any] = json.loads(result.stdout)
    return [
        f"{Path(d['file']).name}:{d['range']['start']['line'] + 1}: {d['message']}"
        for d in report["generalDiagnostics"]
        if d["severity"] == "error"
    ]


# ── contract.py ───────────────────────────────────────────────────────────


def test_the_designs_example_gives_the_contracts_file(sdlc_document: dict[str, Any]) -> None:
    source = generate_contract(sdlc_document)

    assert source == EXPECTED.replace("<checksum>", checksum(sdlc_document))


def test_the_file_is_formatted_as_ruff_formats_it(
    tmp_path: Path, sdlc_document: dict[str, Any]
) -> None:
    path = tmp_path / "contract.py"
    path.write_text(generate_contract(sdlc_document), encoding="utf-8")

    result = ruff_formatted(path)

    assert result.returncode == 0, result.stdout + result.stderr


def test_the_contract_imports_and_works(tmp_path: Path, sdlc_document: dict[str, Any]) -> None:
    contract = load(tmp_path, "contract", generate_contract(sdlc_document))

    assert contract.__workflow__ == "sdlc"
    assert contract.__checksum__ == checksum(sdlc_document)
    assert contract.TicketContext.__args__ == (contract.Ticket,)
    report = contract.Tests(passed=3, failed=0)
    happened: Any = contract.events.passed(report)
    assert (happened.name, happened.payload) == ("passed", report)
    coding: StateRef[Any] = contract.states.coding
    assert coding.name == "coding"
    assert coding.emits == (contract.events.done, contract.events.stuck)
    answer = {"event": "failed", "payload": {"passed": 1, "failed": 2}}
    assert type(contract.states.testing.outcome(answer)) is contract.events.failed


CODING = """\
from typing import Any

from stateous import on_state

from contract import TicketContext, events, states


@on_state(states.coding)
async def code(ctx: TicketContext) -> events.done | events.stuck:
    answer: Any = {"event": "done"}
    return states.coding.outcome(answer)
"""

WRONG = """\
from typing import Any

from stateous import on_state

from contract import TicketContext, events, states


@on_state(states.testing)
async def test(ctx: TicketContext) -> events.passed:
    answer: Any = {"event": "passed", "payload": {"passed": 1, "failed": 0}}
    return states.testing.outcome(answer)
"""


def test_strict_pyright_checks_what_a_routine_returns(
    tmp_path: Path, sdlc_document: dict[str, Any]
) -> None:
    (tmp_path / "contract.py").write_text(generate_contract(sdlc_document), encoding="utf-8")
    (tmp_path / "coding.py").write_text(CODING, encoding="utf-8")
    (tmp_path / "wrong.py").write_text(WRONG, encoding="utf-8")

    errors = pyright_errors(tmp_path)

    # The contract and the example's routine are clean. A routine typed
    # `-> events.passed` cannot return what `testing` may emit, `passed | failed`.
    assert len(errors) == 1, errors
    assert errors[0].startswith("wrong.py:11: ")
    assert "failed" in errors[0]

    # A list of an Enum made by `default_factory` is typed too.
    shelf = tmp_path / "shelf"
    shelf.mkdir()
    (shelf / "contract.py").write_text(generate_contract(shelf_document()), encoding="utf-8")

    assert pyright_errors(shelf) == []


class Ticket(BaseModel):
    repo: str
    pr_number: int | None = None
    labels: list[str] = []
    meta: dict[str, Any] = {}


class Notes(BaseModel):
    verdict: Literal["approve", "reject"]


class Empty(BaseModel):
    pass


def odd_workflow() -> Workflow:
    flow = Workflow("review", context=Ticket)
    waiting = flow.state("awaiting-review")
    closing = flow.state("closing", timeout="1h")
    flow.transition(START, waiting)
    flow.transition(waiting, closing, on=flow.event("lgtm", payload=Notes))
    flow.transition(waiting, waiting, on=flow.event("changes-requested", payload=Empty))
    flow.transition(closing, END, on="timeout")
    return flow


def test_types_are_rebuilt_from_the_schemas(tmp_path: Path) -> None:
    source = generate_contract(compile_workflow(odd_workflow()))
    contract = load(tmp_path, "contract", source)

    assert "from typing import Any, Literal" in source
    ticket = contract.Ticket(repo="acme/api")
    assert (ticket.pr_number, ticket.labels, ticket.meta) == (None, [], {})
    assert contract.Notes(verdict="approve").verdict == "approve"
    with pytest.raises(ValueError, match="verdict"):
        contract.Notes(verdict="maybe")
    assert contract.Empty().model_dump() == {}


def test_names_that_are_not_python_names_keep_their_real_names(tmp_path: Path) -> None:
    contract = load(tmp_path, "contract", generate_contract(compile_workflow(odd_workflow())))

    assert contract.states.awaiting_review.name == "awaiting-review"
    assert contract.events.changes_requested.name == "changes-requested"
    assert contract.states.closing.emits == ()


def test_a_state_with_no_events_is_typed_never(tmp_path: Path) -> None:
    source = generate_contract(compile_workflow(odd_workflow()))
    contract = load(tmp_path, "contract", source)

    assert "from typing import Any, Literal, Never\n" in source
    assert '    closing = StateRef[Never]("closing", emits=())\n' in source
    assert "    awaiting_review = StateRef(" in source
    with pytest.raises(OutcomeError, match="'closing' may emit no event"):
        contract.states.closing.outcome({"event": "lgtm"})


def test_without_a_context_model_there_is_no_alias_and_no_unused_import(tmp_path: Path) -> None:
    flow = Workflow("plain")
    a = flow.state("a")
    flow.transition(START, a)
    flow.transition(a, END, on=flow.event("done"))

    source = generate_contract(compile_workflow(flow))
    contract = load(tmp_path, "contract", source)

    assert "from stateous import Occurrence, StateRef\n" in source
    assert "pydantic" not in source
    assert "Context" not in source
    assert contract.states.a.emits == (contract.events.done,)


class Sev(Enum):
    HIGH = "high"
    LOW = "low"


class Alarm(BaseModel):
    sev: Sev
    level: Literal[1, 2] | None = None


def alarm_document() -> dict[str, Any]:
    flow = Workflow("alarms")
    triage = flow.state("triage")
    flow.transition(START, triage)
    flow.transition(triage, END, on=flow.event("raised", payload=Alarm))
    return compile_workflow(flow)


class Shelf(BaseModel):
    sevs: list[Sev] = Field(default_factory=list[Sev])
    levels: dict[str, Sev] = Field(default_factory=dict[str, Sev])


def shelf_document() -> dict[str, Any]:
    flow = Workflow("shelves", context=Shelf)
    a = flow.state("a")
    flow.transition(START, a)
    flow.transition(a, END, on=flow.event("done"))
    return compile_workflow(flow)


def test_an_enum_becomes_a_literal_alias_not_a_model(tmp_path: Path) -> None:
    source = generate_contract(alarm_document())
    contract = load(tmp_path, "contract", source)

    assert 'Sev = Literal["high", "low"]\n' in source
    assert "class Sev(" not in source
    assert source.index("Sev = Literal") < source.index("class Alarm(BaseModel):")
    happened: Any = contract.states.triage.outcome({"event": "raised", "payload": {"sev": "high"}})
    assert happened.payload.sev == "high"
    schema = contract.states.triage.outcome_schema()
    sev = schema["oneOf"][0]["properties"]["payload"]["properties"]["sev"]
    assert sev["enum"] == ["high", "low"]
    with pytest.raises(OutcomeError, match="sev"):
        contract.states.triage.outcome({"event": "raised", "payload": {"sev": "medium"}})


def test_a_contract_with_an_enum_is_formatted_as_ruff_formats_it(tmp_path: Path) -> None:
    path = tmp_path / "contract.py"
    path.write_text(generate_contract(alarm_document()), encoding="utf-8")

    result = ruff_formatted(path)

    assert result.returncode == 0, result.stdout + result.stderr


class Basket(BaseModel):
    tags: list[str] = Field(default_factory=list)
    meta: dict[str, int] = Field(default_factory=dict)
    size: int = Field(default_factory=lambda: 3)


def basket_document() -> dict[str, Any]:
    flow = Workflow("shop", context=Basket)
    a = flow.state("a")
    flow.transition(START, a)
    flow.transition(a, END, on=flow.event("done"))
    return compile_workflow(flow)


def test_a_default_factory_gives_an_empty_list_or_dict(tmp_path: Path) -> None:
    source = generate_contract(basket_document())
    contract = load(tmp_path, "contract", source)

    assert "from pydantic import BaseModel, Field\n" in source
    assert "    tags: list[str] = Field(default_factory=list[str])\n" in source
    assert "    meta: dict[str, int] = Field(default_factory=dict[str, int])\n" in source
    assert "    size: int\n" in source
    basket = contract.Basket(size=1)
    assert (basket.tags, basket.meta) == ([], {})
    path = tmp_path / "formatted.py"
    path.write_text(source, encoding="utf-8")
    assert ruff_formatted(path).returncode == 0


def test_field_is_imported_only_when_it_is_used(sdlc_document: dict[str, Any]) -> None:
    assert "from pydantic import BaseModel\n" in generate_contract(sdlc_document)


# ── names that cannot be Python ───────────────────────────────────────────


def single(name: str) -> dict[str, Any]:
    flow = Workflow("w")
    a = flow.state(name)
    flow.transition(START, a)
    flow.transition(a, END, on=flow.event("done"))
    return compile_workflow(flow)


def test_a_keyword_cannot_be_a_state_name() -> None:
    with pytest.raises(CodegenError, match="'pass' cannot be used as a Python name"):
        generate_contract(single("pass"))


def test_two_names_that_become_one_python_name_are_refused() -> None:
    flow = Workflow("w")
    a, b = flow.state("in-progress"), flow.state("in_progress")
    flow.transition(START, a)
    flow.transition(a, b, on=flow.event("go"))
    flow.transition(b, END, on="go")

    with pytest.raises(
        CodegenError, match="'in-progress' and 'in_progress' are both 'in_progress'"
    ):
        generate_contract(compile_workflow(flow))


class Context(BaseModel):
    repo: str


def test_a_model_may_not_take_a_name_the_contract_uses() -> None:
    flow = Workflow("w", context=Context)
    a = flow.state("a")
    flow.transition(START, a)
    flow.transition(a, END, on=flow.event("done"))

    with pytest.raises(CodegenError, match="a model is named 'Context'"):
        generate_contract(compile_workflow(flow))


@pytest.mark.parametrize("field_name", ["in-progress", "class"])
def test_a_field_name_that_is_not_a_python_name_is_refused(field_name: str) -> None:
    document: dict[str, Any] = {
        "workflow": "w",
        "events": {},
        "states": {},
        "schemas": {
            "Bad": {
                "properties": {field_name: {"type": "string"}},
                "required": [field_name],
            }
        },
    }

    with pytest.raises(CodegenError, match=f"the field {field_name!r} of Bad"):
        generate_contract(document)


# ── stubs ─────────────────────────────────────────────────────────────────


def test_a_stub_is_a_typed_routine_for_its_state(
    tmp_path: Path, sdlc_document: dict[str, Any]
) -> None:
    load(tmp_path, "contract", generate_contract(sdlc_document))
    source = generate_stub(sdlc_document, "testing")
    stub = load(tmp_path, "stub", source)

    assert source == (
        '"""The `testing` state of the `sdlc` workflow."""\n'
        "\n"
        "from stateous import on_state\n"
        "\n"
        "from contract import TicketContext, events, states\n"
        "\n"
        "\n"
        "@on_state(states.testing)\n"
        "def testing(ctx: TicketContext) -> events.passed | events.failed:\n"
        f"{STUB_HINT}"
        "    raise NotImplementedError(\"do the work of 'testing' here\")\n"
    )
    state = implementation_of(stub.testing)
    assert state is not None and state.name == "testing"
    with pytest.raises(NotImplementedError, match="testing"):
        stub.testing(None)


def test_a_stub_is_formatted_as_ruff_formats_it(
    tmp_path: Path, sdlc_document: dict[str, Any]
) -> None:
    path = tmp_path / "stub.py"
    path.write_text(generate_stub(sdlc_document, "coding"), encoding="utf-8")

    result = ruff_formatted(path)

    assert result.returncode == 0, result.stdout + result.stderr


def test_a_stub_without_a_context_model_or_events(tmp_path: Path) -> None:
    flow = Workflow("plain")
    waiting = flow.state("in-waiting", timeout="1h")
    flow.transition(START, waiting)
    flow.transition(waiting, END, on="timeout")
    document = compile_workflow(flow)
    load(tmp_path, "contract", generate_contract(document))

    source = generate_stub(document, "in-waiting")
    stub = load(tmp_path, "stub", source)

    assert "from stateous import Context, on_state\n" in source
    assert "from contract import states\n" in source
    assert "def in_waiting(ctx: Context) -> None:" in source
    assert implementation_of(stub.in_waiting) is not None


def test_a_stub_for_a_state_that_does_not_exist_is_refused(
    sdlc_document: dict[str, Any],
) -> None:
    with pytest.raises(CodegenError, match="the workflow 'sdlc' has no state 'review'"):
        generate_stub(sdlc_document, "review")


def test_a_model_name_that_is_not_in_the_schemas_is_refused(
    sdlc_document: dict[str, Any],
) -> None:
    document = {**sdlc_document, "context": "Box[int]"}

    with pytest.raises(
        CodegenError, match=r"names the model 'Box\[int\]', which 'schemas' does not"
    ):
        generate_contract(document)


# ── child workflows ────────────────────────────────────


def test_each_child_workflow_is_a_class_in_events_and_states(tmp_path: Path) -> None:
    source = generate_contract(parallel_document())
    contract = load(tmp_path, "contract", source)

    assert "TicketContext = Context[Ticket]\nReviewContext = Context[Review]\n" in source
    triage = contract.states.security.triage
    assert triage.name == "security/triage"
    assert triage.emits == (contract.events.security.lgtm, contract.events.security.deny)
    assert contract.events.security.deny.name == "deny"
    assert contract.states.design.approved.emits == (contract.events.design.recorded,)
    assert contract.states.coding.name == "coding"
    assert contract.ReviewContext.__args__ == (contract.Review,)
    happened: Any = triage.outcome({"event": "deny", "payload": {"count": 2}})
    assert happened.payload.count == 2


def test_a_parallel_state_has_no_state_ref(tmp_path: Path) -> None:
    contract = load(tmp_path, "contract", generate_contract(parallel_document()))

    assert not hasattr(contract.states, "reviews")  # its work is its children: no routine
    assert "reviews" not in generate_contract(parallel_document())


def test_a_contract_with_child_workflows_is_formatted_as_ruff_formats_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / "contract.py"
    path.write_text(generate_contract(parallel_document()), encoding="utf-8")

    result = ruff_formatted(path)

    assert result.returncode == 0, result.stdout + result.stderr


CHILD_ROUTINE = """\
from typing import Any

from stateous import on_state

from contract import ReviewContext, events, states


@on_state(states.security.triage)
def triage(ctx: ReviewContext) -> events.security.lgtm | events.security.deny:
    answer: Any = {"event": "lgtm"}
    return states.security.triage.outcome(answer)
"""

WRONG_CHILD_ROUTINE = """\
from typing import Any

from stateous import on_state

from contract import ReviewContext, events, states


@on_state(states.design.triage)
def triage(ctx: ReviewContext) -> events.design.lgtm:
    answer: Any = {"event": "lgtm"}
    return states.design.triage.outcome(answer)
"""


def test_strict_pyright_checks_what_a_child_routine_returns(tmp_path: Path) -> None:
    (tmp_path / "contract.py").write_text(generate_contract(parallel_document()), encoding="utf-8")
    (tmp_path / "triage.py").write_text(CHILD_ROUTINE, encoding="utf-8")
    (tmp_path / "wrong.py").write_text(WRONG_CHILD_ROUTINE, encoding="utf-8")

    errors = pyright_errors(tmp_path)

    assert len(errors) == 1, errors
    assert errors[0].startswith("wrong.py:11: ")
    assert "deny" in errors[0]


def test_a_child_workflow_may_not_share_a_python_name_with_a_main_event() -> None:
    document = parallel_document()
    document["events"]["security"] = {}

    with pytest.raises(CodegenError, match="the child workflow 'security' and 'security'"):
        generate_contract(document)


def test_the_states_with_a_routine_are_named_as_a_claim_names_them() -> None:
    assert routine_states(parallel_document()) == [
        "coding", "merging", "blocked",
        "security/triage", "security/approved", "security/rejected",
        "design/triage", "design/approved", "design/rejected",
    ]  # fmt: skip


def test_a_stub_for_a_child_state_uses_the_childs_names(tmp_path: Path) -> None:
    document = parallel_document()
    load(tmp_path, "contract", generate_contract(document))

    source = generate_stub(document, "security/triage")
    stub = load(tmp_path, "stub", source)

    assert source == (
        '"""The `triage` state of the `security` workflow."""\n'
        "\n"
        "from stateous import on_state\n"
        "\n"
        "from contract import ReviewContext, events, states\n"
        "\n"
        "\n"
        "@on_state(states.security.triage)\n"
        "def triage(ctx: ReviewContext) -> events.security.lgtm | events.security.deny:\n"
        f"{STUB_HINT}"
        "    raise NotImplementedError(\"do the work of 'security/triage' here\")\n"
    )
    state = implementation_of(stub.triage)
    assert state is not None and state.name == "security/triage"


def test_a_parallel_state_gets_no_stub() -> None:
    with pytest.raises(CodegenError, match="'reviews' is a parallel state"):
        generate_stub(parallel_document(), "reviews")


def test_a_stub_for_a_child_state_that_does_not_exist_is_refused() -> None:
    with pytest.raises(CodegenError, match="has no state 'legal/triage'"):
        generate_stub(parallel_document(), "legal/triage")


def contract_of(schemas: dict[str, Any]) -> str:
    """The contract for a document that holds only `schemas`."""
    document: dict[str, Any] = {
        "workflow": "w",
        "events": {},
        "states": {},
        "schemas": schemas,
    }
    return generate_contract(document)


def test_a_model_named_like_the_generated_context_alias_is_refused() -> None:
    class TicketContext(BaseModel):
        note: str

    flow = Workflow("w", context=Ticket)
    a = flow.state("a")
    flow.transition(START, a)
    flow.transition(a, END, on=flow.event("done", payload=TicketContext))

    with pytest.raises(CodegenError, match="a model is named 'TicketContext'") as caught:
        generate_contract(compile_workflow(flow))

    assert "context of Ticket" in str(caught.value)


def test_a_const_field_becomes_a_literal() -> None:
    source = contract_of({"Box": {"properties": {"kind": {"const": "box"}}, "required": ["kind"]}})

    assert 'kind: Literal["box"]' in source


def test_a_list_of_types_becomes_a_union() -> None:
    source = contract_of(
        {"Box": {"properties": {"size": {"type": ["integer", "null"]}}, "required": ["size"]}}
    )

    assert "size: int | None" in source


def test_a_type_that_is_not_known_becomes_any() -> None:
    source = contract_of(
        {"Box": {"properties": {"thing": {"type": "strange"}}, "required": ["thing"]}}
    )

    assert "thing: Any" in source


def test_a_model_that_refers_to_itself_is_refused() -> None:
    schemas = {"Node": {"properties": {"next": {"$ref": "#/$defs/Node"}}, "required": ["next"]}}

    with pytest.raises(CodegenError, match="the model 'Node' refers to itself"):
        contract_of(schemas)


# ── the event collector: own events, __collected__, collector stubs ───────


class Answer(BaseModel):
    text: str


def collecting_workflow() -> Workflow:
    """`review` ends on `approved`; `answer_noted` and `holder_quiet` are collected, and
    `run_limit` has a transition."""
    flow = Workflow("ticket", context=Ticket)
    review = flow.state("review", run_limit="1h")
    flow.transition(START, review)
    flow.transition(review, END, on=flow.event("approved"))
    flow.transition(review, END, on="run_limit")
    flow.event("answer_noted", payload=Answer, collect=True, retries=2)
    flow.collect("holder_quiet", retries=2)
    return flow


def collecting_document() -> dict[str, Any]:
    return compile_workflow(collecting_workflow())


def test_the_contract_has_the_own_events_the_workflow_uses_and_no_others(
    tmp_path: Path,
) -> None:
    source = generate_contract(collecting_document())
    contract = load(tmp_path, "contract", source)

    # `holder_quiet` is collected and `run_limit` has a transition; the others are unused.
    assert "class HolderQuiet(BaseModel):\n    holder: str\n    since: str\n" in source
    assert "class RunLimit(BaseModel):\n    holder: str\n    attempt: int\n" in source
    assert "HolderBack" not in source and "HolderLost" not in source
    assert contract.events.holder_quiet.name == "holder_quiet"
    assert contract.events.holder_quiet.payload_model() is contract.HolderQuiet
    assert contract.events.run_limit.payload_model() is contract.RunLimit
    assert not hasattr(contract.events, "holder_back")
    assert contract.events.answer_noted.payload_model() is contract.Answer


def test_all_four_own_events_have_their_payload_models(tmp_path: Path) -> None:
    document = collecting_document()
    document["collect"]["holder_back"] = {"retries": 0}
    document["transitions"].append({"from": "review", "to": "__end__", "on": "holder_lost"})
    contract = load(tmp_path, "contract", generate_contract(document))

    assert contract.HolderBack(holder="h", quiet_since="2026-12-06T10:00:00+00:00")
    assert contract.HolderLost(holder="h", reason="released").reason == "released"
    with pytest.raises(ValueError, match="reason"):
        contract.HolderLost(holder="h", reason="gone")
    assert contract.events.holder_lost.payload_model() is contract.HolderLost


def test_the_contract_lists_the_collected_claim_names(tmp_path: Path) -> None:
    document = collecting_document()
    source = generate_contract(document)
    contract = load(tmp_path, "contract", source)

    assert contract.__collected__ == ("@event:answer_noted", "@event:holder_quiet")
    assert collector_names(document) == ["@event:answer_noted", "@event:holder_quiet"]
    assert '__collected__ = ("@event:answer_noted", "@event:holder_quiet")\n' in source


def test_a_contract_without_a_collector_has_no_collected_tuple(
    sdlc_document: dict[str, Any],
) -> None:
    source = generate_contract(sdlc_document)

    assert "__collected__" not in source
    assert source == EXPECTED.replace("<checksum>", checksum(sdlc_document))
    assert collector_names(sdlc_document) == []


def test_a_transition_on_an_own_event_alone_makes_the_class_but_no_collected_tuple() -> None:
    flow = Workflow("plain")
    waiting = flow.state("waiting", run_limit="1h")
    flow.transition(START, waiting)
    flow.transition(waiting, END, on="run_limit")

    source = generate_contract(compile_workflow(flow))

    assert "class RunLimit(BaseModel):" in source
    assert "__collected__" not in source


def test_a_long_collected_tuple_is_formatted_as_ruff_formats_it(tmp_path: Path) -> None:
    flow = Workflow("ticket", context=Ticket)
    review = flow.state("review")
    flow.transition(START, review)
    flow.transition(review, END, on=flow.event("approved"))
    for number in range(4):
        flow.event(f"a_rather_long_event_name_{number}", payload=Answer, collect=True)
    path = tmp_path / "contract.py"
    path.write_text(generate_contract(compile_workflow(flow)), encoding="utf-8")

    result = ruff_formatted(path)

    assert result.returncode == 0, result.stdout + result.stderr


def test_the_collecting_contract_is_formatted_as_ruff_formats_it(tmp_path: Path) -> None:
    path = tmp_path / "contract.py"
    path.write_text(generate_contract(collecting_document()), encoding="utf-8")

    result = ruff_formatted(path)

    assert result.returncode == 0, result.stdout + result.stderr


def collecting_children() -> dict[str, Any]:
    child = Workflow("security", context=Ticket)
    triage = child.state("triage")
    child.transition(START, triage)
    child.transition(triage, END, on=child.event("lgtm"))
    child.event("answer_noted", payload=Answer, collect=True)
    child.collect("holder_back")
    flow = Workflow("sdlc", context=Ticket)
    coding = flow.state("coding")
    reviews = flow.state("reviews", parallel=[child], join="all", inputs=["repo"])
    flow.transition(START, coding)
    flow.transition(coding, reviews, on=flow.event("done"))
    flow.transition(reviews, END, on="joined")
    flow.event("answer_noted", payload=Answer, collect=True)
    return compile_workflow(flow)


def test_child_event_classes_name_their_workflow(tmp_path: Path) -> None:
    document = collecting_children()
    contract = load(tmp_path, "contract", generate_contract(document))

    assert contract.events.security.lgtm.workflow == "security"
    assert contract.events.security.answer_noted.workflow == "security"
    assert contract.events.security.holder_back.workflow == "security"
    assert contract.events.answer_noted.workflow is None
    assert contract.__collected__ == (
        "@event:answer_noted",
        "security/@event:answer_noted",
        "security/@event:holder_back",
    )


def test_a_child_collector_stub_uses_the_childs_names(tmp_path: Path) -> None:
    document = collecting_children()
    load(tmp_path, "contract", generate_contract(document))

    source = generate_collector_stub(document, "security/@event:answer_noted")
    stub = load(tmp_path, "stub", source)
    main = load(tmp_path, "main_stub", generate_collector_stub(document, "@event:answer_noted"))
    sys.modules.pop("main_stub", None)

    assert "@on_event(events.security.answer_noted)" in source
    assert collector_of(stub.answer_noted) == "security/@event:answer_noted"
    assert collector_of(main.answer_noted) == "@event:answer_noted"


def test_a_collector_stub_is_a_typed_handler_for_its_event(tmp_path: Path) -> None:
    document = collecting_document()
    load(tmp_path, "contract", generate_contract(document))

    source = generate_collector_stub(document, "@event:answer_noted")
    stub = load(tmp_path, "stub", source)

    assert source == (
        '"""The collector of `answer_noted` in the `ticket` workflow."""\n'
        "\n"
        "from stateous import on_event\n"
        "\n"
        "from contract import Answer, TicketContext, events\n"
        "\n"
        "\n"
        "@on_event(events.answer_noted)\n"
        "def answer_noted(ctx: TicketContext, payload: Answer) -> None:\n"
        '    # Read and write the context: ctx["key"], ctx["key"] = value.\n'
        "    # Return None: a collector does not move the token.\n"
        "    raise NotImplementedError(\"do the work of '@event:answer_noted' here\")\n"
    )
    assert collector_of(stub.answer_noted) == "@event:answer_noted"


def test_a_collector_stub_for_an_own_event_and_for_one_without_a_payload(
    tmp_path: Path,
) -> None:
    document = collecting_document()
    document["events"]["ping"] = {"collect": True}
    load(tmp_path, "contract", generate_contract(document))

    own = generate_collector_stub(document, "@event:holder_quiet")
    bare = generate_collector_stub(document, "@event:ping")

    assert "from contract import HolderQuiet, TicketContext, events\n" in own
    assert "def holder_quiet(ctx: TicketContext, payload: HolderQuiet) -> None:" in own
    assert "def ping(ctx: TicketContext, payload: None) -> None:" in bare
    assert "from contract import TicketContext, events\n" in bare


def test_collector_stubs_are_formatted_and_pass_strict_pyright(tmp_path: Path) -> None:
    document = collecting_document()
    (tmp_path / "contract.py").write_text(generate_contract(document), encoding="utf-8")
    for name in collector_names(document):
        stub = tmp_path / f"collect_{name.removeprefix('@event:')}.py"
        stub.write_text(generate_collector_stub(document, name), encoding="utf-8")
        assert ruff_formatted(stub).returncode == 0

    assert pyright_errors(tmp_path) == []


def test_a_collector_stub_for_an_event_that_is_not_collected_is_refused(
    sdlc_document: dict[str, Any],
) -> None:
    with pytest.raises(CodegenError, match="the workflow 'sdlc' collects no '@event:done'"):
        generate_collector_stub(sdlc_document, "@event:done")


@pytest.mark.parametrize("name", ["HolderQuiet", "HolderBack", "HolderLost", "RunLimit"])
def test_a_model_may_not_take_the_name_of_an_own_events_model(name: str) -> None:
    document = collecting_document()
    document["schemas"][name] = {"properties": {}}

    with pytest.raises(CodegenError, match=f"a model is named {name!r}"):
        generate_contract(document)
