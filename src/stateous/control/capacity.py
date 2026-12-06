"""Hard capacity (F9): `Limit`, the most tasks counted at once, checked inside a claim's
transaction so that it is never exceeded, however many claims run at the same time."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, cast

from stateous.control.errors import InvalidArgument
from stateous.control.scope import scope_digest

MAX_LIMIT_KEY = 256
"""The most characters in a limit's key."""

COUNTINGS = ("claimed", "held")

CAPACITY_LOCK = "capacity:"
"""The start of the name of a capacity lock: `capacity:<scope digest>/<limit key>`."""


@dataclass(frozen=True)
class Limit:
    """At most `max` tasks counted at once. Limits that share a `key` share one count, so
    they must carry the same `labels`, `states`, `per_holder` and `counting`."""

    key: str
    """1 to 256 characters; names the limit, for example `"sub:ACME"`."""
    max: int
    """The most tasks counted at once; 0 or more."""
    labels: Mapping[str, str] = field(default_factory=dict[str, str])
    """Count only tasks whose token has these labels."""
    states: tuple[str, ...] | None = None
    """Count only tasks of these claim names (`<state>`, `<workflow>/<state>`,
    `@event:<name>`); None: all."""
    per_holder: bool = False
    """Count only tasks whose holder is the claim's holder."""
    counting: Literal["claimed", "held"] = "claimed"
    """`claimed`: tasks in status claimed; `held`: claimed, waiting or reserved."""

    def matches(self, claim_name: str, labels: Mapping[str, str]) -> bool:
        """Whether a task of this claim name, whose token has `labels`, is counted by
        this limit."""
        if self.states is not None and claim_name not in self.states:
            return False
        return all(labels.get(key) == value for key, value in self.labels.items())

    def shape(self) -> tuple[Any, ...]:
        """What limits of one key must share."""
        return (
            tuple(sorted(self.labels.items())),
            None if self.states is None else tuple(sorted(self.states)),
            self.per_holder,
            self.counting,
        )


Capacity = Callable[[object, Mapping[str, str]], Sequence[Limit]]
"""`capacity(caller, labels)`: the limits of one claim, from its caller and labels."""


def checked_limits(limits: Sequence[Limit]) -> list[Limit]:
    """`limits` as a list, each limit well formed and those of one key alike; else
    `InvalidArgument`."""
    shapes: dict[str, tuple[Any, ...]] = {}
    for limit in limits:
        _check(limit)
        shape = limit.shape()
        if shapes.setdefault(limit.key, shape) != shape:
            raise InvalidArgument(
                f"the limits of the key {limit.key!r} disagree: limits that share a key "
                "carry the same labels, states, per_holder and counting"
            )
    return list(limits)


def _check(limit: object) -> None:
    if not isinstance(limit, Limit):
        raise InvalidArgument("capacity gives Limit objects")
    key = cast("Any", limit.key)
    if not isinstance(key, str) or not 1 <= len(key) <= MAX_LIMIT_KEY:
        raise InvalidArgument(f"a limit's key is a string of 1 to {MAX_LIMIT_KEY} characters")
    ceiling = cast("Any", limit.max)
    if isinstance(ceiling, bool) or not isinstance(ceiling, int) or ceiling < 0:
        raise InvalidArgument(f"the limit {key!r} has a max that is not an integer of 0 or more")
    if limit.counting not in COUNTINGS:
        raise InvalidArgument(
            f"the limit {key!r} counts 'claimed' or 'held', not {limit.counting!r}"
        )
    if not isinstance(cast("Any", limit.per_holder), bool):
        raise InvalidArgument(f"the limit {key!r} has a per_holder that is not true or false")
    labels = cast("Any", limit.labels)
    if not isinstance(labels, Mapping) or not all(
        isinstance(k, str) and isinstance(v, str)
        for k, v in cast("Mapping[Any, Any]", labels).items()
    ):
        raise InvalidArgument(f"the limit {key!r} has labels that are not string pairs")
    states = cast("Any", limit.states)
    if states is not None and (
        not isinstance(states, tuple)
        or not all(isinstance(name, str) for name in cast("tuple[Any, ...]", states))
    ):
        raise InvalidArgument(f"the limit {key!r} has states that are not a tuple of names or None")


def capacity_lock_name(limit: Limit, scope_keys: Sequence[str]) -> str:
    """The name of the limit's lock: `capacity:<scope digest>/<key>`. The digest is of
    the limit's labels when they hold every scope key, else empty."""
    own = {key: limit.labels[key] for key in scope_keys if key in limit.labels}
    digest = scope_digest(own) if scope_keys and len(own) == len(scope_keys) else ""
    return f"{CAPACITY_LOCK}{digest}/{limit.key}"
