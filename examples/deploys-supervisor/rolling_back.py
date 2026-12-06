# deploys-supervisor/rolling_back.py
from stateous import on_state

from contract import ReleaseContext, events, states  # generated


@on_state(states.rolling_back)
def roll_back(ctx: ReleaseContext) -> events.rolled_back:
    """Put the last good release back. This example only says so."""
    ctx.note(f"rolled back {ctx['service']} {ctx['version']} from {ctx['environment']}")
    return events.rolled_back()
