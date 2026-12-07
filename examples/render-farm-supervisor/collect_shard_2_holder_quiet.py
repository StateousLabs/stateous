# render-farm-supervisor/collect_shard_2_holder_quiet.py
import work

from stateous import on_event

from contract import HolderQuiet, ShardContext, events  # generated


@on_event(events.shard_2.holder_quiet)
def holder_quiet(ctx: ShardContext, payload: HolderQuiet) -> None:
    """A machine of shard 2 is quiet. Say so, and ask for a reminder in an hour. This is
    a collector: another machine runs it, and the shard does not move."""
    work.quiet(ctx, payload)
    ctx.schedule(events.shard_2.remind, after="1h")
