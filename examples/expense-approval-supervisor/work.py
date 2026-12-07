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
