"""What the control plane shows about holders and locks: read-only, frozen values."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal


@dataclass(frozen=True)
class TaskRef:
    """One task that a holder has: claimed, waiting, or reserved for it."""

    task: int
    token: str
    """The token's id, as a caller sees it."""
    state: str
    """The state, as a claim names it (`<workflow>/<state>` for a child token)."""
    status: Literal["claimed", "waiting", "reserved"]
    attempt: int

    def to_json(self) -> dict[str, Any]:
        """The task as the HTTP API sends it."""
        return {
            "task": self.task,
            "token": self.token,
            "state": self.state,
            "status": self.status,
            "attempt": self.attempt,
        }


@dataclass(frozen=True)
class Holder:
    """A holder of tasks, as the control plane sees it now."""

    holder: str
    last_contact: datetime | None
    """The time of the holder's last claim, heartbeat, report, note or memory call, over
    all scopes. None: the holder never made contact."""
    quiet: bool
    """True when a listed task is past its state's `quiet_after` (or the plane's)."""
    tasks: list[TaskRef] = field(default_factory=list[TaskRef])

    def to_json(self) -> dict[str, Any]:
        """The holder as the HTTP API sends it: the contact in ISO 8601 with `Z`."""
        contact = self.last_contact
        return {
            "holder": self.holder,
            "last_contact": (
                None
                if contact is None
                else contact.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z")
            ),
            "quiet": self.quiet,
            "tasks": [task.to_json() for task in self.tasks],
        }


@dataclass(frozen=True)
class ReleaseAll:
    """What `release_all` did, as token ids."""

    released: tuple[str, ...] = ()
    """Tokens that `holder_lost` was fired at (held, at a paused token)."""
    skipped: tuple[str, ...] = ()
    """Tokens whose current state has no transition on `holder_lost`: left as they are."""
    refused: tuple[str, ...] = ()
    """Tokens that the authorizer refused `release`: left as they are."""

    def to_json(self) -> dict[str, Any]:
        """The result as the HTTP API sends it."""
        return {
            "released": list(self.released),
            "skipped": list(self.skipped),
            "refused": list(self.refused),
        }


@dataclass(frozen=True)
class LockState:
    """One lock key, as the control plane sees it now: who holds it, and who waits."""

    name: str
    key: str
    holder_token: str | None
    """The token that holds the lock; None: nobody holds it."""
    queue: list[str] = field(default_factory=list[str])
    """The tokens that wait for it, first in line first."""

    def to_json(self) -> dict[str, Any]:
        """The lock as the HTTP API sends it."""
        return {
            "name": self.name,
            "key": self.key,
            "holder_token": self.holder_token,
            "queue": list(self.queue),
        }
