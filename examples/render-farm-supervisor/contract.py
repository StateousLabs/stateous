# GENERATED from the `render-farm` workflow — do not edit.
# sha256:27720237da88dd221bd3b1fd6572a3af56287cf3f013a927de8f03a44215fc1a
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from stateous import Context, Occurrence, StateRef

__workflow__ = "render-farm"
__checksum__ = "sha256:27720237da88dd221bd3b1fd6572a3af56287cf3f013a927de8f03a44215fc1a"
__collected__ = (
    "shard-1/@event:remind",
    "shard-1/@event:holder_quiet",
    "shard-1/@event:holder_back",
    "shard-2/@event:remind",
    "shard-2/@event:holder_quiet",
    "shard-2/@event:holder_back",
)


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


class HolderBack(BaseModel):
    holder: str
    quiet_since: str


class HolderLost(BaseModel):
    holder: str
    reason: Literal["released", "revoked"]


JobContext = Context[Job]
ShardContext = Context[Shard]


class events:
    class shard_1:
        class rendered(Occurrence[None]):
            name = "rendered"
            workflow = "shard-1"

        class packaged(Occurrence[None]):
            name = "packaged"
            workflow = "shard-1"

        class remind(Occurrence[None]):
            name = "remind"
            workflow = "shard-1"

        class holder_quiet(Occurrence[HolderQuiet]):
            name = "holder_quiet"
            workflow = "shard-1"

        class holder_back(Occurrence[HolderBack]):
            name = "holder_back"
            workflow = "shard-1"

        class holder_lost(Occurrence[HolderLost]):
            name = "holder_lost"
            workflow = "shard-1"

    class shard_2:
        class rendered(Occurrence[None]):
            name = "rendered"
            workflow = "shard-2"

        class packaged(Occurrence[None]):
            name = "packaged"
            workflow = "shard-2"

        class remind(Occurrence[None]):
            name = "remind"
            workflow = "shard-2"

        class holder_quiet(Occurrence[HolderQuiet]):
            name = "holder_quiet"
            workflow = "shard-2"

        class holder_back(Occurrence[HolderBack]):
            name = "holder_back"
            workflow = "shard-2"

        class holder_lost(Occurrence[HolderLost]):
            name = "holder_lost"
            workflow = "shard-2"


class states:
    class shard_1:
        rendering = StateRef("shard-1/rendering", emits=(events.shard_1.rendered,))
        packaging = StateRef("shard-1/packaging", emits=(events.shard_1.packaged,))

    class shard_2:
        rendering = StateRef("shard-2/rendering", emits=(events.shard_2.rendered,))
        packaging = StateRef("shard-2/packaging", emits=(events.shard_2.packaged,))
