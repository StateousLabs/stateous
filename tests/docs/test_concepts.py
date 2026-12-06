"""Each concept page has the six parts, and the facts it must hold."""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest

from stateous import Context

from .pages import ROOT, page

PARTS = [
    "## In one sentence",
    "## Why it exists",
    "## How it works",
    "## Example",
    "## Guarantees",
    "## See also",
]
WORDS = [
    "workflow",
    "state",
    "event",
    "transition",
    "token",
    "context",
    "payload",
    "task",
    "holder",
    "presence",
    "capacity",
    "collector",
    "lock",
    "routine",
    "supervisor",
    "control plane",
    "graph file",
    "contract",
    "visit",
    "guard",
    "timer",
    "attempt",
    "retries",
    "note",
    "memory",
    "parallel state",
    "child token",
    "join",
]
"""The words that you need to build with Stateous. `concepts/model.md` defines each one."""
INSIDE_WORDS = [
    "claim",
    "lease",
    "heartbeat",
    "ledger",
    "checksum",
    "structure",
    "outbox",
    "idempotency key",
    "held event",
    "purge",
    "reservation",
    "lock queue",
    "capacity lock",
]
"""The words of how Stateous works inside. `inside/words.md` defines each one."""

FACTS: dict[str, list[str]] = {
    "concepts/tenancy.md": [
        "at most 16 labels",
        "never change after the start",
        "authorize=fn",
        "`Forbidden`",
        "count_claimed",
        "Stateous never makes a caller",
        "ALL_SCOPES",
        "ScopeConflict",
        "ULID",
    ],
    "concepts/transports.md": [
        "one attempt",
        "`Refused`",
        "`NotReached`",
        "`database_busy` and `not_serving`",
        "CallingTransport",
        "check_transport",
        "on_task_ready",
    ],
    "concepts/notices.md": [
        "stateous migrate --notices",
        "At least once",
        "In order for each token family",
        "idempotency key",
        "task_failed",
        "deliver_notices",
    ],
    "concepts/model.md": [f"### {word}" for word in WORDS]
    + [
        "START",
        "END",
        "otherwise=True",
        "seven events of its own: `timeout`, `error`, `joined`, "
        "`holder_quiet`, `holder_back`, `holder_lost` and `run_limit`",
        "```mermaid",
        "inside/words.md",
    ],
    "concepts/data.md": [
        "A routine reads and writes only the context",
        "into=",
        "ctx.memory",
        "ctx.note",
        "inputs=",
        "Branches",
        "the payload wins",
        "ctx.entered_by",
        "Routines decide",
        "stateous token show",
    ],
    "concepts/two-sides.md": [
        "contract.py",
        "GET /workflow",
        "never sees the graph",
        "stateous init supervisor",
        "```mermaid",
    ],
    "concepts/tasks-and-routines.md": [
        "claim",
        "lease",
        "2 minutes",
        "heartbeat",
        "30 seconds",
        "attempt",
        "retries=",
        "`error`",
        "```mermaid",
    ],
    "concepts/holders.md": [
        "holder_of",
        "holder_for",
        "`task_not_held`",
        "[A-Za-z0-9._:-]",
        'routes="tasks"',
        "`task_claimed`",
        "`holder_quiet`",
        "`holder_back`",
        "quiet_after",
    ],
    "concepts/collector.md": [
        "collect=True",
        "flow.collect(",
        "`event_collected`",
        "`collect_failed`",
        "@event:",
        "`done`",
        '`kind: "collect"`',
        "no transition on it at all",
        "`event_not_allowed`",
        "`event_dropped`",
        "handle 'run_limit' with a transition or a collector",
    ],
    "concepts/locks.md": [
        "flow.lock(",
        "holds=",
        "`lock_wait`",
        "`lock_waiting`",
        "`lock_acquired`",
        "`lock_released`",
        "1 to 256 characters",
        "`invalid_context`",
        "the key changed from 'a' to 'b' while held",
        "before the releasing call returns",
        "The clock grants a free lock that still has waiters",
        "A paused token keeps its lock",
        "`GET /locks/{name}?key=...`",
        "`LockState`",
        "Position 0",
    ],
    "concepts/guards.md": [
        "when=",
        "otherwise=True",
        "count(",
        "payload.",
        "ctx.",
        "overlap",
        "Routines decide, and guards only route",
    ],
    "concepts/timers.md": ["timeout=", "ctx.schedule", "`timeout`", "after="],
    "concepts/context-notes-memory.md": [
        'ctx["key"]',
        "ctx.note",
        "ctx.memory",
        "500",
        "deleted when the token ends",
        "never the value",
    ],
    "concepts/pause-resume-cancel.md": [
        "held",
        "arrival",
        "stateous token pause",
        "stateous token resume",
        "stateous token cancel",
        "409",
    ],
    "concepts/parallel.md": [
        "parallel=[",
        'join="all"',
        'join="any"',
        "inputs=[",
        "`joined`",
        "branches.all(",
        "branches.any(",
        "`<parent>.<state>.<visit>.<workflow>`",
        "`<workflow>/<state>`",
        "`GET /tokens?parent=<id>`",
        "409",
        "`workflow`",
        "`token`",
        "`status`",
        "`final`",
        "`context`",
        "context.field",
        'into="reviews"',
        "`states.design_review.triage`",
        "otherwise=True",
        "### Tokens that a routine starts",
        "count('event')",
        "```mermaid",
    ],
    "concepts/reliability.md": [
        "**The ledger**",
        "**Leases**",
        "**The clock**",
        "**Idempotency keys**",
        "**The routine's memory**",
        "**The supervisor's outbox**",
        "**Pause and resume**",
        "Idempotency-Key",
        "statement_timeout",
        "2 minutes",
        "```mermaid",
    ],
    "concepts/agents.md": [
        "stateous[phd]",
        "poly-harness-dispatcher",
        "Dispatcher(",
        ".run(",
        "handle.session_id",
        "idle_timeout_s",
        "event.summary",
        "phd.ERROR_KINDS",
        "outcome_schema()",
        "ctx.memory",
        "dict[str, Any]",
        "UnsupportedFeature",
        '"session"',
    ],
}
NOT_SAID: dict[str, list[str]] = {
    "concepts/agents.md": ["not released", "start()"],
    "how-to/use-postgres.md": ["upgrades the tables in place"],
    "concepts/model.md": ["no nested or parallel states", "The engine has no nested states"],
    "concepts/parallel.md": [
        "no nested or parallel states",
        "The engine has no nested states",
        "the payload of the event that brought the child",
    ],
    "concepts/context-notes-memory.md": ["`.payload`"],
}
"""Old sentences that are no longer true."""
EXAMPLE_FILE = re.compile(r"\A# ((?:sdlc|deploys|render-farm|expense-approval)[\w-]*/\w+\.py)\b")
PYTHON = re.compile(r"```python\n(.*?)```", re.DOTALL)
FOR_THE_SUPERVISOR = {"writes", "schedules"}
"""Methods of `Context` that the supervisor calls, not a routine."""
ATTRIBUTE = re.compile(r"self\.([a-z]\w*)\s*(?::[^=\n]+)?=")
"""A public attribute that `Context` sets, such as `self.token: str = ...`."""


