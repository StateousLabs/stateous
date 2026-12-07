# expense-approval-supervisor/manager_review.py
import work

from stateous import on_state

from contract import ClaimContext, states  # generated


@on_state(states.manager_review)
def manager_review(ctx: ClaimContext) -> None:
    """Wait for a manager. The routine returns `None`: the task waits, and the manager's
    `approved` or `rejected` comes from outside."""
    work.wait_for(ctx, "a manager")
