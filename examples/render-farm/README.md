# render-farm

Render frames on volunteers' machines, then package them on the same machine. A job has
two shards, which run as child tokens. Machines go offline and come back. The full page,
with the flow diagram, is `docs/examples/render-farm.md` ("Example: render-farm" on the site).

| Feature | Where |
|---|---|
| Same machine for the next step | `same_holder_of=rendering` on `packaging` |
| Silence is not a failure | `on_silence="wait"` on `rendering` |
| Quiet and back | `quiet_after="10m"`; collectors for `holder_quiet` and `holder_back` |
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
known, is refused everywhere: 403, code `forbidden`, nothing changes. Only `/health` needs
no owner. A call with no caller is the service itself; it exists only in process, as in a
test.

**This is not security.** Anyone who can reach the port can send any header. A real
deployment puts a gateway in front that authenticates the person and sets or removes the
header itself.

## Run it

Start the control plane from this folder. The database is in `STATEOUS_EXAMPLE_DB`; the
default is `render-farm.db` in the working folder.

```bash
cd examples/render-farm
stateous serve --app app:plane
```

In two other terminals, in the same folder, start two machines. `machine.py` copies
`../render-farm-supervisor` to `machines/<name>`, gives it the name and the team label,
and sends the header of the machine's owner.

```bash
python machine.py machine-a
python machine.py machine-b
```

The CLI cannot send a header, so start a job with curl, as alice, and read the history of
its first shard:

```bash
curl -X POST http://127.0.0.1:8080/tokens -H 'x-machine-owner: alice' -H 'content-type: application/json' \
  -d '{"token": "JOB-1", "context": {"team": "north", "job": "JOB-1"}, "labels": {"team": "north"}}'
curl http://127.0.0.1:8080/tokens/JOB-1.render.1.shard-1/history -H 'x-machine-owner: alice'
```

Each machine takes a shard, renders four frames in 8 seconds, and packages them. Without
the header, the same calls answer 403.

## A machine goes away

Start a job again, with a new id. While a machine renders, press Ctrl-C twice in its
terminal: the first asks it to wait for the render, the second stops it now. The shard waits
in `rendering` for that machine, and the failures do not grow. Start the machine again with
the same command: it goes on after the last frame that its memory holds, and the history
has a note that it is back.

If the machine does not come back, its owner releases it, here at a time a few minutes ahead:

```bash
curl -X POST http://127.0.0.1:8080/tokens/JOB-1.render.1.shard-1/release \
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

`init supervisor` keeps the routines you wrote and writes `contract.py` again. It also
writes a `pyproject.toml` in the supervisor's folder: delete it, this example does not keep one.
