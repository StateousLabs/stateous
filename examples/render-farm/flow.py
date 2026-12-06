# render-farm/flow.py
from stateous import END, START, Workflow

from schemas import Job, Shard

# One shard of a job: a volunteer's machine renders its frames, then packages them.
shard = Workflow("shard", context=Shard)

# A machine may go quiet for hours. Its render waits for it, and keeps its memory.
rendering = shard.state("rendering", retries=1, on_silence="wait", quiet_after="10m")
packaging = shard.state("packaging", same_holder_of=rendering)

rendered = shard.event("rendered")
packaged = shard.event("packaged")
remind = shard.event("remind", collect=True)  # a reminder; it moves nothing

shard.transition(START, rendering)
shard.transition(rendering, packaging, on=rendered)
shard.transition(packaging, END, on=packaged)

# An operator releases a lost machine: the render goes to any machine, and the frames
# that are in its memory stay. A package whose machine is lost is rendered again.
shard.transition(rendering, rendering, on="holder_lost")
shard.transition(packaging, rendering, on="holder_lost")

# A quiet machine moves nothing. A collector task, which another machine takes,
# writes a note and sets a reminder.
shard.collect("holder_quiet")

# A job renders its shard, and is done when the shard has ended.
flow = Workflow("render-farm", context=Job)
render = flow.state("render", parallel=[shard], join="all", inputs=["team", "job", "frames"])

flow.transition(START, render)
flow.transition(render, END, on="joined")
