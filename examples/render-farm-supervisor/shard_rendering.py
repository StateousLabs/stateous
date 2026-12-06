# render-farm-supervisor/shard_rendering.py
from stateous import on_state

from contract import ShardContext, events, states  # generated


@on_state(states.shard.rendering)
def render(ctx: ShardContext) -> events.shard.rendered:
    """Render the frames of the shard. The memory keeps the last frame that is done, so
    the machine that comes back, or the next machine after a release, goes on from there.
    This example only says what it would render."""
    done = int(ctx.memory.get("frames", 0))
    if done:
        ctx.note(f"{ctx['job']}: resumed after frame {done} of {ctx['frames']}")
    for frame in range(done + 1, ctx["frames"] + 1):
        ctx.memory["frames"] = frame  # render the frame, then remember it
    ctx["rendered"] = ctx["frames"]
    del ctx.memory["frames"]  # the frames are on this machine: a new render starts again
    ctx.note(f"{ctx['job']}: rendered {ctx['frames']} frames")
    return events.shard.rendered()
