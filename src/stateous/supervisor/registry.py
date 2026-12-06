"""Finding the routines: functions marked `@on_state`.

The decorator only sets a mark. Nothing registers itself on import. The
supervisor imports every module of its folder and keeps the marked functions."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

from stateous.model.contract import (
    StateRef,
    claim_name,
    collected_event,
    implementation_of,
)
from stateous.model.events import Occurrence

Routine = Callable[..., Any]
"""A function marked `@on_state` (it takes `ctx`) or `@on_event` (it takes `ctx` and
the event's payload): `def` or `async def`."""


class RegistryError(ValueError):
    """The routines found do not make sense together."""


@dataclass
class Registry:
    routines: dict[str, Routine] = field(default_factory=dict[str, Routine])
    """The routine of each state, by state name."""
    states: dict[str, StateRef[Any]] = field(default_factory=dict[str, StateRef[Any]])
    """The contract's `StateRef` of each state, by state name."""

    collectors: dict[str, Routine] = field(default_factory=dict[str, Routine])
    """The collector of each event, by claim name (`@event:<name>`)."""
    events: dict[str, type[Occurrence[Any]]] = field(
        default_factory=dict[str, type[Occurrence[Any]]]
    )
    """The contract's event class of each collector, by claim name."""

    @property
    def served(self) -> list[str]:
        """The claim names this registry has routines and collectors for: the states,
        then `@event:<name>` for each collected event."""
        return [*self.routines, *self.collectors]

    @classmethod
    def from_modules(cls, modules: Iterable[ModuleType]) -> Registry:
        registry = cls()
        seen: set[int] = set()
        for module in modules:
            for value in vars(module).values():
                if not callable(value) or id(value) in seen:
                    continue
                state = implementation_of(value)
                event = collected_event(value)
                if state is None and event is None:
                    continue
                seen.add(id(value))
                if state is not None:
                    registry._add(state, value)
                if event is not None:
                    registry._add_collector(event, value)
        return registry

    @classmethod
    def discover(cls, folder: Path) -> Registry:
        """Import every module in `folder` (not those whose names start with `_`) and
        collect the marked functions.

        The folder stays first on the import path: routines import the generated
        `contract` and their own helpers from it while they run. A module of the
        same name already imported from another folder is forgotten first."""
        folder = folder.resolve()
        if str(folder) in sys.path:
            sys.path.remove(str(folder))
        sys.path.insert(0, str(folder))
        paths = sorted(p for p in folder.glob("*.py") if not p.stem.startswith("_"))
        for path in paths:
            loaded = sys.modules.get(path.stem)
            where = getattr(loaded, "__file__", None)
            if loaded is not None and (where is None or Path(where).resolve().parent != folder):
                del sys.modules[path.stem]
        return cls.from_modules([importlib.import_module(path.stem) for path in paths])

    def _add(self, state: StateRef[Any], routine: Routine) -> None:
        if state.name in self.routines:
            first = where_of(self.routines[state.name])
            raise RegistryError(f"{state.name!r} has two routines: {first} and {where_of(routine)}")
        self.routines[state.name] = routine
        self.states[state.name] = state

    def _add_collector(self, event: type[Occurrence[Any]], routine: Routine) -> None:
        claim = claim_name(event)
        if claim in self.collectors:
            first = where_of(self.collectors[claim])
            raise RegistryError(f"{claim!r} has two collectors: {first} and {where_of(routine)}")
        self.collectors[claim] = routine
        self.events[claim] = event


def where_of(routine: Routine) -> str:
    name = getattr(routine, "__qualname__", None) or repr(routine)
    return f"{getattr(routine, '__module__', '?')}.{name}"
