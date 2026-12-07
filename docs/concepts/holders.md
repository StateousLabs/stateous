# Holders

## In one sentence

A holder is who holds a task, and Stateous records it when a supervisor claims the task.

## Why it exists

A task must be held by one party. The control plane needs to know which one, so that only that party can report on the task.

A supervisor's name is not always the right answer. Your product may run many supervisors for one user, or one supervisor for many users. So Stateous lets your code name the holder of each call.

## How it works

The **holder of a call** is a string. The control plane works it out from the call, and it records it when a supervisor claims a task.

- With no `holder_of`, the holder is the supervisor's name. It is 1 to 256 characters, and any characters.
- With `ControlPlane(..., holder_of=fn)`, the holder is what `fn(caller, supervisor)` returns. `caller` is the caller that the transport gave.
- A value from `holder_of` is a holder id: 1 to 128 characters from `[A-Za-z0-9._:-]`. Any other value is refused with `invalid_argument`.
- `holder_of` runs just before the call's transaction. So a bad value changes nothing.
- `ControlPlane.holder_for(supervisor, caller=...)` gives the holder that a call would get.

**What is recorded.** The claim stores the holder and the time of the claim on the task. The ledger entry `task_claimed` has the fields `holder` and `reserved`. `reserved` says whether the task was reserved for the holder before the claim. A repeated claim gets the same `reserved` again.

A heartbeat, a report, a note and a memory write each get their holder in the same way. The control plane compares it with the recorded holder only. The supervisor's name is kept as information.

- A report, a note or a memory write from another holder is refused with `task_not_held`.
- A heartbeat from another holder never fails. The task is in `lost`, and its lease is not renewed.
- A token shows `holder`: who holds its task now, while the task is claimed, waiting or reserved. For a reserved task, it is the holder it is reserved for. It is `null` at other times.
- A task keeps its last holder when it ends.

**Keep a task with one holder: `same_holder_of`.** Say a person works on a ticket, and a review must go to that same person. Name the earlier state:

```python
review = flow.state("review", same_holder_of=coding)
```

When a token enters `review`, its task is **reserved** for the holder of the token's latest task of `coding`. That is the holder of its last claim, in any visit and any attempt. Only a claim of that holder can take it. The grant says `"reserved": true`. A reserved task is claimed with `POST /tasks/claim` like any task: the states, the labels and the holder must match.

- If the latest task of `coding` was never claimed, the task is not reserved. It is queued, and open to every holder. This happens, for example, when `timeout` cancelled the task of `coding`.
- When the token leaves the state, a reserved task is cancelled, as a queued task is.
- A paused token's reserved task waits. On resume, the control plane tells the holder again.

**The claim order.** A claim takes, among the tasks it may take:

1. the tasks reserved for the claim's holder, the oldest first;
2. then the open tasks, the oldest first.

"Oldest" is the lowest task id in each group. A task reserved for another holder is never taken. A waiting claim wakes for a task reserved for its holder, and for an open task. It does not wake for a task reserved for another holder.

**Count a holder's tasks.** `plane.count_holder(holder, labels=None)` counts the tasks of tokens that have the labels. A task counts if it is claimed or waiting with that holder, or reserved for it. The count is soft, like `count_claimed`.

**Compile checks.** `compile` refuses a workflow in these cases:

- `same_holder_of` names the state itself, a parallel state, START, END, or a state of another workflow.
- A path from START reaches the state without passing the named state.
- The state has `same_holder_of` or `on_silence="wait"`, and no transition on `holder_lost` with no guard. A guard that does not hold would drop the event. The token would keep a lost holder. `otherwise=True` counts as no guard. The graph file is checked the same way when it loads.
- `on_silence` is not `"retry"` or `"wait"`.
- The `holder_lost` transitions can loop back through `same_holder_of` states. A transition on `holder_lost` must not lead back into a `same_holder_of` state through other `same_holder_of` states. Else a released holder could make the token move without end.

### Silence is not a failure

A person can leave the screen for an hour. Their supervisor then sends no heartbeat, and the lease ends. Say that this is not a failed attempt:

