# expense-approval-supervisor/collect_remind.py
from stateous import on_event

from contract import ClaimContext, Reminder, events  # generated


@on_event(events.remind)
def remind(ctx: ClaimContext, payload: Reminder) -> None:
    """A review has waited a day. Say so, and ask for the next reminder in a day. Do
    nothing if the claim does not wait for that review any more: it has moved on, and
    another review, or the employee, has it. Else two chains of reminders would run."""
    if payload.task != ctx["review_task"]:
        return
    ctx.note(f"reminder: the claim of {ctx['employee']} still waits for a decision")
    ctx.schedule(events.remind(payload), after="1d")
