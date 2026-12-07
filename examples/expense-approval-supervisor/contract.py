# GENERATED from the `expense-approval` workflow — do not edit.
# sha256:b8bc18c76d3f72a2c2c76730b37b2a317f78a2192a9382e6e95ad51d5964a32f
from __future__ import annotations

from pydantic import BaseModel

from stateous import Context, Occurrence, StateRef

__workflow__ = "expense-approval"
__checksum__ = "sha256:b8bc18c76d3f72a2c2c76730b37b2a317f78a2192a9382e6e95ad51d5964a32f"
__collected__ = ("@event:comment_added", "@event:remind")


class Claim(BaseModel):
    employee: str
    amount: int
    description: str = ""
    review_task: int | None = None


class Comment(BaseModel):
    by: str
    text: str


class Reminder(BaseModel):
    task: int


ClaimContext = Context[Claim]


class events:
    class approved(Occurrence[None]):
        name = "approved"

    class rejected(Occurrence[None]):
        name = "rejected"

    class paid(Occurrence[None]):
        name = "paid"

    class resubmitted(Occurrence[None]):
        name = "resubmitted"

    class comment_added(Occurrence[Comment]):
        name = "comment_added"

    class remind(Occurrence[Reminder]):
        name = "remind"


class states:
    manager_review = StateRef("manager_review", emits=(events.approved, events.rejected))
    finance_review = StateRef("finance_review", emits=(events.paid, events.rejected))
    revising = StateRef("revising", emits=(events.resubmitted,))
