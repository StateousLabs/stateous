# render-farm-supervisor/collect_shard_2_holder_back.py
import work

from stateous import on_event

from contract import HolderBack, ShardContext, events  # generated


@on_event(events.shard_2.holder_back)
def holder_back(ctx: ShardContext, payload: HolderBack) -> None:
    """The machine that was quiet makes contact again. Say so; nothing moves."""
    work.back(ctx, payload)
