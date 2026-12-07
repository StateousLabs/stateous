# The event graph

This page shows how the internal workflows of Stateous start each other. An event that one workflow emits is the trigger of the next workflow.

Each node is one workflow of [The internal workflows](workflows.md). Each edge is labelled with the event that starts the next workflow. A ledger entry has its kind from the code, for example `task_queued`.

- A solid edge is a trigger: the event starts the next workflow.
- A dotted edge is a condition: the next workflow can start now, when a person or a program acts.

```mermaid
flowchart TD
    compile["Compile"]
    serve["Serve"]
    start["Start a token"]
    fire["Fire an event"]
    supstart["Supervisor start"]
    claim["Claim a task"]
    beat["Heartbeat"]
    report["Report an outcome"]
    lease["Lease expiry"]
    timer["Timer fires"]
    collect["Collect an event"]
    quiet["Holder goes quiet"]
    back["Holder comes back"]
    release["Release a holder"]
    take["Take a lock"]
    grant["Grant a lock"]
    reset["Reset counts"]
    pause["Pause and resume"]
    cancel["Cancel"]
    purge["Purge"]
    join["Join of a parallel state"]

    compile -.->|"graph file written"| serve
    serve -.->|"serving on ..."| start
    serve -.->|"serving on ..."| fire
    serve -.->|"GET /health answers"| supstart
    serve -->|"clock tick, each second"| lease
    serve -->|"clock tick, each second"| timer
    serve -->|"clock tick, each second"| quiet
    serve -->|"clock tick, each second"| back

    supstart -->|"outbox sent"| claim
    start -->|"task_queued"| claim
    start -->|"timer_set"| timer
    claim -->|"task_claimed: the routine runs"| beat
    claim -->|"task_claimed: the routine returns"| report
    claim -->|"timer_set: run_limit"| timer

    report -->|"entered, task_queued"| claim
    report -->|"task_retrying"| claim
    report -->|"timer_set"| timer
    fire -->|"entered, task_queued"| claim
    fire -->|"task_cancelled"| beat
    fire -->|"no transition, a collector: event_collected"| collect
    timer -->|"event_accepted, task_queued"| claim
    timer -->|"run_limit taken: task_cancelled"| beat
    timer -->|"run_limit or a timer, no transition: event_collected"| collect
    quiet -->|"no transition, a collector: event_collected"| collect
    back -->|"no transition, a collector: event_collected"| collect
    collect -->|"collector task queued"| claim

    claim -->|"holders.last_contact"| back
    beat -->|"holders.last_contact"| back
    report -->|"holders.last_contact"| back
    quiet -->|"quiet_marks: the holder is told"| back
    quiet -->|"event_accepted: the move, task_queued"| claim
    back -->|"event_accepted: the move, task_queued"| claim

    serve -->|"clock tick, each second"| release
    release -->|"event_accepted holder_lost: the move, task_queued"| claim
    release -->|"task_cancelled"| beat
    report -->|"entered a same_holder_of state: a released holder"| release
    claim -->|"released_holders: the row is deleted"| release

    report -->|"entered a state with holds=: lock_acquired, task_queued"| take
    fire -->|"entered a state with holds="| take
    take -->|"lock_acquired, task_queued"| claim
    take -->|"lock_released, after the commit"| grant
    serve -->|"clock tick, each second"| grant
    grant -->|"lock_acquired, task_queued"| claim
    grant -->|"a released holder: holder_lost"| release

    beat -.->|"no heartbeat for 2 minutes"| lease
    lease -->|"task_retrying"| claim

    report -->|"branch_started"| start
    report -->|"completed or failed, of a child"| join
    lease -->|"failed, of a child"| join
    timer -->|"failed, of a child"| join
    join -->|"event_accepted joined, task_queued"| claim
    join -->|"cancelled, of the other children"| cancel

    reset -.->|"counts_reset: the next guard counts from it"| fire
    pause -->|"event_replayed, task_queued"| claim
    cancel -->|"task_cancelled"| beat
    cancel -.->|"cancelled: the token ended"| purge
    report -.->|"completed or failed: the token ended"| purge
    purge -.->|"a late report: task_not_found"| report
```

## How to read it

- **The start.** A person compiles and serves the workflow. Then the clock of `serve` starts [Lease expiry](workflows.md#lease-expiry) and [Timer fires](workflows.md#timer-fires) each second.
- **The main loop.** A token enters a state, and `task_queued` lets a supervisor claim the task. The routine returns, and its report moves the token to the next state. This queues the next task.
- **Failures.** A failed report or an ended lease records `task_retrying`, and the task is queued again. With no retries left, the token gets `error`, or it fails.
- **Presence.** Each claim, heartbeat, report, note and memory write is contact. After a quiet time, the clock fires `holder_quiet` on the token. After the holder's next contact, the clock fires `holder_back`.
- **The collector.** An event that the state has no transition on, and that the workflow collects, records `event_collected` and queues a collector task. A supervisor claims `@event:<name>`, and reports `done`. The token does not move. After the last failed attempt, `collect_failed` is recorded, and the token does not get `error`.
- **Release.** A person or a program fires `holder_lost` at a token now, or at a set time, or at every token of a holder. The task is cancelled, and the next heartbeat lists it as lost. A holder that was released gets no reservation until it claims again.
- **Locks.** A token that enters a state with `holds=` takes the lock, or waits in its queue with a `lock_wait` task. A release grants the lock to the first waiter in a new transaction, before the call returns. The clock grants any free lock that still has waiters.
- **Count reset.** A person or a program starts the count of an event again, and the ledger records `counts_reset`. Nothing moves. The next event that has a guard on `count(...)` counts from the reset.
- **Lost work.** When a token leaves a state, or is cancelled, `task_cancelled` makes the next heartbeat answer the task as lost. The supervisor then cancels its routine.
- **Parallel states.** Entering a parallel state records `branch_started`, and starts each child token. A child that completes or fails starts the join of its parent.
- **The end of the data.** A token that ended can be purged when a person or a program asks. The purge emits no ledger entry, because it deletes the ledger of the token. A late report of a purged task gets `task_not_found`.

`branch_started` and the join are also emitted when [Start a token](workflows.md#start-a-token), [Fire an event](workflows.md#fire-an-event) or [Timer fires](workflows.md#timer-fires) move a token. The graph shows each edge one time, from the most usual workflow.

## See also

- [The internal workflows](workflows.md): the five elements of each workflow.
- [The data](data.md): the tables that each workflow changes.
