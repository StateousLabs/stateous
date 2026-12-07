# Release notes

This page lists what each version of Stateous adds or changes, and what you do when you upgrade to it.

## 0.7.0

### New

- **Holders.** A task is held by a holder, which is the supervisor name or the value that your `holder_of` returns. A state can set `same_holder_of`, so one holder gets the follow-up task. Report, note and memory of a task are checked against its holder. See [Holders](../concepts/holders.md).
  - Python: `ControlPlane(..., holder_of=)`, `ControlPlane.holder`, `ControlPlane.count_holder`, and the types `Holder` and `TaskRef`.
  - HTTP: `GET /holders/{holder}`. The claim grant has `reserved`. A token has `holder` and `locks`.
- **Silence and reservation.** `on_silence="wait"` makes an ended lease silence, not a failed attempt. The task is reserved for its holder, and the new task status is `reserved`. The count `failures` is new, and `retries` counts failed attempts only.
- **Presence and release.** The events `holder_quiet`, `holder_back` and `holder_lost` tell a workflow that a holder is quiet, is back, or is gone. A state sets `quiet_after`, and `ControlPlane(..., quiet_after="15m")` sets the default. A holder is released with `release_holder`, `cancel_release` and `release_all`.
  - Python: `release_all` returns `ReleaseAll(released, skipped, refused)`, a new public type. `refused` lists the tokens that the authorizer refused.
  - HTTP: `POST /tokens/{id}/release`, `DELETE /tokens/{id}/release` and `POST /holders/{holder}/release-all`.
  - Client: `holder`, `lock`, `reset_counts`, `release_holder`, `cancel_release` and `release_all`.
  - Command: `stateous holder release --token T [--at TIME]`, `stateous holder release --holder H`, `stateous holder cancel-release` and `stateous holder release-all`.
