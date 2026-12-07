# The event collector

## In one sentence

The collector takes an event that the token's state has no transition on, and hands it to a task that does not move the token.

## Why it exists

Some events are news, not steps. An answer arrives while a ticket is in review. A holder goes quiet. A run takes too long. You want to keep the answer, or tell someone, and the token must stay where it is.

Without a collector, such an event is refused or dropped. A transition would move the token, and then the state's task is cancelled. The collector does the work beside the state.

## How it works

**Declare it.** An event that you declare, or one of Stateous's own events, can be collected:

```python
answer_noted = flow.event("answer_noted", payload=Answer, collect=True, retries=2)
flow.collect("holder_quiet", retries=2)
```

- `collect=True` on `flow.event` collects that event. `retries` needs `collect=True`. It defaults to `0`.
- `flow.collect(name, retries=0)` collects `holder_quiet`, `holder_back` or `run_limit`. `holder_lost` is never collected. Each name has one collector.
- The graph file keeps them: `collect` and `retries` on the event, and a `collect` object of the workflow for Stateous's events.

**The boundary.** The collector takes an event only when the token's state has no transition on it at all.

- A transition that takes the event moves the token. The collector never sees it.
- A state that has a transition on the event, where no guard passes, never collects it. A fired event is refused with `event_not_allowed`. One of Stateous's own events is recorded as `event_dropped`, with the reason.
- With no transition and no collector, a fired event is `event_not_allowed`. An own event is `event_dropped`.

**What happens.** A collected event writes `event_collected` with `event`, `payload` and `state`. In the same transaction it queues a **collector task**.

- The task has the kind `collect`, the event, its payload, and the token's state and visit at that moment.
- A collected event never changes the token's state, its visit, its timers or its state task.
- A repeated idempotency key makes no second task.
- A held event follows the same boundary on resume. If the state then has no transition on it, it goes to the collector, when the workflow declares one.
- A paused token records the event at once. Its collector task is not claimable until the resume. The resume tells the supervisors again.
- A token that ends cancels its collector tasks. A token that only leaves the state keeps them.

**Claim it.** A supervisor lists `@event:<name>` among its states, for example `@event:answer_noted`. A child workflow's name is `<workflow>/@event:<name>`. Labels and the authorizer work as for any claim.

- The grant has `kind: "collect"`, `event` and `payload`. Its `state` is the claim name. Its `memory` is empty, and a memory write is `invalid_argument`.
- A collector task is never reserved. It has no holder rules and no `on_silence`.
- The claim does not start the state's run limit.
- A supervisor serves it with an `@on_event` handler, which returns `None`. See [Run supervisors](../how-to/run-supervisors.md).
- The contract lists the claim names in `__collected__`. `stateous init supervisor` writes a stub for each one. The supervisor does not start with an `@on_event` for an event that `__collected__` lacks.

**Report it.** The handler's report is the outcome `done`. It carries context changes and timers like any report.

- The changed top-level keys are saved at once, also at a paused token. A later report overwrites the same keys.
- Timers go to the token's current state and visit, at the time of the report.
- Any other outcome is a failed attempt: an event, `waiting`, or `failed`. `done` on a state task is `invalid_argument`.

**Retries.** The lease, the heartbeat and the attempt number work as for a routine. A failed attempt queues the task again while the failures stay within `retries`. After the last one, the history shows `collect_failed` with `task` and `event`. The token does not get `error`, and it does not move.

**Presence.** A collector task shows in `Holder.tasks` and in `count_holder`, with the state `@event:<event>`. It never raises `holder_quiet` or `holder_back`.

**A run limit.** A state with `run_limit` needs a transition on `run_limit`, or `flow.collect("run_limit")`. Compile says `handle 'run_limit' with a transition or a collector`.

## Example

A ticket in review can get an answer at any time. The token stays in review, and a handler keeps the answer:

```python
from stateous import Workflow, START, END

flow = Workflow("ticket", context=Ticket)
review = flow.state("review")
flow.transition(START, review)
flow.transition(review, END, on=flow.event("approved"))
flow.event("answer_noted", payload=Answer, collect=True, retries=2)
flow.collect("holder_quiet")
```

`POST /tokens/T-1/events/answer_noted` now records `event_collected`. A supervisor claims `@event:answer_noted`, and reports `done` with the context change.

The supervisor's routine is an `@on_event` handler. It takes `ctx` and the event's payload, and it returns `None`:

```python
# ticket-supervisor/collect_answer_noted.py
from stateous import on_event

from contract import Answer, TicketContext, events


@on_event(events.answer_noted)
async def keep_answer(ctx: TicketContext, payload: Answer) -> None:
    ctx["last_answer"] = payload.text
```

The supervisor reports `done` with the context change. A handler that returns an event is a failed attempt. A handler for `holder_quiet` takes the model `HolderQuiet`, which the contract has when the workflow uses that event.

## Guarantees

- An event that a transition takes is never collected.
- A guard miss is never collected.
- A collected event changes no state, visit, timer or state task.
- A collector never gives the token `error`, and never moves it.
- A collected event with a repeated key makes one task.
- Not guaranteed: the order of two collector tasks. Claims take the oldest first, but a retry goes behind.
- Not guaranteed: two collector tasks that both read and rewrite one context key keep both changes. The later report wins and the other change is lost. Keep such data in notes or in distinct keys, or outside the context. See [Example: expense-approval](../examples/expense-approval.md), where comments are notes.

## See also

- [Holders](holders.md): `holder_quiet`, `holder_back` and the holder's tasks.
- [Timers and timeouts](timers.md): `run_limit`.
- [Tasks and routines](tasks-and-routines.md): the claim, the lease and the report.
- [Pause, resume and cancel](pause-resume-cancel.md): what a paused token holds.
- [The HTTP API](../reference/http.md): the grant and the outcome `done`.
- [Example: render-farm](../examples/render-farm.md): a collector for `holder_quiet`, with a note and a reminder.
- [Example: expense-approval](../examples/expense-approval.md): a collector for `comment_added`, so a comment does not move the claim.
