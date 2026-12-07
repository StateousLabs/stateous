"""Who may do what: the actions that a developer's authorizer decides on.

Stateous never knows what a user, a tenant or a plan is. Each call of a control plane
gives the authorizer the caller (an opaque value from the transport, for example a
user id that a gateway checked), the action, and the labels of the tokens it touches.
The authorizer answers True or False."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

Action = Literal[
    "claim", "report", "heartbeat", "note", "memory",
    "start", "fire", "pause", "resume", "cancel", "purge", "read", "release",
    "reset_counts",
]  # fmt: skip
"""What a caller does: a supervisor's call, a token's start or steering, its purge, a read,
the release of a holder, or the reset of a token's event counts."""


@dataclass(frozen=True)
class Target:
    """What a call acts on, for a four-parameter authorizer. A field is None (or empty)
    when the action has no such thing."""

    token: str | None = None
    """The token the call acts on or whose task it acts on; None for `claim`."""
    state: str | None = None
    """The token's state; for a task action, the task's state (`@event:<name>` for a
    collector task). None for `start`, `purge` and a list read."""
    holder: str | None = None
    """The holder of the token's current task (claimed, waiting or reserved), else None."""
    caller_holder: str | None = None
    """`holder_of(caller, supervisor)`, for claim, heartbeat, report, note and memory."""
    states: tuple[str, ...] = ()
    """`claim`: the states, and `@event:` names, that the claim asks for."""
    event: str | None = None
    """`fire`: the event's name."""
    events: tuple[str, ...] = ()
    """`reset_counts`: the event names."""


Authorize3 = Callable[[object, Action, Mapping[str, str]], bool]
"""The 0.6 form: `authorize(caller, action, labels)`. True allows."""

Authorize4 = Callable[[object, Action, Mapping[str, str], Target], bool]
"""`authorize(caller, action, labels, target)`. True allows."""

Authorize = Authorize3 | Authorize4
"""The developer's function, with three or four parameters. The control plane reads
the number of parameters once, when it is made; any other number is a `TypeError`."""

HolderOf = Callable[[object, str], str]
"""The developer's function: `holder_of(caller, supervisor)` returns the holder of the
call: 1 to 128 characters from `[A-Za-z0-9._:-]`."""
