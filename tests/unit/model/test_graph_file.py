"""The graph file: JSON text, its checksum and its structure."""

import copy
import hashlib
import json
from typing import Any

import pytest

from stateous.model.graph_file import GraphFileError, checksum, dump_graph, load_graph, structure

from ...parallel import parallel_document


def test_the_file_is_indented_json_with_a_last_newline(sdlc_document: dict[str, Any]) -> None:
    text = dump_graph(sdlc_document)

    assert text == json.dumps(sdlc_document, indent=2, sort_keys=False) + "\n"
    assert text.startswith('{\n  "stateous": 1,\n  "workflow": "sdlc",')


def test_a_graph_file_round_trips(sdlc_document: dict[str, Any]) -> None:
    assert load_graph(dump_graph(sdlc_document)) == sdlc_document


def test_the_checksum_is_the_sha256_of_the_canonical_json(sdlc_document: dict[str, Any]) -> None:
    canonical = json.dumps(sdlc_document, sort_keys=True, separators=(",", ":"))

    assert checksum(sdlc_document) == "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def test_the_checksum_is_stable_and_changes_with_the_graph(sdlc_document: dict[str, Any]) -> None:
    changed = copy.deepcopy(sdlc_document)
    changed["transitions"][1]["to"] = "coding"

    assert checksum(sdlc_document) == checksum(copy.deepcopy(sdlc_document))
    assert checksum(changed) != checksum(sdlc_document)


@pytest.mark.parametrize(("key", "value"), [("timeout", "2h"), ("retries", 5)])
def test_structure_ignores_timeouts_and_retries(
    sdlc_document: dict[str, Any], key: str, value: object
) -> None:
    changed = copy.deepcopy(sdlc_document)
    changed["states"]["testing"][key] = value
    del changed["states"]["coding"][key]

    assert structure(changed) == structure(sdlc_document)
    assert checksum(changed) != checksum(sdlc_document)
    assert structure(sdlc_document).startswith("sha256:")


@pytest.mark.parametrize("where", ["guard", "start", "schema"])
def test_structure_changes_with_anything_else(sdlc_document: dict[str, Any], where: str) -> None:
    changed = copy.deepcopy(sdlc_document)
    if where == "guard":
        changed["transitions"][4]["when"] = "count('failed') < 5"
    elif where == "start":
        changed["transitions"][0]["to"] = "testing"
    else:
        changed["schemas"]["Ticket"]["properties"]["title"] = {"type": "string"}

    assert structure(changed) != structure(sdlc_document)


def test_structure_does_not_change_the_document(sdlc_document: dict[str, Any]) -> None:
    before = copy.deepcopy(sdlc_document)

    structure(sdlc_document)

    assert sdlc_document == before


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("{not json", "the graph file is not valid JSON"),
        ("[1, 2]", "the graph file is not a JSON object"),
        ('{"workflow": "x"}', "the graph file has no 'stateous'"),
    ],
)
def test_a_file_that_is_not_a_graph_is_refused(text: str, reason: str) -> None:
    with pytest.raises(GraphFileError, match=reason):
        load_graph(text)


@pytest.mark.parametrize("version", [2, True, "1", None])
def test_a_graph_of_another_format_is_refused(
    sdlc_document: dict[str, Any], version: object
) -> None:
    sdlc_document["stateous"] = version

    with pytest.raises(GraphFileError, match="this Stateous reads format 1"):
        load_graph(json.dumps(sdlc_document))


@pytest.mark.parametrize("key", ["workflow", "states", "events", "transitions", "schemas"])
def test_a_graph_without_a_key_is_refused(sdlc_document: dict[str, Any], key: str) -> None:
    del sdlc_document[key]

    with pytest.raises(GraphFileError, match=f"the graph file has no {key!r}"):
        load_graph(json.dumps(sdlc_document))


def test_states_must_be_an_object(sdlc_document: dict[str, Any]) -> None:
    sdlc_document["states"] = ["coding"]

    with pytest.raises(GraphFileError, match="'states' is not an object"):
        load_graph(json.dumps(sdlc_document))


def test_a_bad_timeout_is_refused_by_state(sdlc_document: dict[str, Any]) -> None:
    sdlc_document["states"]["testing"]["timeout"] = "3000000d"

    with pytest.raises(GraphFileError, match=r"state 'testing'.*too long"):
        load_graph(json.dumps(sdlc_document))


