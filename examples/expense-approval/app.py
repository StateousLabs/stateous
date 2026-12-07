# expense-approval/app.py
from collections.abc import Mapping
from pathlib import Path

from stateous import ControlPlane, Target
from stateous.control.access import Action

GRAPH = Path(__file__).parent / "build" / "expense-approval.json"


def authorize(caller: object, action: Action, labels: Mapping[str, str], target: Target) -> bool:
    """Only finance may fire `paid`. Everything else is allowed. The check reads the event
    that is fired: `target.event`. A `paid` with no caller is refused too."""
    if action == "fire" and target.event == "paid":
        return caller == "finance"
    return True


def build(database: str, **options: object) -> ControlPlane:
    """The control plane of the example over `database`. `options` go to `ControlPlane`.
    It is for the tests: `stateous serve` runs the graph file and no authorizer."""
    return ControlPlane(GRAPH, database=database, migrate=True, authorize=authorize, **options)  # pyright: ignore[reportArgumentType]
