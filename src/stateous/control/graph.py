"""The control plane's view of the compiled workflow.

Made from the graph document, never from the Python definition. Guards are
parsed again from their text. Payloads and the context
are checked against the JSON Schemas in the document.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from jsonschema import Draft202012Validator, ValidationError

from stateous.model.graph_file import checksum, structure
from stateous.model.guards import Guard, parse_guard
from stateous.model.lock_keys import KeyPart, parse_key

START = "__start__"
END = "__end__"
STARTED = "__started__"
"""The event on which a token leaves START. Only the engine fires it."""
TIMEOUT = "timeout"
ERROR = "error"
JOINED = "joined"
"""Fired on a token in a parallel state when the state's join is met."""
HOLDER_QUIET = "holder_quiet"
HOLDER_BACK = "holder_back"
HOLDER_LOST = "holder_lost"
RUN_LIMIT = "run_limit"
COLLECTABLE = (HOLDER_QUIET, HOLDER_BACK, RUN_LIMIT)
"""The own events that go to the collector when the state has no transition on them."""
OWN_EVENTS = frozenset(
    {STARTED, TIMEOUT, ERROR, JOINED, HOLDER_QUIET, HOLDER_BACK, HOLDER_LOST, RUN_LIMIT}
)
"""Stateous's own events. Only the engine fires them. Transitions name `timeout`,
`error`, `joined`, `holder_quiet`, `holder_back`, `holder_lost` and `run_limit`; no one
outside may fire them."""


@dataclass(frozen=True)
class StateSpec:
    name: str
    emits: tuple[str, ...] = ()
    timeout: str | None = None
    retries: int = 0
    parallel: tuple[str, ...] = ()
    """A parallel state's child workflows, by name. Empty for a state with a task."""
    join: str = "all"
    inputs: tuple[str, ...] = ()
    into: str | None = None
    """A parallel state's context field for the join's branches."""
    same_holder_of: str | None = None
    """The state whose latest holder this state's task is reserved for."""
    on_silence: str = "retry"
    """`wait`: a lease that ends is silence, not a failed attempt."""
    run_limit: str | None = None
    """How long each attempt may run, from its claim."""
    quiet_after: str | None = None
    """How long a holder may stay silent before `holder_quiet`; None: the plane's."""
    holds: str | None = None
    """The lock that a token holds in this state, by name; None: no lock."""


@dataclass(frozen=True)
class LockSpec:
    """A lock of the workflow: its name and its key's template, parsed."""

    name: str
    parts: tuple[KeyPart, ...]


@dataclass(frozen=True)
class TransitionSpec:
    source: str
    target: str
    event: str
    when: Guard | None = None
    otherwise: bool = False


