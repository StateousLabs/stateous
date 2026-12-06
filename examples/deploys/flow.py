# deploys/flow.py
from stateous import END, START, Workflow

from schemas import Release

flow = Workflow("deploys", context=Release)

# One deploy for each environment at a time. The key is the environment's name.
environment = flow.lock("environment", key="{ctx.environment}")

building = flow.state("building", timeout="30m", retries=1)
deploying = flow.state("deploying", retries=1, run_limit="10m", holds=environment)
checking = flow.state("checking")
promoting = flow.state("promoting")
rolling_back = flow.state("rolling_back")
fixing = flow.state("fixing")  # the release waits here for an operator

built = flow.event("built")
deployed = flow.event("deployed")
failed = flow.event("failed")
healthy = flow.event("healthy")
recheck = flow.event("recheck")
promoted = flow.event("promoted")
rolled_back = flow.event("rolled_back")
fixed = flow.event("fixed")

flow.transition(START, building)
flow.transition(building, deploying, on=built)

# A failed deploy is tried again two times. Then an operator looks at it.
flow.transition(deploying, checking, on=deployed)
flow.transition(deploying, deploying, on=failed, when="count('failed') < 3")
flow.transition(deploying, fixing, on=failed, otherwise=True)
flow.transition(deploying, fixing, on="error")
flow.transition(deploying, fixing, on="run_limit")
flow.transition(fixing, deploying, on=fixed)

# Staging goes on to production. A release that is not healthy is checked once more.
flow.transition(checking, promoting, on=healthy, when="ctx['environment'] == 'staging'")
flow.transition(checking, END, on=healthy, otherwise=True)
flow.transition(checking, checking, on=recheck, when="count('recheck') < 2")
flow.transition(checking, rolling_back, on=recheck, otherwise=True)
flow.transition(promoting, deploying, on=promoted)
flow.transition(rolling_back, END, on=rolled_back)
