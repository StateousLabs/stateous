# deploys/schemas.py
from pydantic import BaseModel


class Release(BaseModel):
    org: str  # the organisation; also the label `org` of the token, which capacity reads
    service: str
    version: str
    environment: str = "staging"  # where the release is now: staging, then production
    # The two numbers below stand in for a broken world, so the example runs anywhere.
    # Each failed deploy uses up one `flaky`, each failed health check one `unhealthy`.
    flaky: int = 0  # how many deploys fail before one works
    unhealthy: int = 0  # how many health checks find the release unhealthy
