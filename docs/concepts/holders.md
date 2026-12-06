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

**What is recorded.** The claim stores the holder and the time of the claim on the task. The ledger entry `task_claimed` has the field `holder`.

A heartbeat, a report, a note and a memory write each get their holder in the same way. The control plane compares it with the recorded holder only. The supervisor's name is kept as information.

- A report, a note or a memory write from another holder is refused with `task_not_held`.
- A heartbeat from another holder never fails. The task is in `lost`, and its lease is not renewed.
- A token shows `holder`: who holds its task now, while the task is claimed or waiting. It is `null` at other times.
- A task keeps its last holder when it ends.

**Tasks-only routes.** `create_app(plane, routes="tasks")` serves only the routes of a supervisor: claim, heartbeat, report, note, memory and health. Every other route answers 404 `not_found`. Use it for the port that supervisors reach.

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
- Not guaranteed: that two holders are different people. Your `holder_of` decides that.

## See also

- [Tasks and routines](tasks-and-routines.md): the claim, the lease and the report.
- [Tenancy](tenancy.md): the caller that `holder_of` gets.
- [Run supervisors](../how-to/run-supervisors.md): holders of supervisors.
- [Limits](../reference/limits.md): the size of a holder.
