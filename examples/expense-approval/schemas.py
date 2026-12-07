# expense-approval/schemas.py
from pydantic import BaseModel


class Claim(BaseModel):
    employee: str
    amount: int  # what the employee asks for
    description: str = ""


class Comment(BaseModel):
    by: str
    text: str
