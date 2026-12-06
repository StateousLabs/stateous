# deploys-supervisor/promoting.py
from stateous import on_state

from contract import ReleaseContext, events, states  # generated


@on_state(states.promoting)
def promote(ctx: ReleaseContext) -> events.promoted:
    """The release is healthy in staging: its next environment is production."""
    ctx["environment"] = "production"
    ctx.note(f"promoted {ctx['service']} {ctx['version']} to production")
    return events.promoted()
