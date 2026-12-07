# render-farm/app.py
import os
from collections.abc import Mapping
from pathlib import Path

from starlette.requests import Request

from stateous import ALL_SCOPES, ControlPlane, Forbidden, Serve, Target
from stateous.control.access import Action
from stateous.control.scope import AllScopes

GRAPH = Path(__file__).parent / "build" / "render-farm.json"

# A machine is a supervisor, and its holder is its name. Its owner is a person.
OWNERS = {"machine-a": "alice", "machine-b": "bob", "machine-c": "carol"}
TEAMS = {"alice": "north", "bob": "north", "carol": "south"}


NO_OWNER = ""
"""The caller of an HTTP request that has no owner header. It is no one."""


def scope_of(caller: object) -> Mapping[str, str] | AllScopes | None:
    """A job belongs to a team, and so does the person who calls. A call with no caller
    (None) is the service itself, in process: it sees all teams. An HTTP request never
    is: it has the owner of the header, or `NO_OWNER`. No owner, and an owner that is not
    known, are `Forbidden`: nothing is shown to them and nothing changes."""
    if caller is None:
        return ALL_SCOPES
    if caller == NO_OWNER:
        raise Forbidden("send the header x-machine-owner with the name of an owner")
    if str(caller) not in TEAMS:
        raise Forbidden(f"{caller} is not a known owner")
    return {"team": TEAMS[str(caller)]}


def authorize(caller: object, action: Action, labels: Mapping[str, str], target: Target) -> bool:
    """Only the owner of a machine may release its claim, one token's or all of them
    (release-all asks once, first, with `target.holder` set and `target.token` None).
    Everything else is allowed."""
    if action == "release":
        return target.holder in OWNERS and OWNERS[target.holder] == caller
    return True


def holder_of(caller: object, supervisor: str) -> str:
    """The holder of a call is the machine that makes it, and a machine belongs to its
    owner. So a caller may use only the names of its own machines. A call with no caller
    is the service itself, in process: the holder is the supervisor name."""
    if caller == NO_OWNER:
        raise Forbidden("send the header x-machine-owner with the name of an owner")
    if caller is not None and OWNERS.get(supervisor) != caller:
        raise Forbidden(f"{supervisor} is not a machine of {caller}")
    return supervisor


def owner_of(request: Request) -> object:
    """The caller of an HTTP request: the owner that the header `x-machine-owner` names,
    or `NO_OWNER`, never None. This is not security. A real deployment puts a gateway in
    front that authenticates the person, and sets or removes this header itself."""
    return request.headers.get("x-machine-owner", NO_OWNER)


def build(database: str, **options: object) -> ControlPlane:
    """The control plane of the example over `database`. `options` go to `ControlPlane`."""
    return ControlPlane(
        GRAPH,
        database=database,
        migrate=True,
        scope=["team"],
        scope_of=scope_of,
        authorize=authorize,
        holder_of=holder_of,
        quiet_after=os.environ.get("RENDER_FARM_QUIET_AFTER", "10m"),
        **options,  # pyright: ignore[reportArgumentType]
    )


def plane() -> Serve:
    """For `stateous serve --app app:plane`. The database is in the variable
    `STATEOUS_EXAMPLE_DB`; the default is `render-farm.db` in the working folder."""
    default = f"sqlite:///{(Path.cwd() / 'render-farm.db').as_posix()}"
    return Serve(build(os.environ.get("STATEOUS_EXAMPLE_DB", default)), caller=owner_of)
