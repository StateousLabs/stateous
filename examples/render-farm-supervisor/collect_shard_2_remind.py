# render-farm-supervisor/collect_shard_2_remind.py
import work

from stateous import on_event

from contract import ShardContext, events  # generated


@on_event(events.shard_2.remind)
def remind(ctx: ShardContext, payload: None) -> None:
    """The reminder that `holder_quiet` asked for."""
    work.remind(ctx, 2)
