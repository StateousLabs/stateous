# The commands

This page lists every `stateous` command, its arguments and its options.

Stateous has eight commands: `compile`, `serve`, `migrate`, `init`, `supervise`, `token`, `holder` and `install`. `init`, `token`, `holder` and `install` each have commands of their own.

## For every command

- `--help` shows the help of a command, for example `stateous token fire --help`.
- An error prints one sentence to stderr, as `error: <sentence>`. The exit code is then 1. A command never prints a traceback for an expected error.
- An argument in capital letters is one that you give, for example `ID`. An argument in `[ ]` is optional.

| Command | What it does |
|---|---|
| `stateous compile FLOW` | Check a workflow, and write its graph file. |
| `stateous serve GRAPH` or `stateous serve --app MODULE:FUNCTION` | Run the control plane. |
| `stateous migrate` | Make or update the tables of a database. |
| `stateous init workflow NAME` | Write a starter workflow's folder, and compile it. |
| `stateous init supervisor SOURCE FOLDER` | Write a supervisor's folder. |
| `stateous supervise FOLDER` | Run the supervisor of a folder. |
| `stateous token start ID [CONTEXT_JSON]` | Start a token. |
| `stateous token fire ID EVENT [PAYLOAD_JSON]` | Fire an event on a token. |
| `stateous token show [ID]` | Show a token, or list the tokens. |
| `stateous token pause ID` | Pause a token. |
| `stateous token resume ID` | Resume a token. |
| `stateous token cancel ID` | Cancel a token. |
| `stateous token reset-counts ID EVENT [EVENT...]` | Start the count of events again, for guards. |
| `stateous token purge ID` | Delete a token that ended, and its children, for good. |
| `stateous holder release --token ID [--at TIME]` | Release the holder of a token's task, now or at a time. |
| `stateous holder release --holder HOLDER` | Release every task of a holder. |
| `stateous holder cancel-release ID` | Remove the release that is set for a token. |
| `stateous holder release-all HOLDER [--label KEY=VALUE ...]` | Release every task of a holder, at the tokens with those labels. |
| `stateous install skill DIRECTORY` | Write the skill for a coding agent. |

## Workflows

### stateous compile

```text
stateous compile FLOW [--out FILE]
```

It loads the workflow in `FLOW`, checks it, and writes the graph file. It prints the path of the graph file, for example `wrote sdlc/build/sdlc.json`.

| Argument or option | Meaning |
|---|---|
| `FLOW` | The workflow's file, for example `sdlc/flow.py`. |
| `--out FILE` | The graph file to write. The default is `build/<workflow>.json`, next to `FLOW`. |

An error names the mistake in one sentence. [Write a workflow](../how-to/write-a-workflow.md) tells how to read it.

```bash
stateous compile sdlc/flow.py
stateous compile sdlc/flow.py --out graphs/sdlc.json
```

### stateous init workflow

```text
stateous init workflow NAME [--stateous-path PATH]
```

It makes the folder `NAME/` with a starter `flow.py`, `schemas.py` and `pyproject.toml`. Then it compiles `flow.py` to `NAME/build/NAME.json`.

| Argument or option | Meaning |
|---|---|
| `NAME` | The workflow's name. It is also the name of the folder. |
| `--stateous-path PATH` | A local Stateous checkout. The folder's `pyproject.toml` then depends on that checkout, to work on Stateous itself. |

It refuses a folder that has a `flow.py`. It keeps a `schemas.py` or a `pyproject.toml` that exists. It prints one line for each file, then the next steps.

```bash
stateous init workflow orders
```

## The control plane

### stateous serve

```text
stateous serve GRAPH [--db URL] [--listen HOST:PORT] [--supervise FOLDER] [--namespace NAME]
stateous serve --app MODULE:FUNCTION [--listen HOST:PORT] [--supervise FOLDER]
```

It opens the database, makes or updates its tables, then starts the HTTP API and the clock. It prints `serving on http://127.0.0.1:8080 (Ctrl-C stops)` to stderr.

| Argument or option | Meaning |
|---|---|
| `GRAPH` | The graph file that `stateous compile` wrote. Not with `--app`. |
| `--db URL` | The database. The default is `sqlite:///stateous.db`, in the current folder. For Postgres, give a `postgresql://` URL. Not with `--app`. |
| `--listen HOST:PORT` | The address to listen on. The default is `127.0.0.1:8080`. |
| `--supervise FOLDER` | Also run the supervisor of this folder, in the same process. Use it for development. |
| `--namespace NAME` | Postgres only: the schema that holds the tables. The default is `stateous`. Each workflow in one database has its own namespace. Not with `--app`. |
| `--app MODULE:FUNCTION` | Serve the control plane that your function returns, instead of `GRAPH`. See below. |