@pytest.mark.parametrize("name", sorted(FACTS))
def test_the_page_has_the_six_parts_in_order(name: str) -> None:
    text = page(name)
    positions = [text.index(part + "\n") for part in PARTS]
    assert positions == sorted(positions), name


@pytest.mark.parametrize("name", sorted(FACTS))
def test_the_page_holds_its_facts(name: str) -> None:
    text = page(name)
    for fact in FACTS[name]:
        assert fact in text, (name, fact)


def test_the_context_page_names_every_ctx_field() -> None:
    text = page("concepts/context-notes-memory.md")
    public = {name for name in vars(Context) if not name.startswith("_")}
    public |= set(ATTRIBUTE.findall(inspect.getsource(Context)))
    assert {"token", "memory", "note"} <= public
    for name in sorted(public - FOR_THE_SUPERVISOR):
        assert f"ctx.{name}" in text, name


@pytest.mark.parametrize("name", sorted(NOT_SAID))
def test_the_page_no_longer_says_old_things(name: str) -> None:
    text = page(name)
    for said in NOT_SAID[name]:
        assert said not in text, (name, said)


def test_the_agents_page_shows_coding_py_as_it_is() -> None:
    shown: set[str] = set()
    for block in PYTHON.findall(page("concepts/agents.md")):
        found = EXAMPLE_FILE.match(block)
        if found is not None:
            example: Path = ROOT / "examples" / found.group(1)
            assert block == example.read_text(encoding="utf-8"), found.group(1)
            shown.add(found.group(1))
    assert shown == {"sdlc-supervisor/coding.py"}


def test_the_model_defines_each_word_once() -> None:
    headings = re.findall(r"^### (.+)$", page("concepts/model.md"), re.MULTILINE)

    assert sorted(headings) == sorted(WORDS)


def test_the_two_sides_page_shows_the_contract_as_init_writes_it() -> None:
    contract = (ROOT / "examples" / "sdlc-supervisor" / "contract.py").read_text(encoding="utf-8")
    blocks = [
        block
        for block in PYTHON.findall(page("concepts/two-sides.md"))
        if block.startswith("# GENERATED from the `sdlc` workflow")
    ]

    assert blocks == [contract]


def test_the_inside_words_page_defines_each_inside_word_once() -> None:
    headings = re.findall(r"^### (.+)$", page("inside/words.md"), re.MULTILINE)

    assert sorted(headings) == sorted(INSIDE_WORDS)
