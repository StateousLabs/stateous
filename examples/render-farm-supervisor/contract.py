# GENERATED from the `render-farm` workflow — do not edit.
# sha256:d1a6a3575d6510901b36f3167a1913dfc1e0c7096d79371b4a2d93a41a258a22
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from stateous import Context, Occurrence, StateRef

__workflow__ = "render-farm"
__checksum__ = "sha256:d1a6a3575d6510901b36f3167a1913dfc1e0c7096d79371b4a2d93a41a258a22"
__collected__ = ("shard/@event:remind", "shard/@event:holder_quiet")


class Job(BaseModel):
    team: str
    job: str
    frames: int = 4


class Shard(BaseModel):
    team: str
    job: str
    frames: int
    rendered: int = 0
    package: str | None = None


class HolderQuiet(BaseModel):
    holder: str
    since: str


class HolderLost(BaseModel):
    holder: str
    reason: Literal["released", "revoked"]


JobContext = Context[Job]
ShardContext = Context[Shard]


class events:
    class shard:
        class rendered(Occurrence[None]):
            name = "rendered"
            workflow = "shard"

        class packaged(Occurrence[None]):
            name = "packaged"
            workflow = "shard"

        class remind(Occurrence[None]):
            name = "remind"
            workflow = "shard"

        class holder_quiet(Occurrence[HolderQuiet]):
            name = "holder_quiet"
            workflow = "shard"

        class holder_lost(Occurrence[HolderLost]):
            name = "holder_lost"
            workflow = "shard"


class states:
    class shard:
        rendering = StateRef("shard/rendering", emits=(events.shard.rendered,))
        packaging = StateRef("shard/packaging", emits=(events.shard.packaged,))
