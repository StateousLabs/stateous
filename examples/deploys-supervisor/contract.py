# GENERATED from the `deploys` workflow — do not edit.
# sha256:d9485269451b84cd28fb022c61b886f077f795d5088be1539f31de462107e182
from __future__ import annotations

from pydantic import BaseModel

from stateous import Context, Occurrence, StateRef

__workflow__ = "deploys"
__checksum__ = "sha256:d9485269451b84cd28fb022c61b886f077f795d5088be1539f31de462107e182"


class Release(BaseModel):
    org: str
    service: str
    version: str
    environment: str = "staging"
    flaky: int = 0
    unhealthy: int = 0


class RunLimit(BaseModel):
    holder: str
    attempt: int


ReleaseContext = Context[Release]


class events:
    class built(Occurrence[None]):
        name = "built"

    class deployed(Occurrence[None]):
        name = "deployed"

    class failed(Occurrence[None]):
        name = "failed"

    class healthy(Occurrence[None]):
        name = "healthy"

    class recheck(Occurrence[None]):
        name = "recheck"

    class promoted(Occurrence[None]):
        name = "promoted"

    class rolled_back(Occurrence[None]):
        name = "rolled_back"

    class fixed(Occurrence[None]):
        name = "fixed"

    class run_limit(Occurrence[RunLimit]):
        name = "run_limit"


class states:
    building = StateRef("building", emits=(events.built,))
    deploying = StateRef("deploying", emits=(events.deployed, events.failed))
    checking = StateRef("checking", emits=(events.healthy, events.recheck))
    promoting = StateRef("promoting", emits=(events.promoted,))
    rolling_back = StateRef("rolling_back", emits=(events.rolled_back,))
    fixing = StateRef("fixing", emits=(events.fixed,))
