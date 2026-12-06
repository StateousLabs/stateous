# render-farm/schemas.py
from pydantic import BaseModel


class Job(BaseModel):
    team: str  # the team that owns the job; also the label `team` of the token
    job: str
    frames: int = 4  # how many frames each shard renders


class Shard(BaseModel):
    team: str
    job: str
    frames: int
    rendered: int = 0  # frames that the machine has rendered
    package: str | None = None  # the file that the same machine made from them
