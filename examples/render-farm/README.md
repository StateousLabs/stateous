# render-farm

Render frames on volunteers' machines, then package them on the same machine. Machines
go offline and come back. The full page, with the flow diagram, is
`docs/examples/render-farm.md` ("Example: render-farm" on the site).

| Feature | Where |
|---|---|
| Same machine for the next step | `same_holder_of=rendering` on `packaging` |
| Silence is not a failure | `on_silence="wait"` on `rendering` |
| Quiet machine, release with a deadline | `quiet_after="10m"`; `release_holder(token, at=...)` |
| Collector | `shard.collect("holder_quiet")`: a note and a reminder with `ctx.schedule` |
| Only the owner may release | `authorize` in `app.py`: `OWNERS[target.holder] == caller` |
| Teams | `labels` and `scope=["team"]` |
| Parallel state | `render`, `join="all"`, runs the workflow `shard` |
| Memory | `ctx.memory["frames"]` in `rendering`: resume after the last frame |

There is no agent, no git and no real renderer: the routines only say what they would do.

## Run it

Start the control plane from this folder. The database is in `STATEOUS_EXAMPLE_DB`; the
default is `render-farm.db` in the working folder.

```bash
cd examples/render-farm
stateous serve --app app:plane
```

In another terminal, from the root of the repository, start a machine. Its
`stateous.yaml` gives the name `machine-a` (its holder) and the label `team: north`.

```bash
stateous supervise examples/render-farm-supervisor
```

Start a job for the team `north`, and look at its shard:

```bash
stateous token start JOB-1 '{"team": "north", "job": "JOB-1"}' --label team=north
stateous token show JOB-1.render.1.shard
```

The machine renders four frames, packages them, and the job ends.

## The caller is a header

`plane()` returns `Serve(plane, caller=...)`. The caller of an HTTP request is the value of
the header `x-machine-owner`: `alice` owns `machine-a`, `bob` owns `machine-b`, `carol`
owns `machine-c`. Each owner is in a team, and sees only the jobs of that team.

**This is not security.** Anyone who can reach the port can send any header. A real
deployment puts a gateway in front that authenticates the person and sets or removes the
header itself. A request with no header is the service itself, as the CLI and the
supervisor are here: it sees all teams, and it may release nothing.

## A machine goes away

Stop the supervisor in the middle of a render. The shard stays in `rendering` and waits
for `machine-a`; the failures do not grow. Start it again: it goes on after the last frame
that its memory holds.

If the machine does not come back, its owner releases it, here with a deadline:

```bash
curl -X POST http://127.0.0.1:8080/tokens/JOB-1.render.1.shard/release \
  -H 'x-machine-owner: alice' -H 'content-type: application/json' \
  -d '{"at": "2026-12-07T12:00:00Z"}'
```

At that time any machine of the team can take the render, and it goes on from the memory.
`bob` gets 403 for the same call, and `carol` gets 404: the shard is not in her team.

## Change the workflow

Edit `flow.py`, then write the two generated files again:

```bash
stateous compile examples/render-farm/flow.py
stateous init supervisor examples/render-farm/build/render-farm.json examples/render-farm-supervisor
```

`init supervisor` keeps the routines you wrote and writes `contract.py` again.
