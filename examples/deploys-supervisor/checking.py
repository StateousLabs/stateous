# deploys-supervisor/checking.py
from stateous import on_state

from contract import ReleaseContext, events, states  # generated


@on_state(states.checking)
def check(ctx: ReleaseContext) -> events.healthy | None:
    """Check the health of the release. If it is not healthy, ask for a new check in
    5 minutes. The `recheck` event comes from the timer, and the workflow decides what
    it means: one more check, or a roll back."""
    where = f"{ctx['service']} {ctx['version']} in {ctx['environment']}"
    if ctx["unhealthy"] > 0:
        ctx["unhealthy"] -= 1  # a broken world: this check fails
        ctx.note(f"{where} is not healthy")
        ctx.schedule(events.recheck, after="5m")
        return None
    ctx.note(f"{where} is healthy")
    return events.healthy()
