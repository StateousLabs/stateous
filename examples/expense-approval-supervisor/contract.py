# GENERATED from the `expense-approval` workflow — do not edit.
# sha256:f66c19648ea0e6eee4fc028d3f41d274af8e2a9884dd4cc4ee6a67a365074f26
from __future__ import annotations

from pydantic import BaseModel

from stateous import Context, Occurrence, StateRef

__workflow__ = "expense-approval"
__checksum__ = "sha256:f66c19648ea0e6eee4fc028d3f41d274af8e2a9884dd4cc4ee6a67a365074f26"
__collected__ = ("@event:comment_added", "@event:remind")


class Claim(BaseModel):
    employee: str
    amount: int
    description: str = ""


class Comment(BaseModel):
    by: str
    text: str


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

    class remind(Occurrence[None]):
        name = "remind"


class states:
    manager_review = StateRef("manager_review", emits=(events.approved, events.rejected))
    finance_review = StateRef("finance_review", emits=(events.paid, events.rejected))
    revising = StateRef("revising", emits=(events.resubmitted,))
