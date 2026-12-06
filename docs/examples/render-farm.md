# Example: render-farm

## What it shows

This example renders frames on volunteers' machines, then packages them on the same machine. Machines go offline and come back. Teams share one control plane, and never see each other's jobs.

It uses these features of Stateous:

| Feature | Where | What it does here |
|---|---|---|
| [Same holder](../concepts/holders.md) | `same_holder_of=rendering` on `packaging` | The package is made on the machine that rendered the frames. |
| [Silence is not a failure](../concepts/holders.md#silence-is-not-a-failure) | `on_silence="wait"` on `rendering` | A machine that goes away keeps its render. The failures stay the same. |
| [Presence, release](../concepts/holders.md#release-a-holder) | `quiet_after="10m"`, `release_holder` | A quiet machine is released, with a deadline, and another machine goes on. |
| [Collector](../concepts/collector.md) | `shard.collect("holder_quiet")` | Another machine writes a note and sets a reminder. The shard does not move. |
| [Authorizer target](../concepts/tenancy.md) | `authorize` in `app.py` | Only the owner of a machine may release its claim. |
| [Labels and scope](../concepts/tenancy.md) | `scope=["team"]` | A team never sees the jobs of another team. |
| [Parallel states](../concepts/parallel.md) | `render`, `join="all"` | A job runs its shard as a child token. |
| [Memory](../concepts/context-notes-memory.md#the-memory) | `ctx.memory` in `rendering` | A machine that comes back, or the next machine, goes on from the last frame. |

There is no agent, no git and no real renderer. The routines only say what they would do, so the example runs anywhere.

## The flow

The job `render-farm` has one state, `render`. It runs the workflow `shard` as a child token.

```mermaid
flowchart TD
    subgraph job["render-farm"]
        render["render (parallel, join all)"] -->|joined| finish
    end
    subgraph shard["shard"]
        rendering -->|rendered| packaging
        packaging -->|packaged| done
        rendering -->|holder_lost| rendering
        packaging -->|holder_lost| rendering
    end
    render -.->|starts| shard
```

The state `rendering` has `on_silence="wait"`. A machine that stops sending heartbeats does not fail the task. The task is kept for that machine, and it keeps its memory.

The state `packaging` has `same_holder_of=rendering`. Its task is kept for the machine that rendered the frames, because the frames are on that machine.

A machine that is quiet for 10 minutes raises `holder_quiet`. The shard has no transition on it, so the collector takes it. Another machine of the team runs a handler, writes a note, and sets a reminder for an hour later.

An operator can release a lost machine at a time. Then `holder_lost` sends the shard back to `rendering`, open to every machine. The frames in the memory stay.

## The workflow

`schemas.py` holds the two contexts. `flow.py` holds the workflows `shard` and `render-farm`.

```python
# render-farm/schemas.py
from pydantic import BaseModel


class Job(BaseModel):
    team: str  # the team that owns the job; also the label `team` of the token
    job: str
    frames: int = 4  # how many frames each shard renders


class Shard(BaseModel):
    team: str
    job: str
    frames: int
    rendered: int = 0  # frames that the machine has rendered
    package: str | None = None  # the file that the same machine made from them
```

```python
# render-farm/flow.py
from stateous import END, START, Workflow

from schemas import Job, Shard

# One shard of a job: a volunteer's machine renders its frames, then packages them.
shard = Workflow("shard", context=Shard)

# A machine may go quiet for hours. Its render waits for it, and keeps its memory.
rendering = shard.state("rendering", retries=1, on_silence="wait", quiet_after="10m")
packaging = shard.state("packaging", same_holder_of=rendering)

rendered = shard.event("rendered")
packaged = shard.event("packaged")
remind = shard.event("remind", collect=True)  # a reminder; it moves nothing

shard.transition(START, rendering)
shard.transition(rendering, packaging, on=rendered)
shard.transition(packaging, END, on=packaged)

# An operator releases a lost machine: the render goes to any machine, and the frames
# that are in its memory stay. A package whose machine is lost is rendered again.
shard.transition(rendering, rendering, on="holder_lost")
shard.transition(packaging, rendering, on="holder_lost")

# A quiet machine moves nothing. A collector task, which another machine takes,
# writes a note and sets a reminder.
shard.collect("holder_quiet")

# A job renders its shard, and is done when the shard has ended.
flow = Workflow("render-farm", context=Job)
render = flow.state("render", parallel=[shard], join="all", inputs=["team", "job", "frames"])

flow.transition(START, render)
flow.transition(render, END, on="joined")
```

## The control plane

`app.py` sets three things. The scope is `team`: a job and its shard belong to a team, and a caller sees only its own team. The authorizer lets only the owner of a machine release its claim. The header `x-machine-owner` names the caller of each HTTP request.

```python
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
```

The holder of a machine is its supervisor's name, here `machine-a`. `OWNERS` says whose machine it is. For `release`, `target.holder` is the holder of the token's task. So `OWNERS[target.holder] == caller` is true only for the owner.

`plane()` returns `Serve(plane, caller=owner_of)`, so `stateous serve --app app:plane` reads the caller from the header. `build()` is for tests: they pass a database and any option of `ControlPlane`, for example a clock.

!!! warning "The header is not security"
    Anyone who can reach the port can write `x-machine-owner: alice`. A real deployment puts a gateway in front of the control plane. The gateway authenticates the person, and sets or removes this header itself. A request with no header is the service itself: it sees all teams, and it can release nothing.

## The routines

The supervisor's folder holds one file for each state that runs on a machine, one for each collector, and `contract.py`, which `stateous init supervisor` writes. The parent state `render` has no routine. This is `rendering`:

```python
# render-farm-supervisor/shard_rendering.py
from stateous import on_state

from contract import ShardContext, events, states  # generated


@on_state(states.shard.rendering)
def render(ctx: ShardContext) -> events.shard.rendered:
    """Render the frames of the shard. The memory keeps the last frame that is done, so
    the machine that comes back, or the next machine after a release, goes on from there.
    This example only says what it would render."""
    done = int(ctx.memory.get("frames", 0))
    if done:
        ctx.note(f"{ctx['job']}: resumed after frame {done} of {ctx['frames']}")
    for frame in range(done + 1, ctx["frames"] + 1):
        ctx.memory["frames"] = frame  # render the frame, then remember it
    ctx["rendered"] = ctx["frames"]
    del ctx.memory["frames"]  # the frames are on this machine: a new render starts again
    ctx.note(f"{ctx['job']}: rendered {ctx['frames']} frames")
    return events.shard.rendered()
```

The routine writes the frame number to its memory after each frame. A second attempt reads it, and goes on after that frame. At the end, it deletes the key: the frames are on this machine, and a render that starts again starts from the first frame.

This is the collector of `holder_quiet`. It runs on another machine of the team. It returns `None`, so the shard stays where it is:

```python
# render-farm-supervisor/collect_shard_holder_quiet.py
from stateous import on_event

from contract import HolderQuiet, ShardContext, events  # generated


@on_event(events.shard.holder_quiet)
def holder_quiet(ctx: ShardContext, payload: HolderQuiet) -> None:
    """A machine of this shard is quiet. Say so, and ask for a reminder in an hour.
    This is a collector: another machine runs it, and the shard does not move."""
    ctx.note(f"{payload.holder} has been quiet since {payload.since}")
    ctx.schedule(events.shard.remind, after="1h")
```

The reminder is the event `remind`, which the shard declares with `collect=True`. A second collector writes its note.

## Run it

Start the control plane from the example's folder. `--app` puts the working folder first on the import path, so the module is `app`:

```bash
cd examples/render-farm
stateous serve --app app:plane
```

The database is in `STATEOUS_EXAMPLE_DB`. The default is `render-farm.db` in the working folder.

Then start a supervisor from the root of the repository. Its `stateous.yaml` gives the name `machine-a` and the label `team: north`:

```bash
stateous supervise examples/render-farm-supervisor
```

Start a job for the team `north`. A request with no header is the service itself, and the label gives the scope:

```bash
stateous token start JOB-1 '{"team": "north", "job": "JOB-1"}' --label team=north
stateous token show JOB-1.render.1.shard
```

The machine renders four frames, packages them, and the job ends.

## A machine goes away

Stop the supervisor in the middle of a render. Its heartbeats stop, and its lease ends. The shard stays in `rendering`, and its task waits for `machine-a`. The history shows `task_silent`. After 10 minutes, a second machine records `holder_quiet` as a note.

Start `machine-a` again. It claims the same task, reads its memory, and goes on after the last frame. The history shows `resumed after frame N`, and the failures have not grown.

## An owner releases a lost machine

If `machine-a` does not come back, its owner releases it. The owner gives a time, so the machine has a while to return:

```bash
curl -X POST http://127.0.0.1:8080/tokens/JOB-1.render.1.shard/release \
  -H 'x-machine-owner: alice' -H 'content-type: application/json' \
  -d '{"at": "2026-12-07T12:00:00Z"}'
```

At that time, `holder_lost` sends the shard to `rendering` again, and any machine of the team can take it. The memory is there, so it goes on after the last frame. A teammate such as `bob`, another team, or a request with no header gets 403 or 404, and nothing changes.

## What the tests check

`tests/examples/test_render_farm.py` runs the example in one process, with a clock that it moves. It checks these points:

- The committed graph file and contract are current.
- A job renders its shard, and the same machine packages it, while another machine competes.
- A quiet machine gets a note and a reminder from another machine, and the shard does not move.
- A machine that comes back resumes from its memory, with no new failure.
- An owner releases a lost machine with a deadline, and the next machine goes on from the memory.
- Only the owner of a machine may release its claim.
- Teams never see each other's jobs.
- `stateous serve --app app:plane` answers `/health` from the example's folder.
- Over HTTP, the owner may release a claim, and another caller gets 403.

## See also

- [Holders](../concepts/holders.md): `same_holder_of`, `on_silence`, presence and release.
- [The event collector](../concepts/collector.md): `holder_quiet` and `@on_event`.
- [Tenancy](../concepts/tenancy.md): scope, the authorizer and its target.
- [Parallel and nested work](../concepts/parallel.md): the parallel state.
- [Embed a control plane](../how-to/embed-a-control-plane.md): `serve --app` and `Serve`.
- [Run supervisors](../how-to/run-supervisors.md): the supervisor's folder and `stateous.yaml`.
