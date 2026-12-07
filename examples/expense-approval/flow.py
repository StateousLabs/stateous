# expense-approval/flow.py
from stateous import END, START, Workflow

from schemas import Claim, Comment, Reminder

flow = Workflow("expense-approval", context=Claim)

# A review waits for a person. Nobody decides in a week: the claim goes back to its employee.
manager_review = flow.state("manager_review", timeout="7d")
finance_review = flow.state("finance_review", timeout="7d")
revising = flow.state("revising")  # the claim waits here for its employee

approved = flow.event("approved")
rejected = flow.event("rejected")
paid = flow.event("paid")  # only finance may fire it, see `app.py`
resubmitted = flow.event("resubmitted")

# Reviewers add comments, and a reminder comes now and then. Neither moves the claim:
# the states have no transition on them, so a collector task takes them.
flow.event("comment_added", payload=Comment, collect=True)
flow.event("remind", payload=Reminder, collect=True)

flow.transition(START, manager_review)
flow.transition(manager_review, finance_review, on=approved)
flow.transition(finance_review, END, on=paid)

# A claim that is rejected three times in a row is closed. A resubmission with new papers
# starts the count again: `reset_counts(["rejected"])`, see the README.
for review in (manager_review, finance_review):
    flow.transition(review, revising, on=rejected, when="count('rejected') < 3")
    flow.transition(review, END, on=rejected, otherwise=True)
    flow.transition(review, revising, on="timeout")
flow.transition(revising, manager_review, on=resubmitted)
