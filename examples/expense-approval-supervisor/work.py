# expense-approval-supervisor/work.py
from contract import ClaimContext, events


def wait_for(ctx: ClaimContext, who: str) -> None:
    """The claim waits for a person, who decides from outside: the decision is an event
    that the person fires. A reminder comes in a day, unless the claim has moved on."""
    ctx.note(f"the claim of {ctx['employee']} for {ctx['amount']} waits for {who}")
    ctx.schedule(events.remind, after="1d")