An address that other computers can reach gives a warning, because the API has no authentication.

With `--app`, your function builds the control plane. It sets the database, the namespace, the graph and the options: `authorize`, `holder_of`, `capacity` and `quiet_after`. `serve` calls `function()` with no arguments. It must return a `ControlPlane`, or a `Serve`. A `Serve(plane, caller=, routes=)` names the caller of each HTTP request, and can serve only the routes of a supervisor. Without a `caller`, every HTTP request reaches the authorizer as `None`, the service. The function name may be dotted, for example `app:obj.make`. `--app` cannot be used with `GRAPH`, `--db` or `--namespace`. `--listen` and `--supervise` work as before. `serve` closes the control plane when it stops.

The module is imported with the current folder first on `sys.path`. So `cd` into its folder and write `--app app:plane`. A module that imports other modules of the folder needs no more setup.

`serve` does not start in these cases. It prints one sentence that tells why.

- Another control plane serves the same database, in the same namespace.
- The graph has a different structure, and the database has active or paused tokens of the old structure.
- The graph file, the database URL or the address is not correct, or the port is in use.
- With `--app`: the reference is not `module:function`, or the module or the function is missing.
- With `--app`: the import or the function raises an error, or the function returns neither a `ControlPlane` nor a `Serve`.

If another control plane takes the database later, `serve` stops with the exit code 1. Ctrl-C stops it, and it prints `stopped`.

```bash
stateous serve sdlc/build/sdlc.json
stateous serve sdlc/build/sdlc.json --db postgresql://stateous:secret@db.internal:5432/stateous --listen 0.0.0.0:8080
stateous serve orders/build/orders.json --supervise orders-supervisor
cd orders && stateous serve --app app:plane
```

See [Use Postgres](../how-to/use-postgres.md) for `--db`, and [Change a workflow](../how-to/change-a-workflow.md) for a new structure.

### stateous migrate

```text
stateous migrate [--db URL] [--namespace NAME] [--notices | --no-notices]
```

It makes or updates the tables of a workflow's database, and then stops. Run it in a deploy, before your service starts a `ControlPlane`. It prints one line, for example `migrated sqlite:///stateous.db to 0003; notices off`.

| Argument or option | Meaning |
|---|---|
| `--db URL` | The database. The default is `sqlite:///stateous.db`, in the current folder. |
| `--namespace NAME` | Postgres only: the schema that holds the tables. The default is `stateous`. |
| `--notices`, `--no-notices` | Turn the notices of the database on or off. Without the option, the setting does not change. |

`stateous serve` makes or updates the tables by itself. A `ControlPlane` in your own service does not: it refuses tables that are missing or out of date, and names this command.

