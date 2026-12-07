# render-farm-supervisor/shard_2_packaging.py
import work

from stateous import on_state

from contract import ShardContext, events, states  # generated


@on_state(states.shard_2.packaging)
def package(ctx: ShardContext) -> events.shard_2.packaged:
    """Package shard 2 on the machine that rendered it."""
    work.package(ctx, 2)
    return events.shard_2.packaged()
