# deploys

Ship a release to staging, then to production. One deploy runs in each environment at
a time. An operator fixes a failed deploy and retries it. The full page, with the flow
diagram, is `docs/examples/deploys.md` ("Example: deploys" on the site).

| Feature | Where |
|---|---|
| Lock for each environment | `flow.lock("environment", key="{ctx.org}:{ctx.environment}")`, held by `deploying`: one deploy for each organisation and environment |
| Run limit | `run_limit="10m"` on `deploying` |
| Hard capacity | `Limit(...)` in `app.py`: at most two deploys at once for an organisation |
| Reset a count | `stateous token reset-counts` after the fix |
| Guards, retries, `error` | `count('failed') < 3`, `retries=1`, `on="error"` |
| Timer, notes | `ctx.schedule` in `checking`; `ctx.note` in each routine |

There is no agent, no git and no real server: the routines only say what they would do.
The context numbers `flaky` and `unhealthy` stand in for a broken world.

## Run it

Start the control plane from this folder. The database is in `STATEOUS_EXAMPLE_DB`; the
default is `deploys.db` in the working folder.

```bash
cd examples/deploys
stateous serve --app app:plane
```

In another terminal, from the root of the repository, start the supervisor. Its
`stateous.yaml` gives the label `org: acme`, so it deploys only for that organisation.

```bash
stateous supervise examples/deploys-supervisor
```

Ship a release:

```bash
stateous token start REL-1 '{"org": "acme", "service": "api", "version": "1.4.0"}' --label org=acme
stateous token show REL-1
```

It builds, deploys to staging, is checked, goes on to production, and ends. The history
shows `lock_acquired` and `lock_released` for `staging` and for `production`.

## A failed deploy

The first four deploys of this release fail. After three, the token waits in `fixing`:

```bash
stateous token start REL-2 '{"org": "acme", "service": "api", "version": "1.5.0", "flaky": 4}' --label org=acme
```

The operator fixes the cause, starts the count of `failed` again, and fires `fixed`.
The release gets three more tries:

```bash
stateous token reset-counts REL-2 failed
stateous token fire REL-2 fixed
```

## An unhealthy release

`"unhealthy": 2` makes the first two health checks fail. The first failure sets a
re-check in five minutes. The second sends the release to `rolling_back`.

## Change the workflow

Edit `flow.py`, then write the two generated files again:

```bash
stateous compile examples/deploys/flow.py
stateous init supervisor examples/deploys/build/deploys.json examples/deploys-supervisor
```

`init supervisor` keeps the routines you wrote and writes `contract.py` again. It also
writes a `pyproject.toml` in the supervisor's folder: delete it, this example does not keep one.
