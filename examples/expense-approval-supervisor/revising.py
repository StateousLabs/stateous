# expense-approval-supervisor/revising.py
from stateous import on_state

from contract import ClaimContext, states  # generated


@on_state(states.revising)
def revising(ctx: ClaimContext) -> None:
    """The claim waits for its employee, who fires `resubmitted`. No review waits now, so
    a reminder that is still on its way does nothing."""
    ctx["review_task"] = None
    ctx.note(f"the claim of {ctx['employee']} waits for a new version")
