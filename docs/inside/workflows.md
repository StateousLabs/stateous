# The internal workflows

This page describes each internal workflow of Stateous as a card with five elements. Each card comes from the code of Stateous, not from a plan.

| Element | Meaning |
|---|---|
| **Trigger** | What starts the workflow: actor-initiated (a person or a program acts), event-initiated (a different workflow emitted an event), or scheduled (the clock). |
| **Steps** | The steps, in order. |
| **Actors** | Human, AI and system actors. |
| **Events** | What the workflow emits on success and on failure. Ledger entry kinds are in `code`, for example `task_claimed`. |
| **Data** | The fields that go in, and the fields that come out. |

A ledger entry is one row of the table `ledger`, with a `kind` and a `data` object. An HTTP answer and a log line are events too. A failure always emits something: a refusal with a code, a ledger entry, or a log line.

[The event graph](event-graph.md) shows how the events of one workflow start the next. [The data](data.md) shows the tables that the workflows change.

## Compile

**Trigger**

Actor-initiated. A person runs `stateous compile FLOW`. `stateous init workflow` and `stateous init supervisor` with a `flow.py` run the same steps.

**Steps**

1. Import `flow.py`, with its folder on the import path, so that it can import `schemas.py`. Then forget the imported modules.
2. Find the one workflow that no parallel state runs.
3. Check the workflow: each state can be reached, guards do not overlap, `inputs` give the child's required fields, and more. Collect all problems.
4. Build the graph document: states, events, transitions, child workflows, and each model as JSON Schema.
5. Make the text of `contract.py` in memory, to find a model name that cannot be a Python name.
6. Write the graph file. `compile` writes `build/<workflow>.json` next to `flow.py`, or the file of `--out`.

**Actors**

- Human: the developer of the workflow.
- AI: none.
- System: the `stateous` command.

**Events**

| On | Emitted |
|---|---|
| success | stdout: `wrote sdlc/build/sdlc.json`. Exit code 0. The graph file. |
| a mistake in the workflow | stderr: `error: workflow 'orders' is not valid:`, then one line for each problem. Exit code 1. No graph file. |
| `flow.py` does not import | stderr: `error: <flow.py> does not import: <error>`. Exit code 1. |
| the file cannot be written | stderr: `error: cannot write <path>: <reason>`. Exit code 1. |

**Data**

| | Fields |
|---|---|
| In | `flow.py` (a `Workflow`: name, context model, states, events, transitions) and `schemas.py` (the models). |
| Out | The graph document: `stateous` (the file format, 1), `workflow`, `context`, `states` (each with `emits`, or `parallel`, `join`, `inputs`, `into`; and `timeout`, `retries`, `run_limit`, `quiet_after`), `events` (each with `payload` and `into`), `transitions` (`from`, `to`, `on`, `when`, `otherwise`), `workflows` (the child workflows), `schemas`. |

## Serve

**Trigger**

Actor-initiated. A person runs `stateous serve GRAPH`.

**Steps**

1. Read `--listen` as a host and a port.
2. Read the graph file, and check it.
3. Bind the port, before the database opens.
4. Open the database. On Postgres, take the serving lock first. Make or upgrade the tables.
5. Take the database for this control plane: write `serving` and `since` in the row of `control_plane`.
6. Compare the structure of the graph file with the structure on record. Refuse a new structure while tokens are active or paused. Else put the graph on record.
7. Print a warning when `--listen` lets other computers in.
8. Start the HTTP API and the clock. About each second, the clock renews the hold on the database, then ends the leases that are over, and fires the timers that are due.
9. On Ctrl-C or SIGTERM, finish the requests in progress, give up the hold, and stop.

**Actors**

- Human: the operator.
- AI: none.
- System: the `stateous` command, the control plane (API, engine, clock), the database.

**Events**

