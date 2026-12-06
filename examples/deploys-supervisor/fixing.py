# deploys-supervisor/fixing.py
from stateous import on_state

from contract import ReleaseContext, states  # generated


@on_state(states.fixing)
def wait_for_an_operator(ctx: ReleaseContext) -> None:
    """The release waits. An operator fixes the cause, starts the count of `failed` again
    and fires `fixed`. See the README of the example."""
    ctx.note(f"{ctx['service']} {ctx['version']} waits for an operator")
