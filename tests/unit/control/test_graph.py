"""The graph: the control plane's view of the compiled workflow."""

from stateous.control.graph import END, JOINED, OWN_EVENTS, STARTED, Graph
from stateous.model.graph_file import checksum, structure

from ...parallel import parallel_document
from .support import sdlc


def test_a_token_starts_where_starts_transitions_lead() -> None:
    graph = Graph(sdlc())

    found = [(t.target, t.event, t.when is not None, t.otherwise) for t in graph.starts]

    assert found == [("triage", STARTED, True, False), ("coding", STARTED, False, True)]


def test_each_state_keeps_its_settings_and_its_events() -> None:
    graph = Graph(sdlc())

    coding, triage = graph.state("coding"), graph.state("triage")

    assert (coding.emits, coding.timeout, coding.retries) == (("done", "stuck"), "6h", 2)
    assert (triage.emits, triage.timeout, triage.retries) == (("triaged",), None, 0)


def test_candidates_are_the_transitions_for_an_event_from_a_state() -> None:
    graph = Graph(sdlc())

    assert [t.target for t in graph.candidates("testing", "failed")] == ["coding", END]
    assert [t.target for t in graph.candidates("coding", "timeout")] == ["triage"]
    assert graph.candidates("triage", "passed") == []


def test_only_the_events_of_the_workflow_are_declared() -> None:
    graph = Graph(sdlc())

    assert graph.declares("done")
    assert not graph.declares("timeout")
    assert not graph.declares("error")
    assert not graph.declares(STARTED)
    assert not graph.declares("dnoe")


def test_payloads_are_checked_against_the_schemas_in_the_document() -> None:
    graph = Graph(sdlc())

    assert graph.payload_errors("passed", {"passed": 3, "failed": 0}) == []
    errors = graph.payload_errors("passed", {"passed": "three", "failed": 0})
    assert len(errors) == 1
    assert errors[0].startswith("passed:")


def test_an_event_without_a_payload_takes_none() -> None:
    graph = Graph(sdlc())

    assert graph.payload_errors("done", None) == []
    assert graph.payload_errors("done", {}) == []
    assert graph.payload_errors("done", {"x": 1}) == ["'done' carries no payload"]
    assert graph.payload_errors("timeout", None) == []


def test_the_context_is_checked_and_its_defaults_are_filled_in() -> None:
    graph = Graph(sdlc())

    assert graph.context_errors({"repo": "acme/api"}) == []
    assert graph.context_errors({}) == ["Ticket: 'repo' is a required property"]
    assert graph.with_defaults({"repo": "acme/api"}) == {
        "repo": "acme/api",
        "rejected": 0,
        "urgent": False,
    }


def test_a_workflow_without_a_context_takes_any_context() -> None:
    document = sdlc()
    del document["context"]
    graph = Graph(document)

    assert graph.context_errors({"anything": 1}) == []
    assert graph.with_defaults({"a": 1}) == {"a": 1}


def test_the_graph_knows_its_document_checksum_and_structure() -> None:
    document = sdlc()

    graph = Graph(document)

    assert graph.document is document
    assert (graph.name, graph.checksum, graph.structure) == (
        "sdlc",
        checksum(document),
        structure(document),
    )


# ── child workflows ────────────────────────────────────


def test_a_parallel_state_keeps_its_workflows_join_and_inputs() -> None:
    graph = Graph(parallel_document("any"))

    reviews = graph.state("reviews")

    assert (reviews.parallel, reviews.join, reviews.inputs) == (
        ("security", "design"), "any", ("repo", "branch"),
    )  # fmt: skip
    assert (reviews.emits, reviews.timeout) == ((), "2d")
    assert graph.state("coding").parallel == ()
    assert graph.workflows == ["security", "design"]


def test_a_child_graph_routes_its_own_workflow() -> None:
    graph = Graph(parallel_document())

    security = graph.child("security")

    assert security.name == "security"
    assert (security.checksum, security.structure) == (graph.checksum, graph.structure)
    assert security.document is graph.document
    assert security.state("triage").emits == ("lgtm", "deny")
    assert [t.target for t in security.starts] == ["triage"]
    assert security.declares("lgtm") and not security.declares("done")
    assert security.payload_errors("deny", {"count": "two"}) != []
    assert security.context_errors({"repo": "acme/api"}) != []  # Review needs a branch
    assert security.with_defaults({"repo": "a", "branch": "b"}) == {"repo": "a", "branch": "b"}
    assert security.workflows == ["security", "design"]


def test_joined_is_stateous_own_event() -> None:
    graph = Graph(parallel_document())

    assert JOINED in OWN_EVENTS
    assert not graph.declares(JOINED)
    assert [t.target for t in graph.candidates("reviews", JOINED)] == ["merging", "coding"]


def test_the_defaults_keep_the_order_of_the_context_model() -> None:
    graph = Graph(sdlc())

    filled = graph.with_defaults({"urgent": True, "repo": "acme/api", "extra": 1})

    assert list(filled) == ["repo", "rejected", "urgent", "extra"]


def test_the_graph_knows_the_events_it_collects_and_their_retries() -> None:
    document = sdlc()
    document["events"]["stuck"] = {"collect": True, "retries": 3}
    document["events"]["done"] = {"collect": True}
    document["collect"] = {"holder_quiet": {"retries": 2}, "run_limit": {}}
    graph = Graph(document)

    assert graph.collects("stuck") and graph.collect_retries("stuck") == 3
    assert graph.collects("done") and graph.collect_retries("done") == 0
    assert graph.collects("holder_quiet") and graph.collect_retries("holder_quiet") == 2
    assert graph.collects("run_limit") and graph.collect_retries("run_limit") == 0
    assert not graph.collects("passed")
    assert not graph.collects("holder_back")
    assert not graph.collects("timeout")
