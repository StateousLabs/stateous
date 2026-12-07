"""The graph file: a compiled workflow as JSON text.

It is in `model`, not `compiler`, because the control plane reads graph files at
run time and may not import the compiler. It works on text only: the caller reads
and writes the file.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, cast

from stateous.model.durations import duration_problem
from stateous.model.holder_loops import holder_lost_fallbacks, holder_lost_loops
from stateous.model.lock_keys import parse_key
from stateous.model.workflow import COLLECTABLE, SILENCES

FORMAT = 1
"""The version of the graph file's own layout, as its `stateous` key."""

REQUIRED = ("stateous", "workflow", "states", "events", "transitions", "schemas")

CHILD_REQUIRED = ("states", "events", "transitions")
"""The keys of each child workflow's body."""

OPERATIONAL = ("timeout", "retries", "run_limit", "quiet_after")
"""A state's settings that change how its work is done, not where a token can go.
They are not part of `structure`."""


class GraphFileError(ValueError):
    """A graph file cannot be used as it is."""


def checksum(document: dict[str, Any]) -> str:
    """`sha256:` and the hash of the document's canonical JSON."""
    return _hash(document)


def structure(document: dict[str, Any]) -> str:
    """The same hash, of the document without each state's timeout, retries, run_limit and
    quiet_after, in the main workflow and in each child workflow. Two graph files with
    equal structure differ only in operational settings."""
    shape = {**document, "states": _shape(document.get("states", {}))}
    children = cast("dict[str, dict[str, Any]]", document.get("workflows", {}))
    if children:
        shape["workflows"] = {
            name: {**body, "states": _shape(body.get("states", {}))}
            for name, body in children.items()
        }
    return _hash(shape)


def _shape(states: Any) -> dict[str, Any]:
    """States without their operational settings."""
    return {
        name: {key: value for key, value in options.items() if key not in OPERATIONAL}
        for name, options in cast("dict[str, dict[str, Any]]", states).items()
    }


def dump_graph(document: dict[str, Any]) -> str:
    """The graph file's text."""
    return json.dumps(document, indent=2, sort_keys=False) + "\n"


def load_graph(text: str) -> dict[str, Any]:
    """The document in a graph file's text. `GraphFileError`, one plain sentence,
    when the text is not a graph file this Stateous can read."""
    try:
        loaded = json.loads(text)
    except json.JSONDecodeError as error:
        raise GraphFileError(
            f"the graph file is not valid JSON: {error.msg} at line {error.lineno}"
        ) from None
    if not isinstance(loaded, dict):
        raise GraphFileError("the graph file is not a JSON object")
    document = cast("dict[str, Any]", loaded)
    for key in REQUIRED:
        if key not in document:
            raise GraphFileError(f"the graph file has no {key!r}; run `stateous compile` again")
    version = document["stateous"]
    if type(version) is not int or version != FORMAT:
        raise GraphFileError(
            f"the graph file has format {version!r}, but this Stateous reads format "
            f"{FORMAT}; run `stateous compile` again"
        )
    _refuse_bad_settings(document)
    return document


def _hash(document: dict[str, Any]) -> str:
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _refuse_bad_settings(document: dict[str, Any]) -> None:
    """Each state's `timeout`, `retries`, `inputs`, `parallel` and `join`, in the main
    workflow and in each child workflow, checked with the rules the compiler uses; and
    the keys of each child workflow. A file can carry one that the engine cannot use,
    e.g. after a hand edit."""
    children: Any = document.get("workflows", {})
    if not isinstance(children, dict):
        raise GraphFileError("the graph file's 'workflows' is not an object")
    workflows = cast("dict[str, Any]", children)
    _refuse_bad_states(document["states"], set(workflows), document["workflow"])
    _refuse_bad_events(document["events"])
    _refuse_bad_collect(document)
    _refuse_holder_lost_loops(document)
    keys: dict[str, str] = {}
    _refuse_bad_locks(document, keys)
    for name, body in workflows.items():
        found = cast("dict[str, Any]", body) if isinstance(body, dict) else {}
        for key in CHILD_REQUIRED:
            if key not in found:
                raise GraphFileError(f"the graph file's workflow {name!r} has no {key!r}")
        _refuse_bad_states(found["states"], set(workflows), name)
        _refuse_bad_events(found["events"])
        _refuse_bad_collect(found)
        _refuse_holder_lost_loops(found)
        _refuse_bad_locks(found, keys)


