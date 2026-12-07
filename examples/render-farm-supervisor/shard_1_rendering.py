# render-farm-supervisor/shard_1_rendering.py
import work

from stateous import on_state

from contract import ShardContext, events, states  # generated


@on_state(states.shard_1.rendering)
def render(ctx: ShardContext) -> events.shard_1.rendered:
    """Render shard 1. The work is the same for each shard, so it is in `work.py`."""
    work.render(ctx, 1)
    return events.shard_1.rendered()
