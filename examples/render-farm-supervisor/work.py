# render-farm-supervisor/work.py
import os
import time

from contract import HolderBack, HolderQuiet, ShardContext


def seconds_for_a_frame() -> float:
    """How long a frame takes. The variable RENDER_FARM_FRAME_SECONDS sets it, so that
    you have time to stop a machine in the middle of a render; a test sets it to 0."""
    return float(os.environ.get("RENDER_FARM_FRAME_SECONDS", "2"))


def render(ctx: ShardContext, number: int) -> None:
    """Render the frames of shard `number`: shard 1 has the first `frames` frames, shard 2
    the next ones. The memory keeps the last frame that is done, so the machine that comes
    back, or the next machine after a release, goes on from there."""
    first = (number - 1) * ctx["frames"]
    done = int(ctx.memory.get("frames", 0))
    if done:
        ctx.note(f"{ctx['job']}: shard {number} resumed after frame {first + done}")
    for frame in range(done + 1, ctx["frames"] + 1):
        time.sleep(seconds_for_a_frame())  # render the frame...
        ctx.memory["frames"] = frame  # ...then remember it
    ctx["rendered"] = ctx["frames"]
    del ctx.memory["frames"]  # the frames are on this machine: a new render starts again
    ctx.note(f"{ctx['job']}: shard {number} rendered frames {first + 1} to {first + ctx['frames']}")


def package(ctx: ShardContext, number: int) -> None:
    """Package the frames. They are on the machine that rendered them, and the control
    plane keeps this task for that machine: `same_holder_of=rendering`."""
    ctx["package"] = f"{ctx['job']}-{number}.zip"
    ctx.note(f"{ctx['job']}: packaged {ctx['rendered']} frames as {ctx['package']}")


def quiet(ctx: ShardContext, payload: HolderQuiet) -> None:
    """A machine of this shard is quiet. Say so. The collector sets the reminder."""
    ctx.note(f"{payload.holder} has been quiet since {payload.since}")


def back(ctx: ShardContext, payload: HolderBack) -> None:
    """The machine that was quiet is back."""
    ctx.note(f"{payload.holder} is back, after being quiet since {payload.quiet_since}")


def remind(ctx: ShardContext, number: int) -> None:
    """The reminder that `holder_quiet` asked for. Its owner can release the machine."""
    ctx.note(f"reminder: check on the machine that renders shard {number} of {ctx['job']}")
