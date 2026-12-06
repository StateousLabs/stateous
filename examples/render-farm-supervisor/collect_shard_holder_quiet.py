# render-farm-supervisor/collect_shard_holder_quiet.py
from stateous import on_event

from contract import HolderQuiet, ShardContext, events  # generated


@on_event(events.shard.holder_quiet)
def holder_quiet(ctx: ShardContext, payload: HolderQuiet) -> None:
    """A machine of this shard is quiet. Say so, and ask for a reminder in an hour.
    This is a collector: another machine runs it, and the shard does not move."""
    ctx.note(f"{payload.holder} has been quiet since {payload.since}")
    ctx.schedule(events.shard.remind, after="1h")
