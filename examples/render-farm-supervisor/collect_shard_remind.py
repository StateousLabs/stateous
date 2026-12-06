# render-farm-supervisor/collect_shard_remind.py
from stateous import on_event

from contract import ShardContext, events  # generated


@on_event(events.shard.remind)
def remind(ctx: ShardContext, payload: None) -> None:
    """The reminder that `holder_quiet` asked for. An operator can release the machine."""
    ctx.note(f"reminder: check on the machine that renders {ctx['job']}")
