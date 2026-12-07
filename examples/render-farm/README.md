# render-farm

Render frames on volunteers' machines, then package them on the same machine. A job has
two shards, which run as child tokens. Machines go offline and come back. The full page,
with the flow diagram, is `docs/examples/render-farm.md` ("Example: render-farm" on the site).

| Feature | Where |
|---|---|
| Same machine for the next step | `same_holder_of=rendering` on `packaging` |
| Silence is not a failure | `on_silence="wait"` on `rendering` |
| Quiet and back | `quiet_after` of the control plane (10 minutes, `RENDER_FARM_QUIET_AFTER`); collectors for `holder_quiet` and `holder_back` |
| Release with a deadline | `release_holder(token, at=...)`, by the machine's owner |
| Collector | `shard.collect("holder_quiet")`: a note and a reminder with `ctx.schedule` |
| Only the owner may release | `authorize` in `app.py`: `OWNERS[target.holder] == caller` |
| Teams | `labels` and `scope=["team"]` |
| Parallel state | `render`, `join="all"`, runs `shard-1` and `shard-2` |
| Memory | `ctx.memory["frames"]` in `rendering`: resume after the last frame |
| Caller from a header | `Serve(build(...), caller=owner_of)` and `machine.py` |

There is no agent, no git and no real renderer: the routines only say what they would do.
A frame takes 2 seconds. The variable `RENDER_FARM_FRAME_SECONDS` changes that.

## The caller is a header

The caller of an HTTP request is the value of the header `x-machine-owner`: `alice` owns
`machine-a`, `bob` owns `machine-b`, `carol` owns `machine-c`. Each owner is in a team
(`alice` and `bob` in `north`, `carol` in `south`), and sees only the jobs of that team.

**The rule.** A request with no `x-machine-owner` header, or with an owner that is not
known, is refused: 403, code `forbidden`, nothing changes. `/health` and `/workflow` need
no owner. A start with no header and no labels answers 422 first, and nothing changes. A
call with no caller is the service itself; it exists only in process, as in a test.

**Each owner has their own machines.** `holder_of` in `app.py` lets a caller use only the
names of its own machines (`OWNERS`). Alice with the name `machine-b` gets 403.

**This is not security.** Anyone who can reach the port can send any header. A real
deployment puts a gateway in front that authenticates the person and sets or removes the
header itself.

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

`init supervisor` keeps the routines you wrote and writes `contract.py` again. It also
writes a `pyproject.toml` in the supervisor's folder: delete it, this example does not keep one.
