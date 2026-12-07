# render-farm/flow.py
from stateous import END, START, Workflow

from schemas import Job, Shard


def shard_workflow(number: int) -> Workflow:
    """One shard of a job: a volunteer's machine renders its frames, then packages them."""
    shard = Workflow(f"shard-{number}", context=Shard)

    # A machine may go quiet for hours. Its render waits for it, and keeps its memory.
    # `quiet_after` is the control plane's: 10 minutes, see `app.py`.
    rendering = shard.state("rendering", retries=1, on_silence="wait")
    packaging = shard.state("packaging", same_holder_of=rendering)

    rendered = shard.event("rendered")
    packaged = shard.event("packaged")
    shard.event("remind", collect=True)  # a reminder; it moves nothing

    shard.transition(START, rendering)
    shard.transition(rendering, packaging, on=rendered)
    shard.transition(packaging, END, on=packaged)

    # The owner of a lost machine releases it: the render goes to any machine, and the
    # frames that are in its memory stay. A package whose machine is lost is rendered again.
    shard.transition(rendering, rendering, on="holder_lost")
    shard.transition(packaging, rendering, on="holder_lost")

    # A quiet machine moves nothing. A collector task, which another machine takes,
    # writes a note and sets a reminder. Another one notes that the machine is back.
    shard.collect("holder_quiet")
    shard.collect("holder_back")
    return shard


# A job renders two shards at once, and is done when both have ended.
flow = Workflow("render-farm", context=Job)
render = flow.state(
    "render",
    parallel=[shard_workflow(1), shard_workflow(2)],
    join="all",
    inputs=["team", "job", "frames"],
)

flow.transition(START, render)
flow.transition(render, END, on="joined")
