# expense-approval/schemas.py
from pydantic import BaseModel


class Claim(BaseModel):
    employee: str
    amount: int  # what the employee asks for
    description: str = ""
    review_task: int | None = None  # the review that waits now; a reminder checks it


class Reminder(BaseModel):
    task: int  # the review task that asked for it


class Comment(BaseModel):
    by: str
    text: str