def _refuse_bad_locks(body: dict[str, Any], keys: dict[str, str]) -> None:
    """A workflow's `locks` maps each name to `{"key": template}`; one name has one key
    across the file (`keys` has the ones seen before). A state's `holds` names a lock of
    the same body, on a state with a routine."""
    locks: Any = body.get("locks", {})
    if not isinstance(locks, dict):
        raise GraphFileError("the graph file's 'locks' is not an object")
    for name, spec in cast("dict[str, Any]", locks).items():
        template: Any = cast("dict[str, Any]", spec).get("key") if isinstance(spec, dict) else None
        if not isinstance(template, str):
            raise GraphFileError(f"the graph file's lock {name!r} has no 'key' template")
        try:
            parse_key(template)
        except ValueError as error:
            raise GraphFileError(f"the graph file's lock {name!r}: {error}") from None
        if keys.setdefault(name, template) != template:
            raise GraphFileError(
                f"the graph file's lock {name!r} has two keys; one lock name has one key"
            )
    for state, options in cast("dict[str, Any]", body["states"]).items():
        held: Any = cast("dict[str, Any]", options).get("holds")
        if held is None:
            continue
        if not isinstance(held, str) or held not in locks:
            raise GraphFileError(
                f"the graph file's state {state!r}: 'holds' names a lock that 'locks' does not have"
            )
        if "parallel" in cast("dict[str, Any]", options):
            raise GraphFileError(
                f"the graph file's state {state!r}: 'holds' is for a state with a routine"
            )


def _refuse_bad_events(events: Any) -> None:
    """Each event's `into` is a context field, by name."""
    if not isinstance(events, dict):
        raise GraphFileError("the graph file's 'events' is not an object")
    for name, spec in cast("dict[str, Any]", events).items():
        found = cast("dict[str, Any]", spec) if isinstance(spec, dict) else {}
        into = found.get("into")
        if into is not None and not (isinstance(into, str) and into):
            raise GraphFileError(
                f"the graph file's event {name!r}: 'into' is a context field, by name"
            )
        collect = found.get("collect", False)
        if type(collect) is not bool:
            raise GraphFileError(f"the graph file's event {name!r}: 'collect' is true or false")
        if "retries" in found:
            if not collect:
                raise GraphFileError(f"the graph file's event {name!r}: retries needs collect")
            _refuse_bad_retries(f"event {name!r}", found["retries"])


def _refuse_bad_retries(what: str, retries: Any) -> None:
    if type(retries) is not int or retries < 0:
        raise GraphFileError(
            f"the graph file's {what}: retries is a whole number of 0 or more, not {retries!r}"
        )


def _refuse_bad_collect(body: dict[str, Any]) -> None:
    """A workflow's `collect` section names Stateous events that can be collected, each
    with an object that may give `retries`."""
    collect: Any = body.get("collect", {})
    if not isinstance(collect, dict):
        raise GraphFileError("the graph file's 'collect' is not an object")
    for name, spec in cast("dict[str, Any]", collect).items():
        if name not in COLLECTABLE:
            allowed = ", ".join(COLLECTABLE)
            raise GraphFileError(
                f"the graph file's 'collect' names {name!r}; only {allowed} can be collected"
            )
        if not isinstance(spec, dict):
            raise GraphFileError(f"the graph file's collect {name!r} is not an object")
        found = cast("dict[str, Any]", spec)
        if "retries" in found:
            _refuse_bad_retries(f"collect {name!r}", found["retries"])


def _refuse_bad_same_holder_of(
    name: str, settings: dict[str, Any], states: dict[str, Any], workflow: str
) -> None:
    """`same_holder_of` names another state of the same body, one with a routine."""
    if "same_holder_of" not in settings:
        return
    named: Any = settings["same_holder_of"]
    found: Any = states.get(named) if isinstance(named, str) else None
    if (
        not isinstance(named, str)
        or named == name
        or not isinstance(found, dict)
        or "parallel" in cast("dict[str, Any]", found)
    ):
        raise GraphFileError(
            f"the graph file's state {name!r}: same_holder_of must name another state "
            f"of {workflow!r} with a routine"
        )


