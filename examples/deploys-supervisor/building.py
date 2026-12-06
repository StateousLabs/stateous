# deploys-supervisor/building.py
from stateous import on_state

from contract import ReleaseContext, events, states  # generated


@on_state(states.building)
def build(ctx: ReleaseContext) -> events.built:
    """Build the release. This example only says so."""
    ctx.note(f"built {ctx['service']} {ctx['version']}")
    return events.built()
