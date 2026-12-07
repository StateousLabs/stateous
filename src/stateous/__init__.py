"""Stateous: a process as a graph of states.

A control plane keeps every token of it durable and decides each next state. A
supervisor, on any computer, does the work and reports what happened. Everything
a user imports comes from here.

The names of the control plane (`ControlPlane`, its errors and its results) load
when they are first used. So a routine that imports `on_state` does not load the
database libraries.
"""

from importlib import import_module
from typing import TYPE_CHECKING, Any

from stateous.client import Client
from stateous.model.branches import Branch, Branches
from stateous.model.context import Context
from stateous.model.contract import OutcomeError, StateRef, on_event, on_state
from stateous.model.events import Occurrence
from stateous.model.workflow import END, START, Workflow

if TYPE_CHECKING:
    from stateous.control.access import Target
    from stateous.control.api import Serve
    from stateous.control.capacity import Limit
    from stateous.control.engine import Fired, HistoryEntry, Purged, Token
    from stateous.control.errors import (
        AttemptOver,
        ChildToken,
        ControlPlaneError,
        EventNotAllowed,
        Forbidden,
        GraphConflict,
        HoldLost,
        InvalidArgument,
        InvalidContext,
        InvalidPayload,
        InvalidTokenId,
        NoHolder,
        NoHolderLost,
        NoticesOff,
        ScopeConflict,
        TaskNotFound,
        TaskNotHeld,
        TokenLive,
        TokenNotActive,
        TokenNotFound,
    )
    from stateous.control.notices import Notice, NoticeKind
    from stateous.control.plane import ControlPlane
    from stateous.control.scope import ALL_SCOPES
    from stateous.control.store.errors import DatabaseHeld, ForeignDatabase, SchemaNotReady
    from stateous.control.views import Holder, LockState, ReleaseAll, TaskRef
    from stateous.supervisor.run import supervise

_LAZY: dict[str, str] = {
    "ControlPlane": "stateous.control.plane",
    "ALL_SCOPES": "stateous.control.scope",
    "Fired": "stateous.control.engine",
    "HistoryEntry": "stateous.control.engine",
    "Purged": "stateous.control.engine",
    "Token": "stateous.control.engine",
    "Notice": "stateous.control.notices",
    "NoticeKind": "stateous.control.notices",
    "DatabaseHeld": "stateous.control.store.errors",
    "ForeignDatabase": "stateous.control.store.errors",
    "SchemaNotReady": "stateous.control.store.errors",
    "supervise": "stateous.supervisor.run",
    "Holder": "stateous.control.views",
    "Limit": "stateous.control.capacity",
    "Serve": "stateous.control.api",
    "Target": "stateous.control.access",
    "TaskRef": "stateous.control.views",
    "ReleaseAll": "stateous.control.views",
    "LockState": "stateous.control.views",
    **{
        name: "stateous.control.errors"
        for name in (
            "AttemptOver",
            "ChildToken",
            "ControlPlaneError",
            "EventNotAllowed",
            "Forbidden",
            "GraphConflict",
            "HoldLost",
            "InvalidArgument",
            "InvalidContext",
            "InvalidPayload",
            "InvalidTokenId",
            "NoHolder",
            "NoHolderLost",
            "NoticesOff",
            "ScopeConflict",
            "TaskNotFound",
            "TaskNotHeld",
            "TokenLive",
            "TokenNotActive",
            "TokenNotFound",
        )
    },
}


def __getattr__(name: str) -> Any:
    """Load a name of the control plane when it is first used."""
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module 'stateous' has no attribute {name!r}")
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """The public names, also those that load when first used."""
    return sorted(set(globals()) | set(__all__))


__all__ = [
    "ALL_SCOPES",
    "END",
    "START",
    "AttemptOver",
    "Branch",
    "Branches",
    "ChildToken",
    "Client",
    "Context",
    "ControlPlane",
    "ControlPlaneError",
    "DatabaseHeld",
    "EventNotAllowed",
    "Fired",
    "Forbidden",
    "ForeignDatabase",
    "GraphConflict",
    "HistoryEntry",
    "HoldLost",
    "Holder",
    "InvalidArgument",
    "InvalidContext",
    "InvalidPayload",
    "InvalidTokenId",
    "Limit",
    "LockState",
    "NoHolder",
    "NoHolderLost",
    "Notice",
    "NoticeKind",
    "NoticesOff",
    "Occurrence",
    "OutcomeError",
    "Purged",
    "ReleaseAll",
    "SchemaNotReady",
    "ScopeConflict",
    "Serve",
    "StateRef",
    "Target",
    "TaskNotFound",
    "TaskNotHeld",
    "TaskRef",
    "Token",
    "TokenLive",
    "TokenNotActive",
    "TokenNotFound",
    "Workflow",
    "on_event",
    "on_state",
    "supervise",
]