- **Run limits.** `run_limit` on a state limits how long an attempt may run. It counts from the claim. When the time is over, the event `run_limit` fires, and your transition or collector handles it. See [Timers](../concepts/timers.md#run-limits).
- **The event collector.** `Workflow.collect(name, retries=0)` and `collect=` on an event take an outside event that no transition handles. A supervisor claims `@event:<name>` and reports the new outcome `done`. A routine for it is marked `@on_event`, and `stateous init supervisor` writes a stub for each collected event. The claim grant has the new fields `kind`, `event` and `payload`. A held outside event that has no transition at resume also goes to the collector. The grant of a state task leaves out `kind`, `event` and `payload`. A later report overwrites the same top-level keys of the context. Read, change and write back is not safe: see [The event collector](../concepts/collector.md).
- **Locks.** `flow.lock(name, key)` and `holds=` on a state let one token at a time hold a lock key. The others wait in order, in the new task status `lock_wait`. `ControlPlane.lock(name, key)` returns `LockState`, and `GET /locks/{name}` reads it. See [Locks](../concepts/locks.md).
- **Reset counts.** `ControlPlane.reset_counts` and `Client.reset_counts` start the count of an event again. `count('x')` counts since the last reset. HTTP: `POST /tokens/{id}/counts/reset`. Command: `stateous token reset-counts`.
- **The target of the authorizer.** An authorizer can take a fourth parameter, a `Target`. For `start`, `token` is the id that the caller gave, else None. For a task action, `holder` is the holder of the task acted on, a collector task included. A function with three parameters works as before.
- **Capacity.** `ControlPlane(..., capacity=)` returns `Limit` objects. A claim never takes a task that would pass a limit. A task that is already counted for a limit is never held back by it. See [Tenancy](../concepts/tenancy.md#capacity).
- **`serve --app`.** `stateous serve --app MODULE:FUNCTION` serves the control plane that your function returns. The function returns a `ControlPlane`, or a `Serve(plane, caller=, routes=)`. `Serve` is a new public name, and `create_app` takes `routes="all" | "tasks"`.
- **New refusal codes and errors.** `no_holder` and `no_holder_lost` (409). In Python: `NoHolder` and `NoHolderLost`.
- **New history kinds.** `task_silent`, `event_collected`, `collect_failed`, `counts_reset`, `lock_waiting`, `lock_acquired`, `lock_released`, `release_set` and `release_cancelled`.
- **Three examples.** [Deploys](../examples/deploys.md), [Render farm](../examples/render-farm.md) and [Expense approval](../examples/expense-approval.md). Each runs with `stateous serve --app app:plane`, except expense approval, which has `build` only.

### Changed

- **Report, note and memory name their supervisor.** `ControlPlane.report`, `.note`, `.set_memory` and `Client.report` take the required keyword `supervisor`. The supervisor transport's `note` and `set_memory` take it too. The HTTP bodies of report, note and memory need `supervisor`.
- **`task_not_held`** is now also the answer for a report, a note or a memory call from a holder that does not hold the task. A heartbeat lists such a task in `lost`.
- **An ended lease** is no longer always a failed attempt. With `on_silence="wait"` it is silence.
- **`count('x')`** counts the events accepted since the last reset, not always the whole life of the token.
- **The authorizer** has the actions `release` and `reset_counts`.
- **A context write** from a later report overwrites the same top-level keys of an earlier one.
- A graph compiled by 0.6 is accepted unchanged.

### Upgrading to 0.7

The upgrade is one way. Take a backup of the database before you upgrade.

- 0.7.0 moves the schema of the database from `0002` to `0003`. `stateous serve` does it at its first start. For a `ControlPlane` in your own service, run `stateous migrate` in your deploy.
- The upgrade adds columns to `tasks` (`holder`, `claimed_at`, `reserved_for`, `failures`, `kind`, `event`, `payload`). The timer kinds `run_limit` and `release` need no schema change. It adds the tables `holders`, `locks`, the lock queue, `quiet_marks` and `released_holders`.
- Every task that has a `claimed_by` gets `holder` with the same value, whatever its status. `failures` is `attempt - 1` for a claimed or waiting task, else `attempt`.
- After the upgrade, Stateous 0.6.x does not open the database. It refuses it, for example with `this database was made by another version of Stateous (schema 0003)`.
- So do not run 0.6.x and 0.7.0 on one database at the same time. Stop each 0.6.x control plane before a 0.7.0 one starts.
- To go back to 0.6.x, restore the backup that you took before the upgrade. Changes after the upgrade are then lost.
- **Breaking: name the supervisor.** A caller of `report`, `note` or `set_memory` must now give `supervisor`. A 0.6 caller that reported a waiting task from outside, with no supervisor, is refused. Over HTTP it gets `invalid_body` (422). In Python it gets a `TypeError` for the missing keyword. Name the supervisor that holds the task. A 0.7 supervisor sends its name on each call, so it needs no change except the upgrade, together with the control plane.
- Check your authorizer. An authorizer that allows each action that it does not name now also allows `release` and `reset_counts`. Name them in it.
- **A new compile rule.** A state with `same_holder_of` or `on_silence="wait"` must have a `holder_lost` transition with no guard. A guard that does not hold would drop the event, and the token would keep a holder that is lost. Stateous refuses such a workflow when it compiles it and when it loads a graph file. Both settings are new in 0.7, so no 0.6 workflow is affected. A 0.7 workflow that has only guarded `holder_lost` transitions needs one more, with no guard or with `otherwise=True`.
- **`release_all` asks the authorizer first.** `ControlPlane.release_all` checks `release` once before it writes anything, with `Target(holder=...)` and no token. A refused caller gets `Forbidden` (HTTP 403), and nothing is written. The check of each token follows as before.
- After you upgrade, write the skill again: `stateous install skill DIRECTORY --force`.

## 0.6.0

### New

- **Purge.** `purge` deletes a token that ended, and its child tokens, for good. It deletes the history, the tasks, the timers, the labels, the context and the memory. See [Purge](../concepts/pause-resume-cancel.md#purge).
  - Python: `ControlPlane.purge(token)` returns `Purged`. `Client.purge(token)` returns `{"token": ..., "purged": n}`.
  - HTTP: `POST /tokens/{id}/purge`.
  - Command: `stateous token purge ID`.
- **A new refusal code, `token_live`.** A purge of an active or a paused token gets it, with the status 409. In Python it is `TokenLive`.
- **A new authorizer action, `purge`.** The authorizer gets it with the token's labels.
- **A task id is never given again.** This is also true on SQLite now. A late report of a purged task cannot reach a new task.

### Upgrading to 0.6

The upgrade is one way. Take a backup of the database before you upgrade.

- 0.6.0 moves the schema of the database from `0001` to `0002`. `stateous serve` does it at its first start. For a `ControlPlane` in your own service, run `stateous migrate` in your deploy.
- On SQLite, the upgrade makes the table `tasks` again, with all its rows. It runs once, at the first start.
- On Postgres, the upgrade changes no table. It only records the version `0002`.
- After the upgrade, Stateous 0.5.x does not open the database, on SQLite and on Postgres. It refuses it, for example with `this database was made by another version of Stateous (schema 0002)`.
- So do not run 0.5.x and 0.6.0 on one database at the same time. Stop each 0.5.x control plane before a 0.6.0 one starts.
- To go back to 0.5.x, restore the backup that you took before the upgrade. Changes after the upgrade are then lost.
- Check your authorizer. An authorizer that allows each action that it does not name now also allows `purge`. Name `purge` in it.
- After you upgrade, write the skill again: `stateous install skill DIRECTORY --force`.

## See also

- [The commands](cli.md): `stateous migrate`.
- [Use Postgres](../how-to/use-postgres.md): what `serve` checks in the database at start.
- [Tenancy](../concepts/tenancy.md): the authorizer and its actions.