```python
coding = flow.state("coding", retries=2, on_silence="wait")
flow.transition(coding, triage, on="holder_lost")
```

The default is `on_silence="retry"`: an ended lease is a failed attempt, as in 0.6. With `"wait"`, an ended lease is silence:

- The failures of the task stay as they are. `retries` counts failed reports only. Under `on_silence="retry"`, an ended lease also counts toward `retries`.
- The task is reserved for its holder. Only that holder can claim it. The next claim is the next attempt, and the grant carries the saved memory and says `"reserved": true`.
- A report of the old attempt is refused with `attempt_over`.
- The history shows `task_silent` with the `holder` and the `attempt`.
- The run limit of the token stops.
- A holder that was released keeps the reservation. A release ends a reservation only when a `same_holder_of` state is entered, or a lock is granted.

A state with `on_silence="wait"` needs a transition on `holder_lost` with no guard, as a state with `same_holder_of` does.

### Presence: is the holder still there?

A holder can go away for hours: a laptop closes, a person leaves. Stateous tells the workflow, so that a transition can react.

**Contact** is the time of the holder's last call. Any claim counts, also one that gets no task. So do a heartbeat, a report, a note and a memory write. A call that is refused changes nothing, its contact included.

There is one contact for each holder, in all scopes. A claim in scope `a` is contact in scope `b` too.

**`holder_quiet`.** The token gets `holder_quiet` when its holder made no contact for `quiet_after`. The payload is `{"holder": ..., "since": ...}`. `since` is the last contact, as ISO 8601 with `Z`.

- Set `quiet_after` on a state: `flow.state("review", quiet_after="5m")`. Else the plane's `quiet_after` holds. It is `"15m"` unless `ControlPlane(..., quiet_after=...)` sets another.
- It looks at tasks that are claimed, waiting or reserved. A queued task has no holder.
- The clock checks at each tick. A holder gets one `holder_quiet` for each token in each absence.
- A token with no transition on `holder_quiet`, or whose guards all miss, records `event_dropped`. The token stays.

A claimed task under the default `on_silence="retry"` cannot be quiet before its lease ends. A heartbeat is contact, and a lease that ends queues the task again. A `quiet_after` under 2 minutes can still make it quiet.

A transition on `holder_quiet` or `holder_back` moves the token. So a self-loop enters the state again, and cancels the holder's task. To be told without moving, leave the transition out: the event is recorded as `event_dropped`. Or collect the event with a collector.

**`holder_back`.** After a `holder_quiet`, the holder makes contact again. At the clock's next tick, each token that was told gets `holder_back`, with `{"holder": ..., "quiet_since": ...}`. The call itself fires nothing.

- It goes only to a token that was told `holder_quiet`, and only while that holder still has the token's task.
- If another holder has the task now, nothing fires. The control plane forgets the mark.
- Tasks that collect an event never raise `holder_quiet` or `holder_back`.

**`Holder`.** `plane.holder(holder, scope=None, caller=None)` answers a frozen `Holder`:

| Field | Meaning |
|---|---|
| `holder` | The holder's id. |
| `last_contact` | The one contact over all scopes, or `None` if there was none. |
| `quiet` | `True` when a listed task is past its state's `quiet_after`, or the plane's. |
| `tasks` | A list of `TaskRef`: `task`, `token`, `state`, `status` (`claimed`, `waiting` or `reserved`) and `attempt`. |

A scope limits who may read the holder, and which tasks are listed. The authorizer checks `read` with the scope's labels. An unknown holder has no contact, is not quiet and has no tasks. HTTP: `GET /holders/{id}`. Python client: `Client.holder`.

### Release a holder

Sometimes a holder must lose its work: a person leaves a team, or a laptop is gone. A release fires `holder_lost` at the token. The state then decides what happens, with a transition.

**One token.** `plane.release_holder(token, at=None)` fires `holder_lost` now, with `{"holder": ..., "reason": "released"}`.