@pytest.mark.parametrize("option", ["run_limit", "quiet_after"])
def test_a_bad_run_limit_or_quiet_after_is_refused_by_state(
    sdlc_document: dict[str, Any], option: str
) -> None:
    sdlc_document["states"]["testing"][option] = "soon"

    with pytest.raises(
        GraphFileError, match=rf"state 'testing': {option}: 'soon' is not a duration"
    ):
        load_graph(json.dumps(sdlc_document))


def test_a_run_limit_on_a_parallel_state_is_refused(sdlc_document: dict[str, Any]) -> None:
    sdlc_document["states"]["testing"]["parallel"] = ["review"]
    sdlc_document["states"]["testing"]["run_limit"] = "1h"

    with pytest.raises(
        GraphFileError, match="state 'testing': run_limit is for a state with a routine"
    ):
        load_graph(json.dumps(sdlc_document))


@pytest.mark.parametrize("retries", [-1, 1.5, True, "2", None])
def test_bad_retries_are_refused_by_state(sdlc_document: dict[str, Any], retries: Any) -> None:
    sdlc_document["states"]["testing"]["retries"] = retries

    with pytest.raises(GraphFileError, match=r"state 'testing': retries is a whole number"):
        load_graph(json.dumps(sdlc_document))


def test_retries_of_zero_or_more_are_read(sdlc_document: dict[str, Any]) -> None:
    sdlc_document["states"]["testing"]["retries"] = 0

    assert load_graph(json.dumps(sdlc_document))["states"]["testing"]["retries"] == 0


# ── child workflows ────────────────────────────────────


def test_a_graph_file_with_child_workflows_round_trips() -> None:
    document = parallel_document()

    assert load_graph(dump_graph(document)) == document


def test_an_overlong_timeout_is_refused_in_a_child_workflow() -> None:
    document = parallel_document()
    document["workflows"]["design"]["states"]["triage"]["timeout"] = "3000000d"

    with pytest.raises(GraphFileError, match=r"the graph file's state 'triage': "):
        load_graph(dump_graph(document))


def test_a_parallel_state_must_name_workflows_the_file_has() -> None:
    document = parallel_document()
    document["states"]["reviews"]["parallel"] = ["security", "legal"]

    with pytest.raises(GraphFileError, match="'parallel' names a workflow that 'workflows'"):
        load_graph(dump_graph(document))


def test_a_join_is_all_or_any_in_the_file_too() -> None:
    document = parallel_document()
    document["states"]["reviews"]["join"] = "most"

    with pytest.raises(GraphFileError, match="'join' is 'all' or 'any'"):
        load_graph(dump_graph(document))


def test_structure_ignores_the_timeouts_of_child_workflows_too() -> None:
    document = parallel_document()
    changed = copy.deepcopy(document)
    changed["workflows"]["design"]["states"]["triage"]["timeout"] = "1h"
    moved = copy.deepcopy(document)
    moved["workflows"]["design"]["transitions"][1]["to"] = "rejected"

    assert structure(changed) == structure(document)
    assert structure(moved) != structure(document)


def test_a_parallel_state_names_its_workflows_with_strings() -> None:
    document = parallel_document()
    document["states"]["reviews"]["parallel"] = [["security"], "design"]

    with pytest.raises(GraphFileError, match="'parallel' names a workflow that 'workflows'"):
        load_graph(dump_graph(document))


@pytest.mark.parametrize("key", ["events", "transitions"])
def test_a_child_workflow_without_a_key_is_refused(key: str) -> None:
    document = parallel_document()
    del document["workflows"]["design"][key]

    with pytest.raises(GraphFileError, match=f"^the graph file's workflow 'design' has no {key!r}"):
        load_graph(dump_graph(document))


@pytest.mark.parametrize("inputs", ["repo", [1], ["repo", None], {"repo": True}])
def test_the_inputs_of_a_parallel_state_are_a_list_of_names(inputs: Any) -> None:
    document = parallel_document()
    document["states"]["reviews"]["inputs"] = inputs

    with pytest.raises(GraphFileError, match="'inputs' is a list of context fields"):
        load_graph(dump_graph(document))


