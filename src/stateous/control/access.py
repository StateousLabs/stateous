"""Who may do what: the actions that a developer's authorizer decides on.

Stateous never knows what a user, a tenant or a plan is. Each call of a control plane
gives the authorizer the caller (an opaque value from the transport, for example a
user id that a gateway checked), the action, and the labels of the tokens it touches.
The authorizer answers True or False."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Literal

Action = Literal[
    "claim", "report", "heartbeat", "note", "memory",
    "start", "fire", "pause", "resume", "cancel", "purge", "read", "release",
    "reset_counts",
]  # fmt: skip
"""What a caller does: a supervisor's call, a token's start or steering, its purge, a read,
the release of a holder, or the reset of a token's event counts."""

Authorize = Callable[[object, Action, Mapping[str, str]], bool]
"""The developer's function: `authorize(caller, action, labels)`. True allows."""

HolderOf = Callable[[object, str], str]
"""The developer's function: `holder_of(caller, supervisor)` returns the holder of the
call: 1 to 128 characters from `[A-Za-z0-9._:-]`."""
