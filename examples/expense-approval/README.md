# expense-approval

An expense claim goes to a manager, then to finance. Reviewers add comments without
moving it. A rejected claim is resubmitted, and its rejection count starts again. The
full page, with the flow diagram, is `docs/examples/expense-approval.md` ("Example:
expense-approval" on the site).

| Feature | Where |
|---|---|
| Collector | `flow.event("comment_added", payload=Comment, collect=True)`: a comment is a note; `remind` is collected too |
| Reset a count | `stateous token reset-counts CLAIM-1 rejected` on resubmission; the guard is `count('rejected') < 3` |
| Authorizer target | `authorize` in `app.py`: `target.event == "paid"`, only finance may fire it |
| Waiting routines | a review returns `None`; the decision is an event from outside |
| Timeouts, reminders | `timeout="7d"` on the reviews; `ctx.schedule(events.remind(...), after="1d")`; a review that nobody decides goes back to `revising` |
| Pause, resume, purge | `stateous token pause`, `resume`, `purge` |

There is no agent, no git and no accounting system: the routines only say what they would
do. People decide from outside: a manager fires `approved`, finance fires `paid`.

**The check "only finance may fire `paid`" is not served.** `stateous serve` runs the
graph file with no authorizer, so anyone can fire `paid` in this walk-through. The
in-process test shows the check through `build()` in `app.py`.

## Run it

Start the control plane from this folder, with its graph file:

```bash
cd examples/expense-approval
stateous serve build/expense-approval.json --db sqlite:///expense-approval.db
```

In another terminal, from the root of the repository, start the supervisor:

```bash
stateous supervise examples/expense-approval-supervisor
```

Start a claim. Its routine writes a note and waits for a manager:

```bash
stateous token start CLAIM-1 '{"employee": "erin", "amount": 120, "description": "train to the client"}'
stateous token show CLAIM-1
```

## A comment does not move the claim

```bash
curl -X POST http://127.0.0.1:8080/tokens/CLAIM-1/events/comment_added -H 'content-type: application/json' \
  -d '{"payload": {"by": "rita", "text": "the receipt is missing"}}'
stateous token show CLAIM-1
```

The claim stays in `manager_review`. The history shows `comment_added collected` and a
note `comment by rita: the receipt is missing`.

## A rejected claim

Reject and resubmit it twice:

```bash
stateous token fire CLAIM-1 rejected
stateous token fire CLAIM-1 resubmitted
stateous token fire CLAIM-1 rejected
stateous token fire CLAIM-1 resubmitted
```

A third rejection would close the claim. The employee has new papers, so start the count
again first. Then the third rejection sends the claim to `revising` again:

```bash
stateous token reset-counts CLAIM-1 rejected
stateous token fire CLAIM-1 rejected
```

Try it without the reset on a second claim. The last answer is `completed`. Here that means the claim has ended: paid, or rejected for the last time. The history says which, just before `completed`: `paid in finance_review`, or `rejected in manager_review`.

```bash
stateous token start CLAIM-2 '{"employee": "omar", "amount": 80}'
stateous token fire CLAIM-2 rejected
stateous token fire CLAIM-2 resubmitted
stateous token fire CLAIM-2 rejected
stateous token fire CLAIM-2 resubmitted
stateous token fire CLAIM-2 rejected
```

## Pause, approve, pay and purge

Resubmit `CLAIM-1`. The approval is held while the claim is paused, and applies on resume:

```bash
stateous token fire CLAIM-1 resubmitted
stateous token pause CLAIM-1
stateous token fire CLAIM-1 approved
stateous token show CLAIM-1
stateous token resume CLAIM-1
```

The history shows `approved held while paused`. After the resume, the claim is in
`finance_review`. Finance pays, and then the claim is purged:

```bash
stateous token fire CLAIM-1 paid
stateous token purge CLAIM-1
```

## Reminders

A review that waits a day gets a reminder note, and another one each day. After 7 days the
event `timeout` sends the claim back to its employee, in `revising`. A reminder of an earlier review stops: the review writes its task into `review_task`, and the reminder carries it. One that is collected before the next routine writes the field can still write one note and set one timer. The tests move a clock; to see a reminder here, leave a
claim for a day.

## Change the workflow

Edit `flow.py`, then write the two generated files again:

```bash
stateous compile examples/expense-approval/flow.py
stateous init supervisor examples/expense-approval/build/expense-approval.json examples/expense-approval-supervisor
```

`init supervisor` keeps the routines you wrote and writes `contract.py` again. It also
writes a `pyproject.toml` in the supervisor's folder: delete it, this example does not keep one.
