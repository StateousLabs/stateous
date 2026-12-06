# render-farm-supervisor/shard_packaging.py
from stateous import on_state

from contract import ShardContext, events, states  # generated


@on_state(states.shard.packaging)
def package(ctx: ShardContext) -> events.shard.packaged:
    """Package the frames. They are on the machine that rendered them, and the control
    plane keeps this task for that machine: `same_holder_of=rendering`."""
    ctx["package"] = f"{ctx['job']}.zip"
    ctx.note(f"{ctx['job']}: packaged {ctx['rendered']} frames as {ctx['package']}")
    return events.shard.packaged()
