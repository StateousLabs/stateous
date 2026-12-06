# deploys/app.py
import os
from collections.abc import Mapping
from pathlib import Path

from stateous import ControlPlane, Limit

GRAPH = Path(__file__).parent / "build" / "deploys.json"


def capacity(caller: object, labels: Mapping[str, str]) -> list[Limit]:
    """At most two deploys at once for an organisation. A claim names its organisation
    with the label `org`; a claim without it has no limit."""
    org = labels.get("org")
    if org is None:
        return []
    return [Limit(f"org:{org}", 2, labels={"org": org}, states=("deploying",))]


def build(database: str, **options: object) -> ControlPlane:
    """The control plane of the example over `database`. `options` go to `ControlPlane`."""
    return ControlPlane(GRAPH, database=database, migrate=True, capacity=capacity, **options)  # pyright: ignore[reportArgumentType]


def plane() -> ControlPlane:
    """For `stateous serve --app app:plane`. The database is in the variable
    `STATEOUS_EXAMPLE_DB`; the default is `deploys.db` in the working folder."""
    default = f"sqlite:///{(Path.cwd() / 'deploys.db').as_posix()}"
    return build(os.environ.get("STATEOUS_EXAMPLE_DB", default))