def _refuse_holder_lost_loops(body: dict[str, Any]) -> None:
    """The compiler's `holder_lost` rules, for a hand-written file: a state with
    `same_holder_of` or `on_silence="wait"` takes `holder_lost` with a transition that
    has no guard, and `holder_lost` transitions must not loop through states with
    `same_holder_of`."""
    states: Any = body.get("states")
    transitions: Any = body.get("transitions", [])
    if not isinstance(states, dict) or not isinstance(transitions, list):
        return
    options = {
        name: cast("dict[str, Any]", found)
        for name, found in cast("dict[str, Any]", states).items()
        if isinstance(found, dict)
    }
    order = [name for name, found in options.items() if "same_holder_of" in found]
    needing = [
        name
        for name, found in options.items()
        if "same_holder_of" in found or found.get("on_silence") == "wait"
    ]
    edges: list[tuple[str, str]] = []
    guarded: list[tuple[str, bool]] = []
    for edge in cast("list[Any]", transitions):
        if isinstance(edge, dict):
            found = cast("dict[str, Any]", edge)
            if found.get("on") == "holder_lost":
                edges.append((str(found.get("from")), str(found.get("to"))))
                guarded.append((str(found.get("from")), found.get("when") is not None))
    for name, todo in holder_lost_fallbacks(needing, guarded):
        raise GraphFileError(f"the graph file's state {name!r}: {todo}")
    for problem in holder_lost_loops(order, edges):
        raise GraphFileError(problem)


def _refuse_bad_states(states: Any, workflows: set[str], workflow: str) -> None:
    """The checks of `_refuse_bad_settings` for one workflow's states; `workflow` is
    its name."""
    if not isinstance(states, dict):
        raise GraphFileError("the graph file's 'states' is not an object")
    for name, options in cast("dict[str, Any]", states).items():
        if not isinstance(options, dict):
            raise GraphFileError(f"the graph file's state {name!r} is not an object")
        settings = cast("dict[str, Any]", options)
        _refuse_bad_same_holder_of(name, settings, cast("dict[str, Any]", states), workflow)
        if "on_silence" in settings and settings["on_silence"] not in SILENCES:
            raise GraphFileError(
                f"the graph file's state {name!r}: on_silence is 'retry' or 'wait', "
                f"not {settings['on_silence']!r}"
            )
        timeout = settings.get("timeout")
        if timeout is not None and (problem := duration_problem(timeout)):
            raise GraphFileError(f"the graph file's state {name!r}: {problem}")
        run_limit = settings.get("run_limit")
        if run_limit is not None and (problem := duration_problem(run_limit)):
            raise GraphFileError(f"the graph file's state {name!r}: run_limit: {problem}")
        quiet_after = settings.get("quiet_after")
        if quiet_after is not None and (problem := duration_problem(quiet_after)):
            raise GraphFileError(f"the graph file's state {name!r}: quiet_after: {problem}")
        if run_limit is not None and "parallel" in settings:
            raise GraphFileError(
                f"the graph file's state {name!r}: run_limit is for a state with a routine"
            )
        retries = settings.get("retries", 0)
        if type(retries) is not int or retries < 0:
            raise GraphFileError(
                f"the graph file's state {name!r}: retries is a whole number of 0 or "
                f"more, not {retries!r}"
            )
        inputs: Any = settings.get("inputs", [])
        if not isinstance(inputs, list) or not all(
            isinstance(field, str) for field in cast("list[Any]", inputs)
        ):
            raise GraphFileError(
                f"the graph file's state {name!r}: 'inputs' is a list of context fields, by name"
            )
        parallel: Any = settings.get("parallel")
        if parallel is None:
            if "into" in settings:
                raise GraphFileError(
                    f"the graph file's state {name!r}: 'into' is for a parallel state"
                )
            continue
        into: Any = settings.get("into")
        if into is not None and not (isinstance(into, str) and into):
            raise GraphFileError(
                f"the graph file's state {name!r}: 'into' is a context field, by name"
            )
        named = cast("list[Any]", parallel) if isinstance(parallel, list) else []
        if not named or any(not isinstance(c, str) or c not in workflows for c in named):
            raise GraphFileError(
                f"the graph file's state {name!r}: 'parallel' names a workflow that "
                "'workflows' does not have"
            )
        if settings.get("join", "all") not in ("all", "any"):
            raise GraphFileError(f"the graph file's state {name!r}: 'join' is 'all' or 'any'")