- With `at`, a time with a zone, it sets a timer that fires at that time. The timer is durable and tied to the current visit. If the token leaves the visit, the timer is dropped.
- A second call replaces the timer. A time in the past fires at the next tick.
- `plane.cancel_release(token)` removes a pending release. With none pending, it changes nothing, records nothing, and returns the token.
- Both calls refuse in this order:
    - a token that is not active (`token_not_active`);
    - a token with no task that has a holder (`no_holder`);
    - a state with no transition on `holder_lost` (`no_holder_lost`).
- The history shows `release_set` with `holder` and `at`, and `release_cancelled` with `holder`.

**All of a holder's tokens.** `plane.release_all(holder, labels=None)` fires `holder_lost` with `reason: "revoked"` at each active or paused token whose task has that holder. That is a task that is claimed, waiting or reserved. It returns a frozen `ReleaseAll`:

| Field | Meaning |
|---|---|
| `released` | The tokens that `holder_lost` was fired at. At a paused token the event is held, and it applies on resume. |
| `skipped` | The tokens whose state has no transition on `holder_lost`. They are not changed. |
| `refused` | The tokens that the authorizer refused `release`. They are not changed. |

The authorizer is asked first, once, with `Target(holder=holder)` and no token. If it refuses, `release_all` raises `Forbidden`: nothing is written and nothing fires. Then it is asked for each token. Each token is released in its own transaction, so the call is not atomic across tokens. A task that waits for a lock (`lock_wait`) has no holder, so `release_all` does not reach it.

When `holder_lost` moves a token, the task is cancelled. The holder's next heartbeat lists it in `lost`.

**A released holder is remembered.** `release_all(holder, labels=L)` also records the holder and `L`. The record ends at the holder's next claim whose labels include every pair of `L`. While it stands, a reservation for that holder on a token with those labels is not made:

- This applies when a token enters a `same_holder_of` state. It applies too when a lock is granted into one. See [Locks](locks.md).
- The task is cancelled at once. It is never left open to other holders.
- `holder_lost` goes to the token in the same transaction, with `reason: "revoked"`. At a paused token it is held.
- A reservation for any other holder is not affected.
- A silent holder keeps its reservation under `on_silence="wait"`, even after a release.

Over HTTP these are `POST /tokens/{id}/release`, `DELETE /tokens/{id}/release` and `POST /holders/{id}/release-all`. The Python client has `release_holder`, `cancel_release` and `release_all`. The CLI has `stateous holder release`, `cancel-release` and `release-all`. See [The commands](../reference/cli.md#holders).

### Tasks-only routes

`create_app(plane, routes="tasks")` serves only the routes of a supervisor: claim, heartbeat, report, note, memory and health. Every other route answers 404 `not_found`. Use it for the port that supervisors reach.

## Example

An app names each holder after the user who made the call:

```python
from stateous import ControlPlane


def holder_of(caller: object, supervisor: str) -> str:
    return f"user-{caller}"


plane = ControlPlane("flow.json", database="sqlite:///plan.db", migrate=True, holder_of=holder_of)
grant = plane.claim("laptop-1", ["coding"], caller="u42")
assert plane.get("T-1").holder == "user-u42"
```

## Guarantees

- Only the recorded holder can report, note or write memory for a task.
- A bad value from `holder_of` changes nothing.
- Without `holder_of`, a task is held by the supervisor name, as in 0.6.
- A reserved task is never granted to another holder.
- Under `on_silence="wait"`, silence adds no failure.
- A holder is told `holder_quiet` once for each token in each absence, and `holder_back` only after it.
- A release never fails a token: `holder_lost` is taken, held or recorded as `event_dropped`.
- A released holder gets no reservation on a token with the labels of its release, until it claims there again.
- Not guaranteed: that two holders are different people. Your `holder_of` decides that.

## See also

- [Tasks and routines](tasks-and-routines.md): the claim, the lease and the report.
- [Timers and timeouts](timers.md): the clock that fires `holder_quiet` and `holder_back`.
- [Tenancy](tenancy.md): the caller that `holder_of` gets.
- [Run supervisors](../how-to/run-supervisors.md): holders of supervisors.
- [Limits](../reference/limits.md): the size of a holder.
- [Example: render-farm](../examples/render-farm.md): `same_holder_of`, `on_silence="wait"`, presence and a release with a deadline.
