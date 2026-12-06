# render-farm/app.py
import os
from collections.abc import Mapping
from pathlib import Path

from starlette.requests import Request

from stateous import ALL_SCOPES, ControlPlane, Serve, Target
from stateous.control.access import Action
from stateous.control.scope import AllScopes

GRAPH = Path(__file__).parent / "build" / "render-farm.json"

# A machine is a supervisor, and its holder is its name. Its owner is a person.
OWNERS = {"machine-a": "alice", "machine-b": "bob", "machine-c": "carol"}
TEAMS = {"alice": "north", "bob": "north", "carol": "south"}


def scope_of(caller: object) -> Mapping[str, str] | AllScopes | None:
    """A job belongs to a team, and so does the person who calls. A call with no caller
    is the service itself, for example a supervisor or the CLI, and sees all teams."""
    if caller is None:
        return ALL_SCOPES
    return {"team": TEAMS[str(caller)]} if str(caller) in TEAMS else None


def authorize(caller: object, action: Action, labels: Mapping[str, str], target: Target) -> bool:
    """Only the owner of a machine may release its claim. Everything else is allowed."""
    if action == "release":
        return target.holder in OWNERS and OWNERS[target.holder] == caller
    return True


def owner_of(request: Request) -> object:
    """The caller of an HTTP request: the owner that the header `x-machine-owner` names.
    This is not security. A real deployment puts a gateway in front that authenticates
    the person, and sets or removes this header itself."""
    return request.headers.get("x-machine-owner")


def build(database: str, **options: object) -> ControlPlane:
    """The control plane of the example over `database`. `options` go to `ControlPlane`."""
    return ControlPlane(
        GRAPH,
        database=database,
        migrate=True,
        scope=["team"],
        scope_of=scope_of,
        authorize=authorize,
        **options,  # pyright: ignore[reportArgumentType]
    )


def plane() -> Serve:
    """For `stateous serve --app app:plane`. The database is in the variable
    `STATEOUS_EXAMPLE_DB`; the default is `render-farm.db` in the working folder."""
    default = f"sqlite:///{(Path.cwd() / 'render-farm.db').as_posix()}"
    return Serve(build(os.environ.get("STATEOUS_EXAMPLE_DB", default)), caller=owner_of)
