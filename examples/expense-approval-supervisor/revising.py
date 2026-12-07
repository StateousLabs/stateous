# expense-approval-supervisor/revising.py
from stateous import on_state

from contract import ClaimContext, states  # generated


@on_state(states.revising)
def revising(ctx: ClaimContext) -> None:
    """The claim waits for its employee, who fires `resubmitted`."""
    ctx.note(f"the claim of {ctx['employee']} was rejected and waits for a new version")
