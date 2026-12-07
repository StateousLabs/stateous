# expense-approval-supervisor/collect_comment_added.py
from stateous import on_event

from contract import ClaimContext, Comment, events  # generated


@on_event(events.comment_added)
def comment_added(ctx: ClaimContext, payload: Comment) -> None:
    """Keep a reviewer's comment as a note of the claim. A collector: the claim does not
    move. Two comments can arrive at once, and each is a note of its own."""
    ctx.note(f"comment by {payload.by}: {payload.text}")
