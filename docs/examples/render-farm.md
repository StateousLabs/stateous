# Example: render-farm

## What it shows

This example renders frames on volunteers' machines, then packages them on the same machine. A job has two shards, which run as child tokens. Machines go offline and come back. Teams share one control plane, and never see each other's jobs.

It uses these features of Stateous:

| Feature | Where | What it does here |
|---|---|---|
| [Same holder](../concepts/holders.md) | `same_holder_of=rendering` on `packaging` | A shard is packaged on the machine that rendered its frames. |
| [Silence is not a failure](../concepts/holders.md#silence-is-not-a-failure) | `on_silence="wait"` on `rendering` | A machine that goes away keeps its render. The failures stay the same. |
| [Presence](../concepts/holders.md#presence-is-the-holder-still-there) | `quiet_after` of the control plane, 10 minutes | A machine that makes no contact for 10 minutes is quiet. When it makes contact again, it is back. |
| [Collector](../concepts/collector.md) | `shard.collect("holder_quiet")`, `shard.collect("holder_back")` | Another machine writes a note when a machine is quiet, and sets a reminder. A note says when it is back. The shard does not move. |
| [Release](../concepts/holders.md#release-a-holder) | `release_holder` with `at` | The owner of a lost machine releases it at a time. Another machine goes on. |
| [Authorizer target](../concepts/tenancy.md) | `authorize` in `app.py` | Only the owner of a machine may release its claim. |
| [Labels and scope](../concepts/tenancy.md) | `scope=["team"]` | A team never sees the jobs of another team. |
| [Parallel states](../concepts/parallel.md) | `render`, `join="all"` | A job runs two shards. It is done when both have ended. |
| [Memory](../concepts/context-notes-memory.md#the-memory) | `ctx.memory` in `rendering` | A machine that comes back, or the next machine, goes on from the last frame. |
| [A header as the caller](../concepts/tenancy.md) | `Serve(build(...), caller=owner_of)` | Each HTTP request names its owner. A request with no known owner is refused. |

There is no agent, no git and no real renderer. The routines only say what they would do. A frame takes 2 seconds, so you have time to stop a machine in the middle of a render.

## The flow

The job `render-farm` has one state, `render`. It runs the workflows `shard-1` and `shard-2` as two child tokens.

```mermaid
flowchart TD
    subgraph job["render-farm"]
        render["render (parallel, join all)"] -->|joined| finish
    end
    subgraph shard["shard-1, and shard-2 in the same way"]
        rendering -->|rendered| packaging
        packaging -->|packaged| done
        rendering -->|holder_lost| rendering
        packaging -->|holder_lost| rendering
    end
    render -.->|starts| shard
```

The state `rendering` has `on_silence="wait"`. A machine that stops sending heartbeats does not fail the task. The task is kept for that machine, and it keeps its memory.

The state `packaging` has `same_holder_of=rendering`. Its task is kept for the machine that rendered the frames, because the frames are on that machine. The two shards can have two machines.

A machine that is quiet for 10 minutes raises `holder_quiet`. The shard has no transition on it, so the collector takes it. Another machine of the team runs a handler, writes a note, and sets a reminder for an hour later. When the machine makes contact again, `holder_back` goes to a second collector, which writes a note. The reminder stays set: it is a note, and it is harmless.

The owner of a lost machine can release it at a time. Then `holder_lost` sends the shard back to `rendering`, open to every machine. The frames in the memory stay.

## The workflow

`schemas.py` holds the two contexts. `flow.py` builds a shard workflow with a function, once for each shard, and holds the job's workflow.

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


def shard_workflow(number: int) -> Workflow:
    """One shard of a job: a volunteer's machine renders its frames, then packages them."""
    shard = Workflow(f"shard-{number}", context=Shard)

    # A machine may go quiet for hours. Its render waits for it, and keeps its memory.
    # `quiet_after` is the control plane's: 10 minutes, see `app.py`.
    rendering = shard.state("rendering", retries=1, on_silence="wait")
    packaging = shard.state("packaging", same_holder_of=rendering)

    rendered = shard.event("rendered")
    packaged = shard.event("packaged")
    shard.event("remind", collect=True)  # a reminder; it moves nothing

    shard.transition(START, rendering)
    shard.transition(rendering, packaging, on=rendered)
    shard.transition(packaging, END, on=packaged)

    # The owner of a lost machine releases it: the render goes to any machine, and the
    # frames that are in its memory stay. A package whose machine is lost is rendered again.
    shard.transition(rendering, rendering, on="holder_lost")
    shard.transition(packaging, rendering, on="holder_lost")

    # A quiet machine moves nothing. A collector task, which another machine takes,
    # writes a note and sets a reminder. Another one notes that the machine is back.
    shard.collect("holder_quiet")
    shard.collect("holder_back")
    return shard


# A job renders two shards at once, and is done when both have ended.
flow = Workflow("render-farm", context=Job)
render = flow.state(
    "render",
    parallel=[shard_workflow(1), shard_workflow(2)],
    join="all",
    inputs=["team", "job", "frames"],
)

flow.transition(START, render)
flow.transition(render, END, on="joined")
```

## The control plane

`app.py` sets three things. The scope is `team`: a job and its shards belong to a team, and a caller sees only its own team. The authorizer lets only the owner of a machine release its claim. The header `x-machine-owner` names the caller of each HTTP request.

```python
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
```

The holder of a machine is its supervisor's name, such as `machine-a`. `OWNERS` says whose machine it is. For `release`, `target.holder` is the holder of the token's task. So `OWNERS[target.holder] == caller` is true only for the owner.

`plane()` returns `Serve(build(...), caller=owner_of)`, so `stateous serve --app app:plane` reads the caller from the header. `build()` is for tests: they pass a database and any option of `ControlPlane`, for example a clock.

**The rule over HTTP.** A request with no `x-machine-owner` header, or with an owner that `TEAMS` does not know, is refused. The answer is 403 with the code `forbidden`, and nothing changes. `/health` and `/workflow` need no owner. A start with no header and no labels answers 422 first, because the scope is checked after the labels, and nothing changes.

**Each owner has their own machines.** `holder_of(caller, supervisor)` in `app.py` lets a caller use only the supervisor names of its own machines, as `OWNERS` says. Alice with the name `machine-b`, or with a name that is no machine, is refused with 403. This holds for a claim, a heartbeat, a report, a note and a memory write. A call with no caller is the service itself. It exists only in process, for example in a test. It sees all teams, its holder is the supervisor's name, and it may do everything except release.

!!! warning "The header is not security"
    Anyone who can reach the port can write `x-machine-owner: alice`. A real deployment puts a gateway in front of the control plane. The gateway authenticates the person, and sets or removes this header itself.

## The routines

A shard is the same work in each workflow, so the work is in one module, and each state has a small file. The decorator `@on_state` binds one state, so each of the two shards has its own file for each state. The parent state `render` has no routine. The supervisor's folder also has `contract.py`, which `stateous init supervisor` writes.

This is the work of a render. The memory keeps the last frame that is done:

```python
# render-farm-supervisor/work.py
import os
import time

from contract import HolderBack, HolderQuiet, ShardContext


def seconds_for_a_frame() -> float:
    """How long a frame takes. The variable RENDER_FARM_FRAME_SECONDS sets it, so that
    you have time to stop a machine in the middle of a render; a test sets it to 0."""
    return float(os.environ.get("RENDER_FARM_FRAME_SECONDS", "2"))


def render(ctx: ShardContext, number: int) -> None:
    """Render the frames of shard `number`: shard 1 has the first `frames` frames, shard 2
    the next ones. The memory keeps the last frame that is done, so the machine that comes
    back, or the next machine after a release, goes on from there."""
    first = (number - 1) * ctx["frames"]
    done = int(ctx.memory.get("frames", 0))
    if done:
        ctx.note(f"{ctx['job']}: shard {number} resumed after frame {first + done}")
    for frame in range(done + 1, ctx["frames"] + 1):
        time.sleep(seconds_for_a_frame())  # render the frame...
        ctx.memory["frames"] = frame  # ...then remember it
    ctx["rendered"] = ctx["frames"]
    del ctx.memory["frames"]  # the frames are on this machine: a new render starts again
    ctx.note(f"{ctx['job']}: shard {number} rendered frames {first + 1} to {first + ctx['frames']}")


def package(ctx: ShardContext, number: int) -> None:
    """Package the frames. They are on the machine that rendered them, and the control
    plane keeps this task for that machine: `same_holder_of=rendering`."""
    ctx["package"] = f"{ctx['job']}-{number}.zip"
    ctx.note(f"{ctx['job']}: packaged {ctx['rendered']} frames as {ctx['package']}")


def quiet(ctx: ShardContext, payload: HolderQuiet) -> None:
    """A machine of this shard is quiet. Say so. The collector sets the reminder."""
    ctx.note(f"{payload.holder} has been quiet since {payload.since}")


def back(ctx: ShardContext, payload: HolderBack) -> None:
    """The machine that was quiet is back."""
    ctx.note(f"{payload.holder} is back, after being quiet since {payload.quiet_since}")


def remind(ctx: ShardContext, number: int) -> None:
    """The reminder that `holder_quiet` asked for. Its owner can release the machine."""
    ctx.note(f"reminder: check on the machine that renders shard {number} of {ctx['job']}")
```

This is the file of `rendering` in shard 1. Shard 2 has the same file with the number 2:

```python
# render-farm-supervisor/shard_1_rendering.py
import work

from stateous import on_state

from contract import ShardContext, events, states  # generated


@on_state(states.shard_1.rendering)
def render(ctx: ShardContext) -> events.shard_1.rendered:
    """Render shard 1. The work is the same for each shard, so it is in `work.py`."""
    work.render(ctx, 1)
    return events.shard_1.rendered()
```

This is the collector of `holder_quiet`. It runs on another machine of the team. It returns `None`, so the shard stays where it is:

```python
# render-farm-supervisor/collect_shard_1_holder_quiet.py
import work

from stateous import on_event

from contract import HolderQuiet, ShardContext, events  # generated


@on_event(events.shard_1.holder_quiet)
def holder_quiet(ctx: ShardContext, payload: HolderQuiet) -> None:
    """A machine of shard 1 is quiet. Say so, and ask for a reminder in an hour. This is
    a collector: another machine runs it, and the shard does not move."""
    work.quiet(ctx, payload)
    ctx.schedule(events.shard_1.remind, after="1h")
```

The reminder is the event `remind`, which each shard declares with `collect=True`. A second collector writes its note, and a third writes the note of `holder_back`.

## Run it

Start the control plane from the example's folder. `--app` puts the working folder first on the import path, so the module is `app`:

```bash
cd examples/render-farm
RENDER_FARM_QUIET_AFTER=1m stateous serve --app app:plane
```

The database is in `STATEOUS_EXAMPLE_DB`. The default is `render-farm.db` in the working folder. `RENDER_FARM_QUIET_AFTER` sets how long a machine may be silent before it is quiet. The default is `10m`. The walk-through below uses one minute, so that you do not wait.

A machine is a supervisor that sends its owner's header. `machine.py` runs one. Use a terminal for each machine, in the same folder:

```bash
python machine.py machine-a
```

```bash
python machine.py machine-b
```

`machine.py` copies the supervisor's folder to `machines/<name>`, writes the name and the team label into its `stateous.yaml`, and sends `x-machine-owner` with each request. `machine-a` is alice's, `machine-b` is bob's, and both are in the team `north`. A third machine, `machine-c`, is carol's, in the team `south`.

The CLI cannot send a header, so start a job with curl, as alice:

```bash
curl -X POST http://127.0.0.1:8080/tokens -H 'x-machine-owner: alice' -H 'content-type: application/json' \
  -d '{"token": "JOB-1", "context": {"team": "north", "job": "JOB-1"}, "labels": {"team": "north"}}'
curl http://127.0.0.1:8080/tokens/JOB-1.render.1.shard-1/history -H 'x-machine-owner: alice'
```

Each machine takes a shard, renders four frames in 8 seconds, and packages them. The history shows which machine did each step. Without the header, the same calls answer 403.

## A machine goes away

Wait until `JOB-1` has ended: each shard takes about 10 seconds, and a machine renders one shard at a time. Then start a second job, `JOB-2`:

```bash
curl -X POST http://127.0.0.1:8080/tokens -H 'x-machine-owner: alice' -H 'content-type: application/json' \
  -d '{"token": "JOB-2", "context": {"team": "north", "job": "JOB-2"}, "labels": {"team": "north"}}'
```

Either machine may take either shard. Ask for each shard and read its `holder`. If the answer is empty, the shard waits for a free machine: ask again in a few seconds.

```bash
curl -s http://127.0.0.1:8080/tokens/JOB-2.render.1.shard-1 -H 'x-machine-owner: alice' | grep -o '"holder":"[^"]*"'
curl -s http://127.0.0.1:8080/tokens/JOB-2.render.1.shard-2 -H 'x-machine-owner: alice' | grep -o '"holder":"[^"]*"'
```

While the machine renders, press Ctrl-C twice in its terminal. The first asks it to take no new task and wait for the render. The second stops it now. Its heartbeats stop, and its lease ends. The shard stays in `rendering`, and its task waits for that machine. The history shows `task_silent`. The failures do not grow.

Wait more than a minute. This is `RENDER_FARM_QUIET_AFTER`. The machine is quiet now, and the other machine writes a note that says so. A machine is back only after it was quiet, so `holder_back` needs this wait: with the default, it is 10 minutes of silence.

Start the same machine again, for example `python machine.py machine-a`. It claims the same task, reads its memory, and goes on after the last frame. The history shows `resumed after frame N`, and a note that the machine is back. The failures have not grown.

## The owner releases a lost machine

Wait until `JOB-2` has ended. Then start a third job, `JOB-3`:

```bash
curl -X POST http://127.0.0.1:8080/tokens -H 'x-machine-owner: alice' -H 'content-type: application/json' \
  -d '{"token": "JOB-3", "context": {"team": "north", "job": "JOB-3"}, "labels": {"team": "north"}}'
```

Stop a machine in the middle of its render. Find the shard that it holds, as above. If it does not come back, its owner releases it. The owner is the person whose name is in `OWNERS` for that machine: alice for `machine-a`, bob for `machine-b`. The owner gives a time, so the machine has a while to return. Compute a time five minutes ahead:

```bash
AT=$(date -u -d '+5 min' +%Y-%m-%dT%H:%M:%SZ)       # macOS: date -u -v+5M +%Y-%m-%dT%H:%M:%SZ
curl -X POST http://127.0.0.1:8080/tokens/JOB-3.render.1.shard-1/release \
  -H 'x-machine-owner: alice' -H 'content-type: application/json' -d "{\"at\": \"$AT\"}"
```

Use the shard that the stopped machine holds, and its owner's name in the header. A time in the past releases at the next tick of the clock, which is at once. At the given time, `holder_lost` sends the shard to `rendering` again, and any machine of the team can take it. The memory is there, so it goes on after the last frame. The other owner gets 403 for the same call, and `carol` gets 404, because the shard is not in her team.

## Change the workflow

Edit `flow.py`, then write the two generated files again:

```bash
stateous compile examples/render-farm/flow.py
stateous init supervisor examples/render-farm/build/render-farm.json examples/render-farm-supervisor
```

`init supervisor` keeps the routines you wrote and writes `contract.py` again. It also writes a `pyproject.toml` that this example does not keep: delete it.

## What the tests check

`tests/examples/test_render_farm.py` runs the example in one process, with a clock that it moves and frames that take no time. It checks these points:

- The committed graph file and contract are current.
- Two machines each render their shard, and each packages the shard that it rendered.
- Two machines that compete for a job take a shard each, and each routine renders its own frames.
- A quiet machine gets a note and a reminder from another machine, and the shard does not move.
- A machine that comes back is noted quiet, then back, and resumes from its memory with no new failure.
- The owner of a lost machine releases it with a deadline, and the next machine goes on from the memory.
- Only the owner of a machine may release its claim, and an owner may use only the names of their own machines.
- Teams never see each other's jobs.
- A caller that is not a known owner is refused.
- `stateous serve --app app:plane` answers `/health` from the example's folder.
- Over HTTP, the owner may release a claim, and another caller gets 403.
- Over HTTP, a request with no owner, or an unknown owner, is refused for start, cancel, claim and list.
- Two `machine.py` processes render a job over HTTP, each as its owner.

## See also

- [Holders](../concepts/holders.md): `same_holder_of`, `on_silence`, presence and release.
- [The event collector](../concepts/collector.md): `holder_quiet`, `holder_back` and `@on_event`.
- [Tenancy](../concepts/tenancy.md): scope, the authorizer and its target.
- [Parallel and nested work](../concepts/parallel.md): the parallel state.
- [Embed a control plane](../how-to/embed-a-control-plane.md): `serve --app` and `Serve`.
- [Run supervisors](../how-to/run-supervisors.md): the supervisor's folder, `stateous.yaml` and `HttpTransport` with headers.
