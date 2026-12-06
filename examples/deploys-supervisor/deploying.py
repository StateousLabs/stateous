# deploys-supervisor/deploying.py
from stateous import on_state

from contract import ReleaseContext, events, states  # generated


@on_state(states.deploying)
def deploy(ctx: ReleaseContext) -> events.deployed | events.failed:
    """Deploy the release to its environment. The control plane lets one deploy at a
    time into each environment, and at most two for the organisation."""
    where = f"{ctx['service']} {ctx['version']} to {ctx['environment']}"
    if ctx["flaky"] > 0:
        ctx["flaky"] -= 1  # a broken world: this deploy fails
        ctx.note(f"deploy of {where} failed")
        return events.failed()
    ctx.note(f"deployed {where}")
    return events.deployed()