| On | Emitted |
|---|---|
| success | stderr: `serving on http://127.0.0.1:8080 (Ctrl-C stops)`. The row of `control_plane` gets `structure`, `checksum`, `serving` and `since`. |
| each tick of the clock | The steps of [Lease expiry](#lease-expiry) and [Timer fires](#timer-fires). A tick that fails logs `the clock's tick failed (...); it tries again in 1.0 seconds`. |
| a refusal at start | stderr: `error: <sentence>`. Exit code 1. For example: the port is in use, another control plane serves the database, a newer Stateous made the database, or a new structure while tokens are live. |
| another control plane takes the database | log: `another control plane took this database; ...`. Each request gets 503 with the code `not_serving`. Then stderr: `error: another control plane took the database; this control plane stopped`. Exit code 1. |
| a graceful stop | stderr: `stopped`. Exit code 0. |

**Data**

| | Fields |
|---|---|
| In | The graph file, `--db` (default `sqlite:///stateous.db`), `--listen` (default `127.0.0.1:8080`), `--supervise`. |
| Out | `control_plane`: `structure`, `checksum` (each `sha256:...`), `serving` (`host:pid:id`), `since`. `stateous_version`: the schema version. `GET /health`: `workflow`, `checksum`. |

## Start a token

**Trigger**

Actor-initiated. A person runs `stateous token start`, or a program calls `Client.start` or `POST /tokens`. A [parallel state](#join-of-a-parallel-state) starts its child tokens with the same steps.

**Steps**

1. Check the token id. If a token with this id exists, answer it, and change nothing.
2. Refuse an id that differs only in case from an existing id.
3. Add the defaults of the context model, and check the context against the model.
4. Choose the transition from `START`: the guards read only the context.
5. If the target is a parallel state, check that each child can start.
6. Write the token at `START`, and record `started` and the event `__started__`.
7. Enter the first state: record `entered`, queue a task, and set the state's timeout. A parallel state starts its children in place of a task.
8. Answer the token.

All steps are one transaction.

**Actors**

- Human: a person who starts a token.
- AI: none.
- System: the client or the command, the control plane, the database.

**Events**

| On | Emitted |
|---|---|
| success | Ledger: `started`, `event_accepted` (`__started__`), `entered`, `task_queued`, and `timer_set` for a timeout. A parallel state: `branch_started` for each child. HTTP 201 with the token. |
| the token exists | HTTP 200 with the token as it is. No ledger entry. |
| a bad id | HTTP 422, `invalid_token_id`. No ledger entry. |
| a bad context, or no transition from `START` holds | HTTP 422, `invalid_context`. No ledger entry. |

**Data**

| | Fields |
|---|---|
| In | `token` (the id), `context` (a JSON object). |
| Out | A row of `tokens`: `token`, `state`, `status` (`active`), `visit` (1), `context`, `entered_at`, `parent`, `workflow`. A row of `tasks` (`queued`). A row of `timers` for a timeout. The answer: `token`, `state`, `status`, `visit`, `context`, `entered_at`. |

## Fire an event

**Trigger**

Actor-initiated. A person runs `stateous token fire`, or a program calls `Client.fire` or `POST /tokens/{id}/events/{event}`. A webhook is the usual caller.

**Steps**

1. Check the idempotency key and the payload as JSON.
2. If a ledger entry of the token has this key, answer "duplicate", and change nothing.
3. Refuse the event when the token ended, when the event is Stateous's own, or when the workflow does not declare it.
4. Check the payload against the event's model.
5. If the workflow collects the event and the token's state has no transition on it, hand it to [Collect an event](#collect-an-event). A paused token does too.
6. If the token is paused, hold the event. Else choose the transition: the guards read the context, the payload and the counts of events.
7. Move the token: leave the state, then enter the target, or complete the token at `END`.

All steps are one transaction. A refusal is recorded, and then the answer is the refusal.

**Actors**

- Human: a person, or a system outside, such as CI or a webhook.
- AI: none.
- System: the client or the command, the control plane, the database.

**Events**

| On | Emitted |
|---|---|
| success | Ledger: `event_accepted` (with the key), then `task_done` or `task_cancelled`, then `entered` and `task_queued`, or `completed`. HTTP 200 with the token. |
| a collected event | Ledger: `event_collected`, and a collector task. HTTP 200 with the token. See [Collect an event](#collect-an-event). |
| a paused token | Ledger: `event_deferred`. HTTP 200 with the token. |
| a duplicate key | HTTP 200 with `{"duplicate": true, "token": ...}`. No ledger entry. |
| an ended token | Ledger: `event_rejected`. HTTP 409, `token_not_active`. |
| an event that cannot move the token | Ledger: `event_rejected` with the reason. HTTP 409, `event_not_allowed`. |
| a bad payload or key | HTTP 422, `invalid_payload`. No ledger entry. |
| two guards match | Ledger: `failed` with the reason `... matched more than one guard ...`. HTTP 200 with the failed token. |
| no such token | HTTP 404, `token_not_found`. No ledger entry. |

**Data**

| | Fields |
|---|---|
| In | `token`, `event`, `payload` (optional), the header `Idempotency-Key` (optional, 1 to 256 characters). |
| Out | Ledger `event_accepted`: `event`, `payload`, `state`, and the key in the column `key`. The token's new `state`, `visit` and `status`. |

## Claim a task

**Trigger**

Event-initiated and scheduled. The claim loop of a supervisor starts after [Supervisor start](#supervisor-start) sent its outbox. It claims again at once after a task. A claim waits up to 1 second at the control plane for a task. It waits while `tasks` routines run.

**Steps**

1. The supervisor makes a request id, and sends `POST /tasks/claim` with its name, its states, the id and `wait`.
2. The control plane works out the holder of the call: the supervisor name, or what `holder_of` returns. A bad holder id is refused before anything changes.
3. Whatever the claim gets, even no task, it makes now the holder's last contact.
4. If the id repeats the supervisor's last claim, and its holder still holds that attempt, the control plane gives the same task again. It renews the lease.
5. Else, if the plane has `capacity`, it asks for the limits of this claim. Limits of one key that disagree are `invalid_argument`. It takes a **capacity lock** for each limit key, in sorted order, before any token lock. The order of locks in one claim: the `claims` row, the capacity locks, then the token try-locks. No other call takes a capacity lock. Then it reads the tasks of these states whose tokens are active, 20 at a time. It takes those reserved for the claim's holder first, then the queued ones, collector tasks included. Each group is oldest first. A task reserved for another holder is never a candidate. On Postgres, it skips a task whose token is locked by a different request. It checks the limits that match a task before it locks the token, and counts each limit once. If the task would pass `max`, it skips it without a lock. It tries the next one, on the next page if need be. A task that already counts is never skipped by that limit.
6. It deletes each row of `released_holders` for the holder whose labels are all in the claim's labels. It marks the task `claimed`, and records its holder and the time. A reserved task loses its reservation. It adds 1 to its attempt, and sets a lease of 2 minutes. For a state task whose state has a `run_limit`, it sets a timer of kind `run_limit` for this attempt, with `holder` and `attempt`.
7. It keeps the request id and the task in the table `claims`.
8. It answers the grant: the task, with the token's context, the routine's memory and `reserved`.
9. The supervisor runs the routine of the state. After a lost answer, it sends the claim again with the same id.

**Actors**

- Human: none.
- AI: none.
- System: the supervisor, the control plane, the database.

**Events**

| On | Emitted |
|---|---|
| a task | Ledger: `task_claimed` (`task`, `supervisor`, `holder`, `attempt`, `reserved`). HTTP 200 with the grant. Log: `task 2: testing of TICKET-1, attempt 1`. |
| no task | The control plane waits up to `wait` seconds for a ready task, then claims again. HTTP 204 if there is still none, also when limits hold back every task. No ledger entry. The supervisor claims again. |
| the same request again | HTTP 200 with the same grant. No new ledger entry. |
| a bad body | HTTP 422, `invalid_argument` or `invalid_body`, for example for a supervisor name of more than 256 characters. Log: `the control plane refused a claim: ...`. |
| no answer | Log: `... trying again in 1s`, then 2, 4, 8, 16 and 30 seconds. The same request id. |

**Data**

| | Fields |
|---|---|
| In | `supervisor`, `states` (a child's state is `<workflow>/<state>`, a collector task is `@event:<name>`), `request`. The limits from `capacity`: `key`, `max`, `labels`, `states`, `per_holder`, `counting`. |
| Out | The grant: `task`, `token`, `state`, `visit`, `attempt`, `context`, `memory`, `entered_by` (`name`), `reserved`, and for a collector task `kind`, `event` and `payload`. `holders.last_contact`. `tasks`: `status`, `attempt`, `claimed_by`, `holder`, `claimed_at`, `lease_until`. `claims`: `supervisor`, `request`, `task_id`, `attempt`. `timers`: a row of kind `run_limit`, for a state with a run limit. `released_holders`: the rows of the holder for these labels are deleted. |

## Heartbeat

**Trigger**

Scheduled. Every 30 seconds, while the supervisor has running routines.

**Steps**

1. The supervisor sends `POST /tasks/heartbeat` with its name and the ids of its running tasks.
2. The control plane works out the holder of the call. It moves the lease of each task that this holder still holds to 2 minutes from now, and makes now the holder's last contact.
3. It answers the other tasks as lost: the token left the state, the token was cancelled, or the lease ended.
4. The supervisor cancels the `async def` routine of each lost task, and drops its messages from the outbox. It ignores the result of a `def` routine.

**Actors**

- Human: none.
- AI: none.
- System: the supervisor, the control plane, the database.

**Events**

| On | Emitted |
|---|---|
| success | HTTP 200 with `{"lost": [...]}`. `tasks.lease_until` moves. No ledger entry. |
| a lost task | Log: `task 2 of TICKET-1: the control plane took it back; cancelling its routine`. |
| a refusal | Log: `the control plane refused a heartbeat: ...`. |
| no answer | Log: `...; trying again in 1s`, then 2, 4, 8, 16 and 30 seconds. Until an answer comes, the leases are not renewed. After 2 minutes, [Lease expiry](#lease-expiry) runs. |
| a different failure | Log: `a heartbeat failed`, with the error. The next heartbeat comes 30 seconds later. |

**Data**

| | Fields |
|---|---|
| In | `supervisor`, `tasks` (task ids, at most 1000). |
| Out | `lost` (task ids). `tasks.lease_until`. `holders.last_contact`. |

## Report an outcome

**Trigger**

Event-initiated: a routine returned or raised. Also actor-initiated: someone reports the event of a waiting task for the supervisor that holds it, with `Client.report(supervisor=...)` or `POST /tasks/{id}/report`.

**Steps**

1. While the routine runs, each note and memory write goes to the outbox, then to the control plane, in order.
2. The supervisor turns the result into an outcome: an event, `waiting` for `None`, or `failed` for an exception or a bad result. A collector handler gives `done`.
3. It waits until the notes and memory writes are sent. Then it writes the report to the outbox, and sends it with the attempt of its grant.
4. The control plane checks that the task is still worked on, by the holder of the call, on this attempt. A report, note or memory write that it accepts makes now the holder's last contact.
5. A report of a state task, of any kind, stops the attempt's run limit. A collector task reports as in [Collect an event](#collect-an-event). `failed`: it counts a failed attempt. It queues the task again while retries are left. Else the token gets the event `error`, or fails.
6. `waiting`: it saves the context changes and the timers, and the task waits.
7. An event: it checks the event and the payload, and chooses the transition with the changed context. A paused token holds the event.
8. It saves the context changes and the timers, and moves the token as in [Fire an event](#fire-an-event).
9. The supervisor removes the report from the outbox when the control plane accepts it or refuses it.

**Actors**

- Human: a person who reports a waiting task for its supervisor.
- AI: an agent in the routine, when the routine runs one.
- System: the routine, the supervisor, the outbox, the control plane, the database.

**Events**

| On | Emitted |
|---|---|
| an event | Ledger: `context_changed` (if any), `timer_set` (if any), `event_accepted`, `task_done`, then `entered` and `task_queued`, or `completed`. Log: `task 2 of TICKET-1: reported passed`. |
| `waiting` | Ledger: `task_waiting`. |
| `done`, of a collector task | Ledger: `task_done`. See [Collect an event](#collect-an-event). |
| `done`, of a state task | HTTP 422, `invalid_argument`. Nothing changes. |
| `failed`, retries left | Ledger: `task_failed` (`error`), `task_retrying` (`attempt`). The task is `queued` again. |
| `failed`, no retries left | Ledger: `task_failed`, then `event_accepted` for `error`, or `failed` with the reason. |
| a note | Ledger: `note` (`task`, `text`). HTTP 204. |
| a memory write | Ledger: `memory_set` or `memory_deleted` (`state`, `memory_key`). Never the value. HTTP 204. |
| an event that the state cannot emit, or that no guard takes | Ledger: `event_rejected`. HTTP 409, `event_not_allowed`. The supervisor reports a failure: `the control plane refused the report: ...`. |
| an attempt that is over | HTTP 409, `attempt_over`. Log: `task 2 of TICKET-1: the control plane refused the report: ...`. The supervisor drops it. |
| a task that this holder does not hold now | HTTP 409, `task_not_held`, for example after the lease ended and the task was queued again. The supervisor sends a heartbeat to check, then drops the report. |
| no such task | HTTP 404, `task_not_found`. The supervisor drops the report. |
| a report, note or memory write without `supervisor` | HTTP 422, `invalid_body`. Nothing changes. |
| a bad context change | HTTP 422, `invalid_context`. The supervisor reports a failure. |
| no answer | Log: `...; trying again in 1s`, then 2, 4, 8, 16 and 30 seconds. The report stays in the outbox. |
| no answer at a stop | Log: `task 2 of TICKET-1: the control plane cannot be reached; the report stays in the outbox for the next start`. |

**Data**

| | Fields |
|---|---|
| In | `kind` (`event`, `waiting`, `failed`, `done`), `event`, `payload`, `error`, `context` (the routine's writes), `schedules` (`event`, `payload`, `after`), `attempt`, `supervisor` (required, as for a note and a memory write). |
| Out | The token: `context`, `state`, `visit`, `status`. `tasks.status`. New rows of `timers`. The answer: the token. |

## Lease expiry

**Trigger**

Scheduled. Each tick of the clock of [Serve](#serve), about each second, looks for claimed tasks whose leases ended.

**Steps**

1. Find each claimed task with a lease that ended.
2. For each task, in its own transaction: read it again. Skip it when it is no longer claimed, or when a heartbeat renewed it.
3. End the lease. If the task is a state task and its state has `on_silence="wait"`, go to step 5. A collector task never waits. Else count a failed attempt with the reason `<supervisor> stopped answering: no heartbeat for 2 minutes`.
4. Continue as a `failed` report: queue the task again while retries are left. Else the token gets `error`, or fails.
5. Under `wait`: count no failure. Reserve the task for its holder, and cancel the token's run-limit timers. The next claim of that holder is the next attempt.

**Actors**

- Human: none.
- AI: none.
- System: the clock, the control plane, the database.

**Events**

| On | Emitted |
|---|---|
| `on_silence="wait"` | Ledger: `task_silent` (`holder`, `attempt`). The task is `reserved`. No failure is counted. |
| retries left | Ledger: `task_failed` (`build-box-1 stopped answering: no heartbeat for 2 minutes`), `task_retrying`. The task is `queued`. |
| no retries left | Ledger: `task_failed`, then `event_accepted` for `error`, or `failed` with the reason `'coding' failed, and has no transition on 'error': ...`. |
| a paused token, no retries left | Ledger: `task_failed`, then `event_deferred` for `error`. |
| a late report of that attempt | HTTP 409, `attempt_over` (a new attempt started) or `task_not_held`. |

**Data**

| | Fields |
|---|---|
| In | `tasks`: `status`, `lease_until`, `claimed_by`, `holder`, `attempt`. The state's `retries` and `on_silence`. |
| Out | `tasks`: `status` (`queued`, `reserved` or `failed`), `claimed_by` (cleared for a retry or silence), `lease_until` (cleared), `failures` (not changed by silence), `reserved_for` (the holder, under `wait`). The routine's own timers of the attempt are cancelled. |

## Timer fires

**Trigger**

Scheduled. Each tick of the clock of [Serve](#serve) looks for pending timers that are due, of active tokens.

**Steps**

1. Find each pending timer that is due, in the order of its time.
2. For each timer, in its own transaction: read it again. Skip it when the token is not active, or when the token left the state and visit of the timer.
3. For a run limit: skip it, and cancel it, unless the task of the token is still claimed at the attempt that the timer names.
4. Mark the timer `fired`, and record `timer_fired`.
5. Route its event as in [Fire an event](#fire-an-event). A collected event goes to [Collect an event](#collect-an-event). A run limit and a release go to the own-event step instead. A release reads the task's holder again, and sends `holder_lost`. A transition takes the event; else, or when every guard misses, record `event_dropped` with the reason, and the token stays.
6. When the event cannot move the token: a timeout fails the token. A routine's timer records the refusal, and the token stays.

**Actors**

- Human: none.
- AI: none.
- System: the clock, the control plane, the database.

**Events**

| On | Emitted |
|---|---|
| success | Ledger: `timer_fired` (`event`), then `event_accepted` and the move. |
| a timeout that no transition takes | Ledger: `timer_fired`, then `failed` with the reason `'coding' timed out: ...`. |
| a routine's timer that cannot move the token | Ledger: `timer_fired`, `event_rejected`. |
| a run limit that no transition takes | Ledger: `timer_fired`, then `event_collected` when the workflow has a collector for it, else `event_dropped` (`event`, `reason`). The token stays. |
| the token left the state | Nothing. A move cancels the timers of the state. |

**Data**

| | Fields |
|---|---|
| In | `timers`: `token`, `state`, `visit`, `event`, `payload`, `due_at`, `kind` (`timeout`, `timer`, `run_limit` or `release`). For a run limit, `payload` is `holder` and `attempt`. For a release, it is `holder` and `reason`; `tasks`: `holder`, read again when it fires. |
| Out | `timers.status` (`fired`). The token's move. |

## Holder goes quiet

**Trigger**

Scheduled. Each tick of the clock of [Serve](#serve), after [Timer fires](#timer-fires).

**Steps**

1. Find the tasks of kind `state` that a holder has (claimed, waiting or reserved for it), of active tokens, and that have no quiet mark. Skip a holder whose contact is newer than the shortest `quiet_after`.
2. For each token, in its own transaction: read it again under its lock.
3. Take the holder's last contact. If `now - last contact` is less than the `quiet_after` of the token's state, or of the plane, skip the token.
4. Insert a quiet mark for the holder and the token, with `since` set to the last contact.
5. Fire `holder_quiet` as an own event of Stateous: a transition takes it; with no transition at all and a collector, [Collect an event](#collect-an-event) takes it; else, or when every guard misses, record `event_dropped` with the reason, and the token stays. A paused token is skipped, and checked again after resume.

**Actors**

- Human: none.
- AI: none.
- System: the clock, the control plane, the database.

**Events**

| On | Emitted |
|---|---|
| a transition takes it | Ledger: `event_accepted` for `holder_quiet`, with `{"holder", "since"}`, and the move. |
| no transition, or no guard matches | Ledger: `event_dropped` (`event`, `reason`). The token stays. |
| the holder is in contact | Nothing. |
| a second tick in the same absence | Nothing: the quiet mark stays until [Holder comes back](#holder-comes-back). |

**Data**

| | Fields |
|---|---|
| In | `holders.last_contact`. `tasks`: `token`, `state`, `status`, `holder`, `reserved_for`, `kind`. The state's `quiet_after`, or the plane's. |
| Out | `quiet_marks`: `holder`, `token`, `since`. The payload `holder`, `since`. |

## Holder comes back

**Trigger**

Event-initiated: a holder made contact after a quiet mark was set. It runs at the next tick of the clock of [Serve](#serve), not in the contacting call.

**Steps**

1. Find each quiet mark whose holder's last contact is later than the mark's `since`.
2. For each mark, in its own transaction: read the token under its lock, and delete the mark.
3. Skip the token when it is not active, or when its task is no longer claimed, waiting or reserved for that holder.
4. Fire `holder_back` as an own event of Stateous, as in [Holder goes quiet](#holder-goes-quiet).

**Actors**

- Human: none.
- AI: none.
- System: the clock, the control plane, the database.

**Events**

| On | Emitted |
|---|---|
| a transition takes it | Ledger: `event_accepted` for `holder_back`, with `{"holder", "quiet_since"}`, and the move. |
| no transition, or no guard matches | Ledger: `event_dropped`. The token stays. |
| another holder has the task now | Nothing. The mark is deleted. |

**Data**

| | Fields |
|---|---|
| In | `quiet_marks`: `holder`, `token`, `since`. `holders.last_contact`. |
| Out | `quiet_marks` (the row is deleted). The payload `holder`, `quiet_since`. |

## Collect an event

**Trigger**

Event-initiated: an event reaches a token whose state has no transition on it, and the workflow has a collector for it. A person fires it ([Fire an event](#fire-an-event)), or a routine's timer fires it ([Timer fires](#timer-fires)). The clock fires `holder_quiet`, `holder_back` and `run_limit` ([Holder goes quiet](#holder-goes-quiet), [Holder comes back](#holder-comes-back)). Actor-initiated: a supervisor claims and reports a collector task, with `POST /tasks/claim` and `POST /tasks/{id}/report`.

**Steps**

1. Decide at the caller: the collector takes the event only when the token's state has no transition on it at all. A state with a transition on it, where no guard passes, never collects it.
2. Record `event_collected` with the key, `event`, `payload` and `state`. Queue a task of kind `collect` with the event, its payload, and the token's state and visit. Nothing else changes: not the state, the visit, the timers or the state task.
3. Tell the supervisors that `@event:<name>` has a task, when the token is active. A paused token tells them on resume.
4. A supervisor claims `@event:<name>`, as in [Claim a task](#claim-a-task). The claim starts no run limit.
5. The handler returns, and the supervisor reports `done` with the context changes and timers. The control plane applies them to the token's current state and visit, also at a paused token, and marks the task `done`.
6. Any other outcome, or a lease that ended, is a failed attempt. Queue the task again while the failures stay within the event's `retries`. Else record `collect_failed`. The token gets no `error`.
7. A token that ends cancels its collector tasks. A token that leaves the state keeps them.

**Actors**

- Human: none, or the person whose webhook fired the event.
- AI: an agent in the handler, when it runs one.
- System: the control plane, the supervisor, the clock, the database.

**Events**

| On | Emitted |
|---|---|
| the event is collected | Ledger: `event_collected` (`event`, `payload`, `state`, and the key). A fired event answers HTTP 200 with the token. |
| a repeated key | HTTP 200 with `"duplicate": true`. No second task. |
| a report `done` | Ledger: `context_changed` and `timer_set` (if any), then `task_done`. |
| a failed attempt, retries left | Ledger: `task_failed`, `task_retrying`. The task is `queued`. |
| a failed attempt, no retries left | Ledger: `task_failed`, `collect_failed` (`task`, `event`). The token stays. |
| the token ended | Ledger: `task_cancelled`. |
| `done` on a state task, or a memory write on a collector task | HTTP 422, `invalid_argument`. Nothing changes. |

**Data**

| | Fields |
|---|---|
| In | `event`, `payload`. The graph's `collect` and the event's `collect` and `retries`. |
| Out | `tasks`: `kind` (`collect`), `event`, `payload`, `state`, `visit`, `status`, `attempt`, `failures`. The grant: `kind`, `event`, `payload`, `state` (`@event:<name>`), `memory` (empty). The outcome `done`: `context`, `schedules`. |

## Release a holder

**Trigger**

Actor-initiated. A person or a program calls `release_holder`, `cancel_release` or `release_all`, or `POST` and `DELETE /tokens/{id}/release` or `POST /holders/{id}/release-all`. Scheduled: the timer of `release_holder(at=...)` falls due, at a tick of the clock of [Serve](#serve). Event-initiated: a token enters a `same_holder_of` state for a holder that `release_all` released.

**Steps**

1. `release_holder` and `cancel_release`: the authorizer checks `release` first, with the token's labels and its target (token, state, holder). Then refuse a token that is not active. Then refuse a token with no task that has a holder. Then refuse a state with no transition on `holder_lost`.
2. `release_holder` with no time: fire `holder_lost` with `reason: "released"` at once. With a time that has a zone: cancel the token's pending release timer, add one tied to the current visit, and record `release_set`.
3. `cancel_release`: cancel the pending release timer and record `release_cancelled`. With none pending, change nothing.
4. `release_all`: refuse a holder that is not 1 to 256 characters. Replace the row in `released_holders` for the holder and equal labels. Then find the active or paused tokens, with the labels, whose task the holder has.
5. For each of those tokens, in its own transaction: read it under its lock, and skip it if it moved on. List it in `refused` if the authorizer refuses `release`, and in `skipped` if its state has no transition on `holder_lost`. Else fire `holder_lost` with `reason: "revoked"`, and list it in `released`.
6. A due release timer fires `holder_lost` with `reason: "released"`, for the holder of the token's task at that time.
7. A token enters a `same_holder_of` state, and its holder has a row in `released_holders` with the token's labels. Then cancel the new task at once. Then fire `holder_lost` with `reason: "revoked"`. The silence path never does this.
8. `holder_lost` is an own event of Stateous, as in [Holder goes quiet](#holder-goes-quiet). A paused token holds it until resume.

**Actors**

- Human: the operator.
- AI: none.
- System: the client or the command, the control plane, the clock, the database.

**Events**

| On | Emitted |
|---|---|
| `release_holder` now, a transition takes it | Ledger: `event_accepted` for `holder_lost`, with `{"holder", "reason"}`, and the move. The task is cancelled, so the next heartbeat lists it in `lost`. HTTP 200 with the token. |
| `release_holder` with a time | Ledger: `release_set` (`holder`, `at`). Then `timer_fired` and `event_accepted` when it falls due. |
| `cancel_release` with a release pending | Ledger: `release_cancelled` (`holder`). HTTP 200 with the token. |
| `cancel_release` with none pending | HTTP 200 with the token. No ledger entry. |
| no transition, or no guard matches | Ledger: `event_dropped`. The token stays. |
| a refusal | HTTP 409 with `token_not_active`, `no_holder` or `no_holder_lost`; 422 with `invalid_argument`; 403 with `forbidden`. Nothing changes. |
| `release_all` | HTTP 200 with `released`, `skipped` and `refused`. |
| a reservation for a released holder | Ledger: `task_cancelled`, then `event_accepted` for `holder_lost` with `reason: "revoked"`. |

**Data**

| | Fields |
|---|---|
| In | `holder`, `labels`, `at`. `tasks`: `token`, `status`, `holder`, `reserved_for`. `timers`: a row of kind `release`. |
| Out | `released_holders`: `holder`, `labels`, `at`. `timers`: a row of kind `release`, with the payload `holder` and `reason`. The payload `holder`, `reason`. `ReleaseAll`: `released`, `skipped`, `refused`. |

## Take a lock

**Trigger**

Event-initiated: a token moves into a state with `holds=`, in [Start a token](#start-a-token), [Fire an event](#fire-an-event), [Report an outcome](#report-an-outcome) or [Timer fires](#timer-fires). Also: a token leaves such a state, ends, or is cancelled.

**Steps**

1. Before the move, render the key of the target state's lock from the token's labels and context. A missing label or field, or a key over 256 characters, refuses the event with `invalid_context`.
2. If the token holds the same lock now with another key, refuse the event with `invalid_context`. Nothing changes.
3. On Postgres, take the lock of each key involved, after the token's family lock, in sorted order. The keys are sorted for one token's move. A cascade in one family transaction can take them out of order. Postgres then stops one transaction, the call runs once more, and the tick grants anything left over.
4. Leave any queue that the token waits in. Release each lock that the target state does not hold, for the same key: delete its row, and record `lock_released`.
5. Enter the state and queue its task. If the token holds the key already, keep it. If nobody holds the key and nobody waits, take it: record `lock_acquired`.
6. Else make the task `lock_wait`, add the token at the end of the key's queue, and record `lock_waiting`. No supervisor is told.
7. After the commit, before the call returns, start [Grant a lock](#grant-a-lock) for each lock that was released.

**Actors**

- Human: the person or the program whose call moved the token.
- AI: none.
- System: the control plane, the database.

**Events**

| On | Emitted |
|---|---|
| the lock is taken | Ledger: `lock_acquired` (`lock`, `key`), after `task_queued`. |
| the token waits | Ledger: `lock_waiting` (`lock`, `key`, `position`). The task is `lock_wait`. |
| the lock is released | Ledger: `lock_released` (`lock`, `key`). |
| a key that cannot be rendered, or changed while held | Ledger: `event_rejected`. HTTP 422, `invalid_context`. A start records nothing. |

**Data**

| | Fields |
|---|---|
| In | The graph's `locks` (`key` template) and the state's `holds`. The token's labels and context. |
| Out | `locks`: `scope`, `name`, `key`, `token`, `since`. `lock_queue`: `id`, `scope`, `name`, `key`, `token`, `at`. `tasks`: `status` `lock_wait`. |

## Grant a lock

**Trigger**

Event-initiated: [Take a lock](#take-a-lock) released a lock, and its transaction committed. Scheduled: each tick of the clock of [Serve](#serve) grants each free lock that still has waiters.

**Steps**

1. Read the first token in the key's queue, with no lock held. Stop if nobody waits, or if the key is held: its holder grants it on release.
2. Take the waiter's family lock, the only one of this transaction. On Postgres, take the key's lock after it.
3. Read the queue and the key again. If either changed, look again in a new transaction.
4. Delete the waiter's row from the queue. A row of a token that ended, or with no `lock_wait` task, is stale: go on to the next in line.
5. Give the key to the waiter, and record `lock_acquired`.
6. With `same_holder_of`, reserve the task for that holder, as in [Release a holder](#release-a-holder). A released holder gets no reservation: the task is cancelled, and the token gets `holder_lost`.
7. Else queue the task. Tell the supervisors when the token is active; a paused token tells them on resume.
8. An error after the releasing commit is logged, never raised. The releasing call returns as usual, and the clock grants the lock later.

**Actors**

- Human: none.
- AI: none.
- System: the control plane, the clock, the database.

**Events**

| On | Emitted |
|---|---|
| the lock is granted | Ledger: `lock_acquired` (`lock`, `key`). The task is `queued` or `reserved`. |
| a released holder | Ledger: `task_cancelled`, then `event_accepted` for `holder_lost` with `reason: "revoked"`. |
| the grant failed | Log: `granting lock 'L' failed; the clock grants it`. The lock stays free with its waiters. |

**Data**

| | Fields |
|---|---|
| In | `lock_queue`: the first row of the key. `locks`: no row for the key. `tasks`: the waiter's `lock_wait` task. |
| Out | `locks`: a row for the waiter. `lock_queue`: its row deleted. `tasks`: `status` `queued` or `reserved`, `reserved_for`. |

## Reset counts

**Trigger**

Actor-initiated. A person runs `stateous token reset-counts`, or a program calls `ControlPlane.reset_counts`, `Client.reset_counts` or `POST /tokens/{id}/counts/reset`.

**Steps**

1. The control plane checks the authorizer with the action `reset_counts`, the token's labels, and the target with `events` set to the names.
2. With an idempotency key that the token's ledger already has, answer the token and stop.
3. Refuse a list that is empty, longer than 64, or has a repeated name. Refuse a name that no event of the workflow or of Stateous has.
4. Refuse a token that ended.
5. Record `counts_reset` with the names. Later, a guard counts an event from the last `counts_reset` that names it.

**Actors**

- Human: the operator.
- AI: none.
- System: the client or the command, the control plane, the database.

**Events**

| On | Emitted |
|---|---|
| success | Ledger: `counts_reset` (`events`, and the key). HTTP 200 with the token. |
| the same key again | HTTP 200 with the token. No ledger entry. |
| a bad list | HTTP 422, `invalid_argument`. |
| an ended token | HTTP 409, `token_not_active`. |
| the authorizer refuses | HTTP 403, `forbidden`. |
| no such token | HTTP 404, `token_not_found`. |

**Data**

| | Fields |
|---|---|
| In | The token id, `events` (a list of names), and an optional idempotency key. |
| Out | `ledger`: one row of kind `counts_reset`, with `data.events` and `key`. No other table changes. |

## Pause and resume

**Trigger**

Actor-initiated. A person runs `stateous token pause` or `stateous token resume`, or a program calls the client or `POST /tokens/{id}/pause` and `/resume`.

**Steps**

1. Refuse a child token: steer its top token.
2. Pause: refuse a token that is not active. Set the status `paused`, also for each active child.
3. While the token is paused, no supervisor gets its queued tasks, and its timers do not fire. Each event that arrives is held, with its place in the order of arrival.
4. Resume: refuse a token that is not paused. Move each pending timer later by the paused time, and set the status `active`.
5. Apply the held events of the token and its children, in the order that they arrived. Drop a held event that no longer fits, and record why. A held `holder_lost` that no longer fits is dropped too, and the token does not fail. Only `error`, `timeout` and `joined` that cannot apply fail the token.

**Actors**

- Human: the operator.
- AI: none.
- System: the client or the command, the control plane, the database.

**Events**

| On | Emitted |
|---|---|
| pause | Ledger: `paused`. HTTP 200 with the token. |
| an event while paused | Ledger: `event_deferred` (`event`, `payload`, `arrival`). For a report: also `state`, `visit`, `task`, `context`, `schedules`. |
| resume | Ledger: `resumed`, then `event_replayed` and the move, or `event_dropped` (`event`, `reason`) for each held event. HTTP 200. |
| a token in the wrong status | HTTP 409, `token_not_active`. |
| a child token | HTTP 409, `child_token`. |
| no such token | HTTP 404, `token_not_found`. |

**Data**

| | Fields |
|---|---|
| In | The token id. |
| Out | `tokens.status`. `timers.due_at`. The held events, as ledger entries. |

## Cancel

**Trigger**

Actor-initiated. A person runs `stateous token cancel`, or a program calls `Client.cancel` or `POST /tokens/{id}/cancel`. Event-initiated for a child token: its parent left the parallel state, failed, or was cancelled.

**Steps**

1. Refuse a child token: cancel its top token.
2. Refuse a token that is not active or paused.
3. Drop each held event of a paused token.
4. Cancel the tasks of the state, its pending timers, and each live child.
5. Set the status `cancelled`, and delete the token's memory.
6. At its next heartbeat, the supervisor of a claimed task learns that the task is lost.

**Actors**

- Human: the operator.
- AI: none.
- System: the client or the command, the control plane, the database.

**Events**

| On | Emitted |
|---|---|
| success | Ledger: `event_dropped` (a paused token), `task_cancelled`, `cancelled`. HTTP 200 with the token. A child: `cancelled` with a `reason`. |
| an ended token | HTTP 409, `token_not_active`. |
| a child token | HTTP 409, `child_token`. |
| no such token | HTTP 404, `token_not_found`. |

**Data**

| | Fields |
|---|---|
| In | The token id. |
| Out | `tokens.status` (`cancelled`). `tasks.status` (`cancelled`). `timers.status` (`cancelled`). The rows of `memory` of the token are deleted. |

## Purge

**Trigger**

Actor-initiated. A person runs `stateous token purge`, or a program calls `Client.purge`, `ControlPlane.purge` or `POST /tokens/{id}/purge`. A notice handler can call it too, for example at the `cancelled` notice of a token; that is the developer's code, not Stateous's.

**Steps**

1. Find the token in the call's scope. No such token: answer that nothing was purged, and stop.
2. Take the lock of the token's family, and read the token. No such token: answer that nothing was purged.
3. Ask the authorizer, with the action `purge`, the labels that it read, and the target: the token and its holder.
4. Refuse a child token: purge its top token.
5. Find each token below it: the children of each visit of each parallel state, and their children.
6. Refuse the purge when the token or any token below it is active or paused.
7. In one transaction, delete their rows of `ledger`, `tasks`, `timers`, `memory`, `token_labels`, `start_keys` and `tokens`. Delete the rows of `notices` of the family that no deliverer holds now. Do not touch `claims`: a purge holding the family's lock never waits for a row of `claims`.
8. A supervisor that still runs a routine of a purged task learns at its next heartbeat that the task is lost. Its report gets `task_not_found`, and it removes the message from its outbox.

**Actors**

- Human: the operator.
- AI: none.
- System: the client or the command, the control plane, the database.

**Events**

| On | Emitted |
|---|---|
| success | No ledger entry: the ledger of the token is deleted too. Log: `purged token TICKET-1 and 2 child token(s)`. HTTP 200 with `{"token": "TICKET-1", "purged": 3}`. |
| no such token | HTTP 200 with `{"token": "TICKET-1", "purged": 0}`. Nothing else. |
| an active or paused token, or a child of it | HTTP 409, `token_live`. Nothing is deleted. |
| a child token | HTTP 409, `child_token`. Nothing is deleted. |
| the authorizer refuses | HTTP 403, `forbidden`. Nothing is deleted. |

**Data**

| | Fields |
|---|---|
| In | The token id; the caller and the scope, from the transport. |
| Out | The answer: `token` (the id that the call named) and `purged` (how many tokens were deleted). The rows of the token and its children are gone from every table. A row of `claims` can keep the bare id of a purged task. |

## Join of a parallel state

**Trigger**

Event-initiated. A child token completes or fails. Its parent is in the parallel state that started the child.

**Steps**

1. Find the parent. Stop when the parent is not active, or left the state that started the child.
2. With `join="all"`, wait until each child of the state ended. With `join="any"`, continue at once.
3. Make the payload of `joined`: one entry for each child that ended (`all`), or for this child (`any`).
4. Route `joined` on the parent, as in [Fire an event](#fire-an-event). The guards can read `branches`.
5. When the parent leaves the state, cancel each child that has not ended.
6. When no transition takes `joined`, the parent fails.

All steps are in the transaction in which the child ended.

**Actors**

- Human: none.
- AI: none.
- System: the control plane, the database.

**Events**

| On | Emitted |
|---|---|
| the join is met | Ledger of the parent: `event_accepted` for `joined`, then the move. Each other live child: `cancelled` with the reason `the parent left 'reviews' on 'joined'`. |
| the join is not met yet | Nothing. |
| no transition takes `joined` | Ledger of the parent: `failed` with the reason `the join of 'reviews' cannot move the token: ...`. |

**Data**

| | Fields |
|---|---|
| In | The child's `status` and `state`, and the payload of the event that brought it into that state. The state's `join`. |
| Out | The payload `{"branches": [...]}`: for each child, `workflow`, `token`, `status`, `final`, `payload`. |

## Supervisor start

**Trigger**

Actor-initiated. A person runs `stateous supervise FOLDER`, or `stateous serve --supervise FOLDER`.

**Steps**

1. Read `stateous.yaml`, and the checksum in `contract.py`.
2. Open the outbox, `.stateous/outbox.db`, with a lock. A second supervisor on the folder cannot open it.
3. Ask the control plane for `GET /health`. When it cannot be reached, try again after 1, 2, 4, 8, 16, then every 30 seconds.
4. Compare the checksum of the control plane with the checksum of `contract.py`.
5. Import each Python file of the folder, and find the routines.
6. Start the heartbeat loop and the claim loop.
7. Before the first claim, send the messages that are left in the outbox, in order. A message whose task has an earlier message that did not go stays.
8. Then start to [claim tasks](#claim-a-task).

**Actors**

- Human: the operator.
- AI: none.
- System: the `stateous` command, the supervisor, the outbox, the control plane.

**Events**

| On | Emitted |
|---|---|
| success | Log: `build-box-1 serves draft, review; the control plane is http://127.0.0.1:8080`. |
| the control plane cannot be reached | Log: `cannot reach the control plane at <url> (...); trying again in 1s`, then 2, 4, 8, 16 and 30 seconds. The supervisor claims no task until it gets an answer. |
| the URL is not a Stateous control plane | stderr: `error: <url> did not answer as a Stateous control plane: ...`. Exit code 1. |
| messages left | Log: `sending 2 message(s) left in the outbox`, then one line for each report. |
| a contract for a different graph | stderr: `error: ... is for another version of the workflow ...: run stateous init supervisor ... again`. Exit code 1. |
| a second supervisor on the folder | stderr: `error: another supervisor runs on <folder> now: stop it, or use another folder`. Exit code 1. |
| no routine, two routines for a state, or a file that does not import | stderr: `error: <sentence>`. Exit code 1. |
| the first stop signal | Log: `stopping: no new tasks; waiting for 1 routine(s) (signal again to stop now)`. Exit code 0 when the routines end. |
| the second stop signal | Log: `stopping now: cancelling 1 routine(s)`. Exit code 1. |

**Data**

| | Fields |
|---|---|
| In | `stateous.yaml`: `url`, `tasks`, `name`. `contract.py`: `__checksum__`, the states. `GET /health`: `workflow`, `checksum`. The outbox: `messages`. |
| Out | The served states. The messages of the outbox, sent and removed. |

## See also

- [The event graph](event-graph.md): how these workflows start each other.
- [The data](data.md): the tables, the outbox, and the rows of one token.
- [Reliability](../concepts/reliability.md): the guarantees that these workflows give.
- [The HTTP API](../reference/http.md): the routes that start these workflows.
- [The commands](../reference/cli.md): the commands that start these workflows.
