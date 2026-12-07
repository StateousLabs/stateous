# Example: deploys

## What it shows

This example ships a release to staging, then to production. One deploy runs in each environment of an organisation at a time. An operator fixes a failed deploy and retries it.

It uses these features of Stateous:

| Feature | Where | What it does here |
|---|---|---|
| [Locks](../concepts/locks.md) | `flow.lock(...)` on `deploying` | One deploy into an environment of an organisation at a time. The others wait in order. |
| [Run limits](../concepts/timers.md#run-limits) | `run_limit="10m"` on `deploying` | A deploy that runs too long goes to an operator. |
| [Hard capacity](../concepts/tenancy.md#capacity) | `Limit` in `app.py` | At most two deploys at once for an organisation. |
| [Reset a count](../concepts/guards.md#start-a-count-again) | `reset_counts` | After a fix, a release gets three more tries. |
| [Guards](../concepts/guards.md) | `count('failed') < 3` | A failed deploy is tried again, up to three times. |
| [Retries and error](../concepts/tasks-and-routines.md) | `retries=1`, `on="error"` | A routine that raises is run again once. Then an operator looks at it. |
| [Timers](../concepts/timers.md) | `ctx.schedule` in `checking` | An unhealthy release is checked again in five minutes. |
| [Notices](../concepts/notices.md) | `ctx.note` | Each step writes a line to the token's history. |

There is no agent, no git and no real server. The routines only say what they would do, so the example runs anywhere. The numbers `flaky` and `unhealthy` in the context stand in for a broken world.

## The flow

```mermaid
flowchart TD
    building -->|built| deploying
    deploying -->|deployed| checking
    deploying -->|failed, fewer than 3| deploying
    deploying -->|"failed (3rd), error, run_limit"| fixing
    fixing -->|fixed| deploying
    checking -->|healthy, in staging| promoting
    promoting -->|promoted| deploying
    checking -->|healthy, in production| finish
    checking -->|recheck, the first| checking
    checking -->|recheck, the second| rolling_back
    rolling_back -->|rolled_back| finish
```

The state `deploying` holds the lock `environment`. Its key is the organisation and the environment, such as `acme:staging`. Two releases of one organisation for `staging` never deploy together. Two organisations do not wait for each other. The lock is released when the token leaves `deploying`.

The state `fixing` has a routine that only waits. The operator fires `fixed` when the cause is gone.

## The workflow

`schemas.py` holds the context. `flow.py` holds the states, the events and the transitions.

```python
# deploys/schemas.py
from pydantic import BaseModel


class Release(BaseModel):
    org: str  # the organisation; also the label `org` of the token, which capacity reads
    service: str
    version: str
    environment: str = "staging"  # where the release is now: staging, then production
    # The two numbers below stand in for a broken world, so the example runs anywhere.
    # Each failed deploy uses up one `flaky`, each failed health check one `unhealthy`.
    flaky: int = 0  # how many deploys fail before one works
    unhealthy: int = 0  # how many health checks find the release unhealthy
```

```python
# deploys/flow.py
from stateous import END, START, Workflow

from schemas import Release

flow = Workflow("deploys", context=Release)

# One deploy for each environment of an organisation at a time.
environment = flow.lock("environment", key="{ctx.org}:{ctx.environment}")

building = flow.state("building", timeout="30m", retries=1)
deploying = flow.state("deploying", retries=1, run_limit="10m", holds=environment)
checking = flow.state("checking")
promoting = flow.state("promoting")
rolling_back = flow.state("rolling_back")
fixing = flow.state("fixing")  # the release waits here for an operator

built = flow.event("built")
deployed = flow.event("deployed")
failed = flow.event("failed")
healthy = flow.event("healthy")
recheck = flow.event("recheck")
promoted = flow.event("promoted")
rolled_back = flow.event("rolled_back")
fixed = flow.event("fixed")

flow.transition(START, building)
flow.transition(building, deploying, on=built)

# A failed deploy is tried again two times. Then an operator looks at it.
flow.transition(deploying, checking, on=deployed)
flow.transition(deploying, deploying, on=failed, when="count('failed') < 3")
flow.transition(deploying, fixing, on=failed, otherwise=True)
flow.transition(deploying, fixing, on="error")
flow.transition(deploying, fixing, on="run_limit")
flow.transition(fixing, deploying, on=fixed)

# Staging goes on to production. A release that is not healthy is checked once more.
flow.transition(checking, promoting, on=healthy, when="ctx['environment'] == 'staging'")
flow.transition(checking, END, on=healthy, otherwise=True)
flow.transition(checking, checking, on=recheck, when="count('recheck') < 2")
flow.transition(checking, rolling_back, on=recheck, otherwise=True)
flow.transition(promoting, deploying, on=promoted)
flow.transition(rolling_back, END, on=rolled_back)
```

## The control plane

`app.py` gives the control plane its capacity. A claim that names an organisation with the label `org` may take at most two `deploying` tasks at once. A task that waits for a lock does not count.

```python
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
```

`plane()` is for `stateous serve --app app:plane`. `build()` is for tests: they pass a database and any option of `ControlPlane`, for example a clock.

## The routines

The supervisor's folder holds one routine for each state, and `contract.py`, which `stateous init supervisor` writes. This is `deploying`:

```python
# deploys-supervisor/deploying.py
from stateous import on_state

from contract import ReleaseContext, events, states  # generated


@on_state(states.deploying)
def deploy(ctx: ReleaseContext) -> events.deployed | events.failed:
    """Deploy the release to its environment. The control plane lets one deploy at a
    time into each environment, and at most two for the organisation."""
    where = f"{ctx['service']} {ctx['version']} to {ctx['environment']}"
    if ctx["flaky"] > 0:
        ctx["flaky"] -= 1  # a broken world: this deploy fails
        ctx.note(f"deploy of {where} failed")
        return events.failed()
    ctx.note(f"deployed {where}")
    return events.deployed()
```

A failed deploy returns the event `failed`. The guard `count('failed') < 3` sends the token to `deploying` again. The third failure sends it to `fixing`.

This is `checking`. An unhealthy release sets a timer and returns `None`, so the task waits:

```python
# deploys-supervisor/checking.py
from stateous import on_state

from contract import ReleaseContext, events, states  # generated


@on_state(states.checking)
def check(ctx: ReleaseContext) -> events.healthy | None:
    """Check the health of the release. If it is not healthy, ask for a new check in
    5 minutes. The `recheck` event comes from the timer, and the workflow decides what
    it means: one more check, or a roll back."""
    where = f"{ctx['service']} {ctx['version']} in {ctx['environment']}"
    if ctx["unhealthy"] > 0:
        ctx["unhealthy"] -= 1  # a broken world: this check fails
        ctx.note(f"{where} is not healthy")
        ctx.schedule(events.recheck, after="5m")
        return None
    ctx.note(f"{where} is healthy")
    return events.healthy()
```

The timer fires `recheck` after five minutes. The first `recheck` checks again. The second sends the release to `rolling_back`.

## Run it

Start the control plane from the example's folder. `--app` puts the working folder first on the import path, so the module is `app`:

```bash
cd examples/deploys
stateous serve --app app:plane
```

The database is in `STATEOUS_EXAMPLE_DB`. The default is `deploys.db` in the working folder.

Then start the supervisor from the root of the repository. Its `stateous.yaml` gives the label `org: acme`, so it deploys only for that organisation:

```bash
stateous supervise examples/deploys-supervisor
```

Ship a release. The context field `org` and the label `org` name the organisation:

```bash
stateous token start REL-1 '{"org": "acme", "service": "api", "version": "1.4.0"}' --label org=acme
stateous token show REL-1
```

The release goes to staging, is checked, and goes on to production. `token show` lists its history, with the lock events and the notes.

## An operator fixes a failed deploy

Start a release whose first four deploys fail:

```bash
stateous token start REL-2 '{"org": "acme", "service": "api", "version": "1.5.0", "flaky": 4}' --label org=acme
```

Three deploys fail, and the token waits in `fixing`. The operator fixes the cause. Then the operator starts the count of `failed` again and fires `fixed`:

```bash
stateous token reset-counts REL-2 failed
stateous token fire REL-2 fixed
```

The deploy runs again. Without the reset, the next failure would be the fourth, and the token would go back to `fixing`. With it, the token has three more tries.

## Change the workflow

Edit `flow.py`, then write the two generated files again:

```bash
stateous compile examples/deploys/flow.py
stateous init supervisor examples/deploys/build/deploys.json examples/deploys-supervisor
```

`init supervisor` keeps the routines you wrote and writes `contract.py` again. It also writes a `pyproject.toml` in the supervisor's folder. Delete it: this example does not keep one.

## What the tests check

`tests/examples/test_deploys.py` runs the example in one process, with a clock that it moves. It checks these points:

- The committed graph file and contract are current.
- A release ships to staging, then to production.
- A second release of one organisation for the same environment waits for the lock. Another organisation does not.
- A third deploy of one organisation waits for capacity. Another organisation is not held back.
- A deploy that runs 11 minutes gets `run_limit`. The next heartbeat lists its task as lost.
- An unhealthy release is checked again, then rolled back.
- After a reset, a failed release gets three more tries.
- `stateous serve --app app:plane` answers `/health` from the example's folder.

## See also

- [Locks](../concepts/locks.md), [Timers and timeouts](../concepts/timers.md), [Tenancy](../concepts/tenancy.md) and [Guards](../concepts/guards.md): the features in one place each.
- [Embed a control plane](../how-to/embed-a-control-plane.md): `serve --app` and `ControlPlane` options.
- [Run supervisors](../how-to/run-supervisors.md): the supervisor's folder and `stateous.yaml`.
