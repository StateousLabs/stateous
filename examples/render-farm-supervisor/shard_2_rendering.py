# render-farm-supervisor/shard_2_rendering.py
import work

from stateous import on_state

from contract import ShardContext, events, states  # generated


@on_state(states.shard_2.rendering)
def render(ctx: ShardContext) -> events.shard_2.rendered:
    """Render shard 2. The work is the same for each shard, so it is in `work.py`."""
    work.render(ctx, 2)
    return events.shard_2.rendered()
