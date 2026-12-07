# expense-approval-supervisor/finance_review.py
import work

from stateous import on_state

from contract import ClaimContext, states  # generated


@on_state(states.finance_review)
def finance_review(ctx: ClaimContext) -> None:
    """Wait for finance. Only finance may fire `paid`, see `app.py` of the workflow."""
    work.wait_for(ctx, "finance")