def test_the_workflows_of_a_graph_file_must_be_an_object(sdlc_document: dict[str, Any]) -> None:
    sdlc_document["workflows"] = ["review"]

    with pytest.raises(GraphFileError, match="the graph file's 'workflows' is not an object"):
        load_graph(json.dumps(sdlc_document))


def test_a_state_of_a_graph_file_must_be_an_object(sdlc_document: dict[str, Any]) -> None:
    sdlc_document["states"]["coding"] = "slow"

    with pytest.raises(GraphFileError, match="the graph file's state 'coding' is not an object"):
        load_graph(json.dumps(sdlc_document))


def test_a_graph_file_whose_same_holder_of_names_its_own_state_is_refused() -> None:
    document: dict[str, Any] = {
        "stateous": 1,
        "workflow": "w",
        "states": {"review": {"emits": [], "same_holder_of": "review"}},
        "events": {},
        "transitions": [],
        "schemas": {},
    }

    with pytest.raises(GraphFileError) as refused:
        load_graph(json.dumps(document))

    assert str(refused.value) == (
        "the graph file's state 'review': same_holder_of must name another state of 'w' "
        "with a routine"
    )


def test_a_graph_file_whose_same_holder_of_names_a_parallel_state_is_refused() -> None:
    document = parallel_document()
    fan = next(name for name, options in document["states"].items() if "parallel" in options)
    document["states"]["late"] = {"emits": [], "same_holder_of": fan}

    with pytest.raises(GraphFileError, match="same_holder_of must name another state"):
        load_graph(json.dumps(document))


@pytest.mark.parametrize("named", ["nowhere", 7])
def test_a_graph_file_whose_same_holder_of_names_no_state_is_refused(named: object) -> None:
    document = parallel_document()
    document["states"]["late"] = {"emits": [], "same_holder_of": named}

    with pytest.raises(GraphFileError, match="same_holder_of must name another state"):
        load_graph(json.dumps(document))


def test_a_graph_file_with_a_valid_same_holder_of_loads() -> None:
    document: dict[str, Any] = {
        "stateous": 1,
        "workflow": "w",
        "states": {"work": {"emits": []}, "review": {"emits": [], "same_holder_of": "work"}},
        "events": {},
        "transitions": [{"from": "review", "to": "work", "on": "holder_lost"}],
        "schemas": {},
    }

    assert load_graph(json.dumps(document)) == document


@pytest.mark.parametrize("value", ["ignore", 1, None])
def test_a_graph_file_whose_on_silence_is_not_retry_or_wait_is_refused(value: object) -> None:
    document = parallel_document()
    document["states"]["late"] = {"emits": [], "on_silence": value}

    with pytest.raises(GraphFileError, match="state 'late': on_silence is 'retry' or 'wait'"):
        load_graph(json.dumps(document))


def test_a_graph_file_with_on_silence_wait_loads() -> None:
    document = parallel_document()
    document["states"]["late"] = {"emits": [], "on_silence": "wait"}
    document["transitions"].append({"from": "late", "to": "late", "on": "holder_lost"})

    assert load_graph(json.dumps(document)) == document


def holder_document(*edges: dict[str, Any]) -> dict[str, Any]:
    return {
        "stateous": 1,
        "workflow": "w",
        "states": {
            "work": {"emits": ["done"]},
            "review": {"emits": ["done"], "same_holder_of": "work"},
        },
        "events": {"done": {}},
        "transitions": [
            {"from": "__start__", "to": "work"},
            {"from": "work", "to": "review", "on": "done"},
            *edges,
        ],
        "schemas": {},
    }


def test_a_graph_file_whose_holder_lost_is_only_guarded_is_refused() -> None:
    guarded = {"from": "review", "to": "work", "on": "holder_lost", "when": "count('done') > 1"}

    with pytest.raises(
        GraphFileError, match="state 'review': add a transition on 'holder_lost' with no guard"
    ):
        load_graph(json.dumps(holder_document(guarded)))

    fallback = {"from": "review", "to": "work", "on": "holder_lost", "otherwise": True}
    load_graph(json.dumps(holder_document(guarded, fallback)))


def test_a_graph_file_with_no_holder_lost_on_a_same_holder_of_state_is_refused() -> None:
    with pytest.raises(GraphFileError, match="state 'review': add a transition on 'holder_lost'"):
        load_graph(json.dumps(holder_document()))


