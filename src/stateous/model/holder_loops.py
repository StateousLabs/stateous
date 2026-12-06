"""The `holder_lost` loop rule, shared by the compiler and the graph file's loader."""

from __future__ import annotations

from collections.abc import Iterable, Iterator


def holder_lost_loops(order: list[str], edges: Iterable[tuple[str, str]]) -> Iterator[str]:
    """No cycle of `holder_lost` transitions (every target, guarded or not) passes only
    through states with `same_holder_of`: a released holder could make the token move
    without end. `order` holds the names of those states in declaration order; `edges`
    holds the `holder_lost` transitions as (source, target) names."""
    bound = set(order)
    after: dict[str, list[str]] = {name: [] for name in bound}
    for source, target in edges:
        if source in bound and target in bound:
            after[source].append(target)
    for index, first in enumerate(order):
        # Only the states declared at or after `first`: each cycle is found once, from
        # its earliest member.
        later = set(order[index:])
        cycle = _cycle_back_to(first, {n: [t for t in after[n] if t in later] for n in later})
        if cycle is not None:
            yield (
                f"state {first!r}: its holder_lost transitions can loop back through "
                f"same_holder_of states: {' -> '.join(cycle)}"
            )


def _cycle_back_to(first: str, after: dict[str, list[str]]) -> list[str] | None:
    """A path `first -> ... -> first` along `after`, or None."""
    seen: set[str] = set()
    paths: list[list[str]] = [[first]]
    while paths:
        path = paths.pop(0)
        for nxt in after[path[-1]]:
            if nxt == first:
                return [*path, first]
            if nxt not in seen:
                seen.add(nxt)
                paths.append([*path, nxt])
    return None
