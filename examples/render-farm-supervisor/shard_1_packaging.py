# render-farm-supervisor/shard_1_packaging.py
import work

from stateous import on_state

from contract import ShardContext, events, states  # generated


@on_state(states.shard_1.packaging)
def package(ctx: ShardContext) -> events.shard_1.packaged:
    """Package shard 1 on the machine that rendered it."""
    work.package(ctx, 1)
    return events.shard_1.packaged()