def test_a_graph_file_with_a_holder_lost_loop_through_same_holder_of_is_refused() -> None:
    document: dict[str, Any] = {
        "stateous": 1,
        "workflow": "w",
        "states": {
            "work": {"emits": ["done"]},
            "review": {"emits": ["done"], "same_holder_of": "work"},
        },
        "events": {"done": {}},
        "transitions": [
            {"from": "__start__", "to": "work"},
            {"from": "work", "to": "review", "on": "done"},
            {"from": "review", "to": "review", "on": "holder_lost"},
        ],
        "schemas": {},
    }

    with pytest.raises(GraphFileError) as refused:
        load_graph(json.dumps(document))

    assert str(refused.value) == (
        "state 'review': its holder_lost transitions can loop back through "
        "same_holder_of states: review -> review"
    )


@pytest.mark.parametrize(
    ("where", "value", "reason"),
    [
        ("events", {"collect": "yes"}, "event 'done': 'collect' is true or false"),
        ("events", {"collect": True, "retries": -1}, "event 'done': retries is a whole number"),
        ("events", {"retries": 1}, "event 'done': retries needs collect"),
    ],
)
def test_a_bad_collected_event_is_refused(
    sdlc_document: dict[str, Any], where: str, value: dict[str, Any], reason: str
) -> None:
    sdlc_document[where]["done"] = value

    with pytest.raises(GraphFileError, match=reason):
        load_graph(json.dumps(sdlc_document))


@pytest.mark.parametrize(
    ("collect", "reason"),
    [
        ({"holder_lost": {}}, "'collect' names 'holder_lost'"),
        ({"holder_quiet": {"retries": -1}}, "collect 'holder_quiet': retries is a whole number"),
        ({"holder_quiet": 3}, "collect 'holder_quiet' is not an object"),
        (["holder_quiet"], "'collect' is not an object"),
    ],
)
def test_a_bad_collect_section_is_refused(
    sdlc_document: dict[str, Any], collect: Any, reason: str
) -> None:
    sdlc_document["collect"] = collect

    with pytest.raises(GraphFileError, match=reason):
        load_graph(json.dumps(sdlc_document))


def test_a_graph_file_with_locks_loads(sdlc_document: dict[str, Any]) -> None:
    sdlc_document["locks"] = {"lane": {"key": "{ctx.repo}"}}
    sdlc_document["states"]["coding"]["holds"] = "lane"

    assert load_graph(json.dumps(sdlc_document)) == sdlc_document


@pytest.mark.parametrize(
    ("locks", "holds", "reason"),
    [
        (["lane"], None, "'locks' is not an object"),
        ({"lane": {}}, None, "lock 'lane' has no 'key' template"),
        ({"lane": {"key": "{repo}"}}, None, "lock 'lane': the part {repo}"),
        ({"lane": {"key": "x"}}, "other", "state 'coding': 'holds' names a lock"),
    ],
)
def test_bad_locks_are_refused(
    sdlc_document: dict[str, Any], locks: Any, holds: str | None, reason: str
) -> None:
    sdlc_document["locks"] = locks
    if holds is not None:
        sdlc_document["states"]["coding"]["holds"] = holds

    with pytest.raises(GraphFileError, match=reason):
        load_graph(json.dumps(sdlc_document))


def test_holds_on_a_parallel_state_and_two_keys_for_one_lock_are_refused() -> None:
    document = parallel_document()
    document["locks"] = {"lane": {"key": "x"}}
    parallel = next(name for name, s in document["states"].items() if "parallel" in s)
    document["states"][parallel]["holds"] = "lane"
    with pytest.raises(GraphFileError, match="'holds' is for a state with a routine"):
        load_graph(json.dumps(document))

    document = parallel_document()
    document["locks"] = {"lane": {"key": "x"}}
    child = next(iter(document["workflows"].values()))
    child["locks"] = {"lane": {"key": "y"}}
    with pytest.raises(GraphFileError, match="lock 'lane' has two keys"):
        load_graph(json.dumps(document))


def test_a_graph_file_whose_holder_lost_has_when_null_counts_it_as_no_guard() -> None:
    edge = {"from": "review", "to": "work", "on": "holder_lost", "when": None}

    load_graph(json.dumps(holder_document(edge)))