An update is one way. After 0.6.0 updates a database to `0002`, Stateous 0.5.x does not open it. Take a backup first. See [Upgrading to 0.6](release-notes.md#upgrading-to-06).

```bash
stateous migrate --db postgresql://stateous:secret@db.internal:5432/app --namespace plan_tasks --notices
```

## Supervisors

### stateous init supervisor

```text
stateous init supervisor SOURCE FOLDER [--stateous-path PATH]
```

It writes a supervisor's folder. [The files](files.md) tells what each file holds.

| Argument or option | Meaning |
|---|---|
| `SOURCE` | The workflow: a control plane's URL, a graph file, or a `flow.py`. |
| `FOLDER` | The supervisor's folder. It is made if it does not exist. |
| `--stateous-path PATH` | A local Stateous checkout. The folder's `pyproject.toml` then depends on that checkout, to work on Stateous itself. |

- A URL starts with `http://` or `https://`. The command gets the graph from `GET /workflow`.
- A `flow.py` is compiled in memory. No graph file is written.
- With a graph file or a `flow.py`, `stateous.yaml` gets `http://127.0.0.1:8080`, the default address of `serve`.

It always writes `contract.py`. It writes a stub only for a state, or a collected event, that no file implements. It writes `stateous.yaml` and `pyproject.toml` only when they do not exist. Run it again after each change to the workflow.

It prints one line for each file: `wrote`, `kept` or `skipped`. For example:

```text
wrote    sdlc-supervisor/contract.py
wrote    sdlc-supervisor/coding.py
kept     the routine of 'testing'
wrote    sdlc-supervisor/stateous.yaml
wrote    sdlc-supervisor/pyproject.toml

Write the routines, then run: stateous supervise sdlc-supervisor
```

```bash
stateous init supervisor http://cp.internal:8080 sdlc-supervisor
stateous init supervisor sdlc/build/sdlc.json sdlc-supervisor
stateous init supervisor sdlc/flow.py sdlc-supervisor --stateous-path ../stateous
```

### stateous supervise

```text
stateous supervise FOLDER
```

It runs the routines of the folder. It takes tasks of the states that its routines serve, and it reports their outcomes. It logs to stderr.

| Argument | Meaning |
|---|---|
| `FOLDER` | The supervisor's folder. |

It has no options: its settings are in `stateous.yaml`. Ctrl-C or SIGTERM once stops new claims, and it waits for the running routines. A second signal cancels them, and the exit code is 1.

It does not start in these cases:

- `contract.py` is for a different graph. Run `stateous init supervisor` again.
- The folder has no routine, or two routines for one state.
- A file of the folder cannot be imported.
- Another supervisor runs on the same folder.

```bash
stateous supervise sdlc-supervisor
```

See [Run supervisors](../how-to/run-supervisors.md).

## Tokens

Each `token` command sends one request to the control plane. Each one takes `--url`, the control plane's URL. The default is the environment variable `STATEOUS_URL`, else `http://127.0.0.1:8080`.

A token's line has the form `TICKET-1: coding, active`. From the second visit to a state, it adds `(visit 2)` after the state.

### stateous token start

```text
stateous token start ID [CONTEXT_JSON] [--label KEY=VALUE ...] [--url URL]
```

It starts a token, and prints its line. If the token exists, it shows that token and does not start a second one.

| Argument or option | Meaning |
|---|---|
| `ID` | The token's id, for example `TICKET-1`. |
| `CONTEXT_JSON` | The token's context, as a JSON object. The default is `{}`. |
| `--label KEY=VALUE` | A label of the token, for example `user=u42`. Give it once for each label. Labels never change after the start. |
| `--url URL` | The control plane's URL. |

```bash
stateous token start TICKET-1 '{"repo": "acme/api"}'
```

### stateous token fire

```text
stateous token fire ID EVENT [PAYLOAD_JSON] [--key K] [--url URL]
```

It fires an event on a token, and prints the token's line. A second delivery with the same key prints `duplicate:` before the line.

| Argument or option | Meaning |
|---|---|
| `ID` | The token's id. |
| `EVENT` | The event's name. |
| `PAYLOAD_JSON` | The event's payload, as a JSON object. |
| `--key K` | An idempotency key, from 1 to 256 characters. The same key fires one time. |
| `--url URL` | The control plane's URL. |

```bash
stateous token fire TICKET-1 failed '{"passed": 3, "failed": 1}' --key gh-delivery-81231
```

### stateous token show

```text
stateous token show [ID] [--graph] [--json] [--url URL]
```

With an `ID`, it prints the token's line, its context, its children and its history. With no `ID`, it lists at most 100 tokens, the most recently moved first.

| Argument or option | Meaning |
|---|---|
| `ID` | A token. Leave it out to list the tokens. |
| `--graph` | Draw the workflow as a Mermaid diagram. Do not give an `ID` with it. |
| `--json` | Print the token, its children and its history as one JSON object, for scripts. It needs an `ID`. |
| `--url URL` | The control plane's URL. |

It shows at most 1000 children. Each history line has the local time, the sequence number and what happened.

```bash
stateous token show TICKET-1
stateous token show TICKET-1 --json
stateous token show --graph
```

### stateous token pause

```text
stateous token pause ID [--url URL]
```

It pauses an active token: its events are held, its tasks wait, and its timers stand still.

| Argument or option | Meaning |
|---|---|
| `ID` | The token's id. |
| `--url URL` | The control plane's URL. |

```bash
stateous token pause TICKET-1
```

### stateous token resume

```text
stateous token resume ID [--url URL]
```

It resumes a paused token. The held events apply in the order that they arrived.

| Argument or option | Meaning |
|---|---|
| `ID` | The token's id. |
| `--url URL` | The control plane's URL. |

```bash
stateous token resume TICKET-1
```

### stateous token cancel

```text
stateous token cancel ID [--url URL]
```

It cancels an active or a paused token for good.

| Argument or option | Meaning |
|---|---|
| `ID` | The token's id. |
| `--url URL` | The control plane's URL. |

```bash
stateous token cancel TICKET-1
```

You cannot pause, resume or cancel a child token. Steer its top token. See [Steer tokens](../how-to/steer-tokens.md).

### stateous token reset-counts

```text
stateous token reset-counts ID EVENT [EVENT...] [--key KEY] [--url URL]
```

It starts the count of each named event again: `count('x')` in a guard then counts only the events `x` accepted after the reset. It prints the token's line. Nothing moves, and the history keeps every earlier event. It works on an active or a paused token, and on a child token.

| Argument or option | Meaning |
|---|---|
| `ID` | The token's id. |
| `EVENT...` | One to 64 different event names: events of the workflow, or Stateous's own, such as `run_limit`. |
| `--key KEY` | An idempotency key: the same key resets once. |
| `--url URL` | The control plane's URL. |

```bash
stateous token reset-counts TICKET-1 failed
```

An unknown or repeated name is refused, and so is an ended token. See [Start a count again](../concepts/guards.md#start-a-count-again).

### stateous token purge

```text
stateous token purge ID [--url URL]
```

It deletes a token that ended (`completed`, `failed` or `cancelled`), and each of its child tokens, for good. That is the history, the tasks, the timers, the labels, the context and the memory. It prints `ID: purged`, or `ID: purged, with N child token(s)` for a parent. A token that is not there prints `ID: no such token; nothing to purge`, with the exit code 0.

| Argument or option | Meaning |
|---|---|
| `ID` | The token's id. |
| `--url URL` | The control plane's URL. |

```bash
stateous token cancel TICKET-1
stateous token purge TICKET-1
```

A live token is refused: cancel it first. A child token is refused: purge its top token. See [Purge](../concepts/pause-resume-cancel.md#purge).

## Holders

Each `holder` command sends one request to the control plane. Each one takes `--url`, the control plane's URL. The default is the environment variable `STATEOUS_URL`, else `http://127.0.0.1:8080`.

A release fires `holder_lost` at a token, and the token's current state must have a transition on it. See [Holders](../concepts/holders.md).

### stateous holder release

```text
stateous holder release --token ID [--at TIME] [--url URL]
stateous holder release --holder HOLDER [--url URL]
```

With `--token`, it releases the holder of the token's task, and prints the token's line. With `--at`, the release is set for that time and the token does not move now. A second `--at` replaces the first. With `--holder`, it releases every task of that holder at once, and prints `released`, `skipped` and `refused`, each with its token ids or `none`.

Give exactly one of `--token` and `--holder`. A `--token` that is not found is an error. It never releases a holder of that name.

| Argument or option | Meaning |
|---|---|
| `--token ID` | The token whose holder to release. |
| `--holder HOLDER` | The holder to release from every task. |
| `--at TIME` | With `--token` only: when to release, in ISO 8601 with a zone, for example `2026-12-07T09:00:00Z`. The default is now. |
| `--url URL` | The control plane's URL. |

```bash
stateous holder release --token TICKET-1
stateous holder release --token TICKET-1 --at 2026-12-07T09:00:00Z
stateous holder release --holder laptop-7
```

### stateous holder cancel-release

```text
stateous holder cancel-release ID [--url URL]
```

It removes the release that is set for a token, and prints the token's line. With none set, nothing changes.

| Argument or option | Meaning |
|---|---|
| `ID` | The token's id. |
| `--url URL` | The control plane's URL. |

```bash
stateous holder cancel-release TICKET-1
```

### stateous holder release-all

```text
stateous holder release-all HOLDER [--label KEY=VALUE ...] [--url URL]
```

It releases every task of a holder, at each active or paused token that has the labels. It prints `released`, `skipped` and `refused`. A skipped token has no transition on `holder_lost`. A refused token is one that the authorizer refused. If the authorizer refuses the holder as a whole, the command fails with `forbidden`, and nothing is written.

| Argument or option | Meaning |
|---|---|
| `HOLDER` | The holder's id. |
| `--label KEY=VALUE` | Only tokens with this label. Give it once for each label. |
| `--url URL` | The control plane's URL. |

```bash
stateous holder release-all laptop-7
stateous holder release-all laptop-7 --label team=a
```

## Tooling

### stateous install skill

```text
stateous install skill DIRECTORY [--force]
```

It writes the Stateous skill for a coding agent into `DIRECTORY/stateous/`. The skill has `SKILL.md`, the pages of this site in `references/`, and a try-out script in `scripts/`. It is for the version of Stateous that is installed. It prints the path that it wrote.

| Argument or option | Meaning |
|---|---|
| `DIRECTORY` | The folder where your coding agent reads skills. You choose it. The command makes it if it does not exist. |
| `--force` | Replace the skill if it exists. Use it after you upgrade Stateous. |

It refuses a `DIRECTORY/stateous/` that exists, if you do not give `--force`. See [Build a workflow with an agent](../how-to/use-an-agent.md).

```bash
stateous install skill .claude/skills
stateous install skill .claude/skills --force
```

## See also

- [The HTTP API](http.md): the request that each `token` command sends.
- [The files](files.md): the files that `compile` and `init` write.
- [Steer tokens](../how-to/steer-tokens.md): the `token` commands, step by step.