class Graph:
    """One workflow of a compiled graph document, ready to route events."""

    def __init__(self, document: dict[str, Any], *, workflow: str | None = None) -> None:
        """The main workflow of `document`; with `workflow`, that child workflow."""
        body = document if workflow is None else document["workflows"][workflow]
        self.document = document
        """The whole graph document, as the graph file holds it."""
        self.name: str = workflow or document["workflow"]
        self.checksum: str = checksum(document)
        self.structure: str = structure(document)
        self._schemas: dict[str, Any] = document.get("schemas", {})
        self._context: str | None = body.get("context")
        self._events: dict[str, dict[str, Any]] = body["events"]
        self._collect: dict[str, dict[str, Any]] = body.get("collect", {})
        self._locks = {
            name: LockSpec(name, parse_key(spec["key"]))
            for name, spec in cast("dict[str, dict[str, Any]]", body.get("locks", {})).items()
        }
        self._states = {
            name: _state(name, spec)
            for name, spec in cast("dict[str, dict[str, Any]]", body["states"]).items()
        }
        self._transitions = [
            _transition(spec) for spec in cast("list[dict[str, Any]]", body["transitions"])
        ]

    @property
    def workflows(self) -> list[str]:
        """The child workflows of the document, by name: those that parallel states run."""
        return list(cast("dict[str, Any]", self.document.get("workflows", {})))

    def child(self, workflow: str) -> Graph:
        """The graph of the child workflow `workflow` of the same document."""
        return Graph(self.document, workflow=workflow)

    @property
    def starts(self) -> list[TransitionSpec]:
        """START's transitions, in declaration order."""
        return [t for t in self._transitions if t.source == START]

    def state(self, name: str) -> StateSpec:
        return self._states[name]

    @property
    def states(self) -> Mapping[str, StateSpec]:
        """The workflow's states, by name."""
        return self._states

    def lock(self, name: str) -> LockSpec:
        """The workflow's lock `name`; `KeyError` when it has none of that name."""
        return self._locks[name]

    @property
    def locks(self) -> Mapping[str, LockSpec]:
        """The workflow's locks, by name."""
        return self._locks

    def declares(self, event: str) -> bool:
        """Whether the workflow declares `event`. Stateous's own events are not declared."""
        return event in self._events

    def collects(self, event: str) -> bool:
        """Whether the workflow has a collector for `event`: a declared event with
        `collect`, or one of Stateous's `COLLECTABLE` events that `flow.collect` names."""
        return event in self._collect or bool(self._events.get(event, {}).get("collect"))

    def collect_retries(self, event: str) -> int:
        """How many times a failed collector task of `event` is tried again."""
        found = self._collect.get(event) or self._events.get(event, {})
        return int(found.get("retries", 0))

    def candidates(self, state: str, event: str) -> list[TransitionSpec]:
        """The transitions an event can take from a state, in declaration order."""
        return [t for t in self._transitions if t.source == state and t.event == event]

    def into(self, state: str, event: str) -> str | None:
        """The context field that keeps the payload of `event` in `state`: for
        `joined`, the parallel state's `into`; else the event's `into`; or None."""
        if event == JOINED:
            return self._states[state].into
        found: str | None = self._events.get(event, {}).get("into")
        return found

    def payload_errors(self, event: str, payload: dict[str, Any] | None) -> list[str]:
        schema = self._events.get(event, {}).get("payload")
        if schema is None:
            return [] if not payload else [f"{event!r} carries no payload"]
        return self._errors(schema, payload if payload is not None else {})

    def context_errors(self, context: dict[str, Any]) -> list[str]:
        return [] if self._context is None else self._errors(self._context, context)

    def with_defaults(self, context: dict[str, Any]) -> dict[str, Any]:
        """The context, with each field that its schema gives a default filled in. The
        fields are in the order of the context model, then any other keys."""
        if self._context is None:
            return dict(context)
        return self._filled(self._context, context)

    def kept_payload(self, event: str, payload: dict[str, Any] | None) -> dict[str, Any]:
        """The payload of `event` as `into=` keeps it: with each field that its model
        gives a default filled in. A missing payload is an empty one, as the payload
        check reads it. `joined` has no model here: its payload is kept as it is."""
        schema: str | None = self._events.get(event, {}).get("payload")
        given = payload if payload is not None else {}
        return given if schema is None else self._filled(schema, given)

    def _filled(self, schema: str, value: dict[str, Any]) -> dict[str, Any]:
        properties = cast("dict[str, dict[str, Any]]", self._schemas[schema].get("properties", {}))
        filled = {name: spec["default"] for name, spec in properties.items() if "default" in spec}
        merged = {**filled, **value}
        ordered = {name: merged[name] for name in properties if name in merged}
        return {**ordered, **{key: value for key, value in merged.items() if key not in ordered}}

    def _errors(self, schema: str, value: Any) -> list[str]:
        validator = Draft202012Validator({"$ref": f"#/schemas/{schema}", "schemas": self._schemas})
        # jsonschema's stubs leave one overload of iter_errors untyped.
        errors: Iterable[ValidationError] = validator.iter_errors(value)  # pyright: ignore[reportUnknownMemberType]
        return [
            f"{'.'.join(str(p) for p in error.absolute_path) or schema}: {error.message}"
            for error in errors
        ]


def _state(name: str, spec: dict[str, Any]) -> StateSpec:
    return StateSpec(
        name=name,
        emits=tuple(spec.get("emits", ())),
        timeout=spec.get("timeout"),
        retries=spec.get("retries", 0),
        parallel=tuple(spec.get("parallel", ())),
        join=spec.get("join", "all"),
        inputs=tuple(spec.get("inputs", ())),
        into=spec.get("into"),
        same_holder_of=spec.get("same_holder_of"),
        on_silence=spec.get("on_silence", "retry"),
        run_limit=spec.get("run_limit"),
        quiet_after=spec.get("quiet_after"),
        holds=spec.get("holds"),
    )


def _transition(spec: dict[str, Any]) -> TransitionSpec:
    when = spec.get("when")
    return TransitionSpec(
        source=spec["from"],
        target=spec["to"],
        event=spec.get("on", STARTED),
        when=parse_guard(when) if when is not None else None,
        otherwise=spec.get("otherwise", False),
    )
