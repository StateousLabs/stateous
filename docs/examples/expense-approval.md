# Example: expense-approval

## What it shows

This example sends an expense claim to a manager, then to finance. Reviewers add comments without moving the claim. A rejected claim is resubmitted, and its rejection count starts again.

It uses these features of Stateous:

| Feature | Where | What it does here |
|---|---|---|
| [Collector](../concepts/collector.md) | `flow.event("comment_added", payload=Comment, collect=True)` | A reviewer's comment becomes a note. The claim does not move. |
| [Reset a count](../concepts/guards.md#start-a-count-again) | `reset_counts(["rejected"])` | A claim that is rejected three times in a row ends. A resubmission with new papers starts the count again. |
| [Authorizer target](../concepts/tenancy.md) | `authorize` in `app.py`: `target.event == "paid"` | Only finance may fire `paid`. |
| [Waiting routines](../concepts/tasks-and-routines.md) | `return None` in a routine | A review waits for a person. The decision is an event that comes from outside. |
| [Timeouts and reminders](../concepts/timers.md) | `timeout="7d"` and `ctx.schedule` | A review that waits a day gets a reminder. After a week it goes back to the employee. |
| [Pause and resume](../concepts/pause-resume-cancel.md) | `pause`, `resume` | A paused claim holds its events. They apply when it resumes. |
| [Purge](../concepts/pause-resume-cancel.md#purge) | `purge` | After payment, the claim is deleted for good. |

There is no agent, no git and no real accounting system. The routines only say what they would do. People decide from outside: a manager fires `approved`, and finance fires `paid`.

## The flow

```mermaid
flowchart TD
    manager_review -->|approved| finance_review
    finance_review -->|paid| done
    manager_review -->|"rejected, fewer than 3"| revising
    finance_review -->|"rejected, fewer than 3"| revising
    revising -->|resubmitted| manager_review
    manager_review -->|"rejected (3rd)"| done
    finance_review -->|"rejected (3rd)"| done
    manager_review -->|timeout| revising
    finance_review -->|timeout| revising
```

The events `comment_added` and `remind` are not in the diagram. No state has a transition on them, so a collector takes them. The claim stays where it is.

A review waits for a person. Its routine writes a note, sets a reminder for a day later, and returns `None`. The task waits. The decision is an event that a person fires from outside, here `approved`, `rejected` or `paid`.

The reminder is the event `remind`. A collector writes a note and sets the next reminder.

A reminder can be collected after the claim moved on, for example when it was queued just before the manager approved. The review writes its task into the claim as `review_task`, and the reminder carries that task. The collector does nothing when they differ. A reminder collected before the next routine writes the field can still write one note and set one timer. The next one stops.

A review that nobody decides in 7 days gets the event `timeout`. The claim goes back to `revising`, to its employee, and is not closed. Closing it would look like a payment.

A claim that is rejected three times in a row ends. The guard is `count('rejected') < 3`. A resubmission with new papers is a new start. Then `reset_counts(["rejected"])` starts the count again, and the claim gets three more rejections.

## The workflow

`schemas.py` holds the claim and the comment. `flow.py` holds the states, the events and the transitions.

```python
# expense-approval/schemas.py
from pydantic import BaseModel


class Claim(BaseModel):
    employee: str
    amount: int  # what the employee asks for
    description: str = ""
    review_task: int | None = None  # the review that waits now; a reminder checks it


class Reminder(BaseModel):
    task: int  # the review task that asked for it


class Comment(BaseModel):
    by: str
    text: str
```

```python
# expense-approval/flow.py
from stateous import END, START, Workflow

from schemas import Claim, Comment, Reminder

flow = Workflow("expense-approval", context=Claim)

# A review waits for a person. Nobody decides in a week: the claim goes back to its employee.
manager_review = flow.state("manager_review", timeout="7d")
finance_review = flow.state("finance_review", timeout="7d")
revising = flow.state("revising")  # the claim waits here for its employee

approved = flow.event("approved")
rejected = flow.event("rejected")
paid = flow.event("paid")  # only finance may fire it, see `app.py`
resubmitted = flow.event("resubmitted")

# Reviewers add comments, and a reminder comes now and then. Neither moves the claim:
# the states have no transition on them, so a collector task takes them.
flow.event("comment_added", payload=Comment, collect=True)
flow.event("remind", payload=Reminder, collect=True)

flow.transition(START, manager_review)
flow.transition(manager_review, finance_review, on=approved)
flow.transition(finance_review, END, on=paid)

# A claim that is rejected three times in a row is closed. A resubmission with new papers
# starts the count again: `reset_counts(["rejected"])`, see the README.
for review in (manager_review, finance_review):
    flow.transition(review, revising, on=rejected, when="count('rejected') < 3")
    flow.transition(review, END, on=rejected, otherwise=True)
    flow.transition(review, revising, on="timeout")
flow.transition(revising, manager_review, on=resubmitted)
```

## The control plane

`app.py` has the authorizer. It has four parameters, so it gets the `target`. For a fired event, `target.event` is the event's name. Only the caller `finance` may fire `paid`.

```python
# expense-approval/app.py
from collections.abc import Mapping
from pathlib import Path

from stateous import ControlPlane, Target
from stateous.control.access import Action

GRAPH = Path(__file__).parent / "build" / "expense-approval.json"


def authorize(caller: object, action: Action, labels: Mapping[str, str], target: Target) -> bool:
    """Only finance may fire `paid`. Everything else is allowed. The check reads the event
    that is fired: `target.event`. A `paid` with no caller is refused too."""
    if action == "fire" and target.event == "paid":
        return caller == "finance"
    return True


def build(database: str, **options: object) -> ControlPlane:
    """The control plane of the example over `database`. `options` go to `ControlPlane`.
    It is for the tests: `stateous serve` runs the graph file and no authorizer."""
    return ControlPlane(GRAPH, database=database, migrate=True, authorize=authorize, **options)  # pyright: ignore[reportArgumentType]
```

`build()` is for tests: they pass a database and any option of `ControlPlane`, for example a clock. There is no `plane()`: `stateous serve` runs the graph file with no authorizer. The check "only finance may fire `paid`" is shown by the in-process test, through `build()`.

## The routines

The supervisor's folder holds one routine for each state, one for each collected event, `work.py` and `contract.py`. `stateous init supervisor` writes `contract.py`. This is `manager_review`:

```python
# expense-approval-supervisor/manager_review.py
import work

from stateous import on_state

from contract import ClaimContext, states  # generated


@on_state(states.manager_review)
def manager_review(ctx: ClaimContext) -> None:
    """Wait for a manager. The routine returns `None`: the task waits, and the manager's
    `approved` or `rejected` comes from outside."""
    work.wait_for(ctx, "a manager")
```

It uses `work.py`, which `finance_review` uses too:

```python
# expense-approval-supervisor/work.py
from contract import ClaimContext, Reminder, events


def wait_for(ctx: ClaimContext, who: str) -> None:
    """The claim waits for a person, who decides from outside: the decision is an event
    that the person fires. A reminder comes in a day, unless the claim has moved on.
    The review writes its task into the claim: a reminder of an older review sees that
    it is not this one, and does nothing."""
    ctx.note(f"the claim of {ctx['employee']} for {ctx['amount']} waits for {who}")
    ctx["review_task"] = ctx.task
    ctx.schedule(events.remind(Reminder(task=ctx.task)), after="1d")
```

This is the collector of `comment_added`. It returns `None`, and the claim does not move:

```python
# expense-approval-supervisor/collect_comment_added.py
from stateous import on_event

from contract import ClaimContext, Comment, events  # generated


@on_event(events.comment_added)
def comment_added(ctx: ClaimContext, payload: Comment) -> None:
    """Keep a reviewer's comment as a note of the claim. A collector: the claim does not
    move. Two comments can arrive at once, and each is a note of its own."""
    ctx.note(f"comment by {payload.by}: {payload.text}")
```

## Run it

Start the control plane from the example's folder, with its graph file:

```bash
cd examples/expense-approval
stateous serve build/expense-approval.json --db sqlite:///expense-approval.db
```

Then start the supervisor from the root of the repository:

```bash
stateous supervise examples/expense-approval-supervisor
```

Start a claim. Its routine runs, writes a note, and waits for a manager:

```bash
stateous token start CLAIM-1 '{"employee": "erin", "amount": 120, "description": "train to the client"}'
stateous token show CLAIM-1
```

A reviewer adds a comment. The claim stays in `manager_review`, and the history shows `comment_added collected` and a note with the comment:

```bash
curl -X POST http://127.0.0.1:8080/tokens/CLAIM-1/events/comment_added -H 'content-type: application/json' \
  -d '{"payload": {"by": "rita", "text": "the receipt is missing"}}'
stateous token show CLAIM-1
```

## A rejected claim

The manager rejects the claim, and the employee resubmits it. Do this twice:

```bash
stateous token fire CLAIM-1 rejected
stateous token fire CLAIM-1 resubmitted
stateous token fire CLAIM-1 rejected
stateous token fire CLAIM-1 resubmitted
```

A third rejection would close the claim. The employee has new papers, so start the count again first. Then the third rejection sends the claim to `revising` again:

```bash
stateous token reset-counts CLAIM-1 rejected
stateous token fire CLAIM-1 rejected
stateous token show CLAIM-1
```

The history shows `counts reset: rejected`. Without the reset, the same event would have ended the claim. Try it with a second claim. Reject and resubmit it twice, then reject it a third time:

```bash
stateous token start CLAIM-2 '{"employee": "omar", "amount": 80}'
stateous token fire CLAIM-2 rejected
stateous token fire CLAIM-2 resubmitted
stateous token fire CLAIM-2 rejected
stateous token fire CLAIM-2 resubmitted
stateous token fire CLAIM-2 rejected
```

The last answer is `completed`. Here that means the claim has ended: it was paid, or it was rejected for the last time. It does not mean paid. The history says which, just before `completed`: `paid in finance_review`, or `rejected in manager_review`.

## Pause, approve, pay and purge

Resubmit `CLAIM-1`, then pause it. The approval is held while it is paused:

```bash
stateous token fire CLAIM-1 resubmitted
stateous token pause CLAIM-1
stateous token fire CLAIM-1 approved
stateous token show CLAIM-1
```

The state is still `manager_review`, and the history says `approved held while paused`. Resume the claim. The held event applies, and the claim goes to finance:

```bash
stateous token resume CLAIM-1
```

Finance pays, and the claim ends. Then purge it:

```bash
stateous token fire CLAIM-1 paid
stateous token purge CLAIM-1
```

`stateous serve` runs no authorizer, so anyone can fire `paid` here. With `build()` from `app.py`, only the caller `finance` can. The test shows it.

## Reminders and timeouts

A review that waits a day gets a reminder: a note that says the claim still waits for a decision. Another one follows each day. After 7 days the event `timeout` sends the claim back to its employee, in `revising`. The tests move a clock, so they do not wait. To see a reminder, leave a claim for a day.

## Change the workflow

Edit `flow.py`, then write the two generated files again:

```bash
stateous compile examples/expense-approval/flow.py
stateous init supervisor examples/expense-approval/build/expense-approval.json examples/expense-approval-supervisor
```

`init supervisor` keeps the routines you wrote and writes `contract.py` again. It also writes a `pyproject.toml` in the supervisor's folder. Delete it: this example does not keep one.

## What the tests check

`tests/examples/test_expense_approval.py` runs the example in one process, with a clock that it moves. It checks these points:

- The committed graph file and contract are current.
- A claim is approved, then paid, then purged.
- A comment is kept as a note, and the claim does not move.
- A claim that is rejected three times ends. After a reset, the same rejections do not close it.
- Only the caller `finance` may fire `paid`. Other callers get `Forbidden`, and nothing changes.
- A review that waits a day gets a reminder, and another one each day.
- A review that nobody decides in a week goes back to the employee, not to the end.
- A reminder of an earlier review does nothing after the claim moved to finance or back to the employee.
- A paused claim holds `approved` until it is resumed.
- `stateous serve` answers `/health` from the graph file, with no authorizer.

## See also

- [The event collector](../concepts/collector.md), [Guards](../concepts/guards.md), [Tenancy](../concepts/tenancy.md) and [Pause, resume and cancel](../concepts/pause-resume-cancel.md): the features in one place each.
- [Steer tokens](../how-to/steer-tokens.md): the commands that the walk-through uses.
- [Run supervisors](../how-to/run-supervisors.md): the supervisor's folder and `stateous.yaml`.
