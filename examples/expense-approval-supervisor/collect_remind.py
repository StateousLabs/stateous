# expense-approval-supervisor/collect_remind.py
from stateous import on_event

from contract import ClaimContext, events  # generated


@on_event(events.remind)
def remind(ctx: ClaimContext, payload: None) -> None:
    """A review has waited a day. Say so, and ask for the next reminder in a day. A new
    timer belongs to the state that the claim is in, so it ends when the claim moves."""
    ctx.note(f"reminder: the claim of {ctx['employee']} still waits for a decision")
    ctx.schedule(events.remind, after="1d")
