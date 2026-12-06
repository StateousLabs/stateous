"""The pages under docs/examples/ show the example files as they are."""

from __future__ import annotations

import re

from .pages import ROOT, page

EXAMPLE_FILE = re.compile(r"\A# (deploys[\w-]*/\w+\.py)\b")
PYTHON = re.compile(r"```python\n(.*?)```", re.DOTALL)


def test_the_deploys_page_shows_the_example_files_as_they_are() -> None:
    shown: set[str] = set()
    for block in PYTHON.findall(page("examples/deploys.md")):
        found = EXAMPLE_FILE.match(block)
        if found is not None:
            example = ROOT / "examples" / found.group(1)
            assert block == example.read_text(encoding="utf-8"), found.group(1)
            shown.add(found.group(1))
    assert shown == {
        "deploys/schemas.py",
        "deploys/flow.py",
        "deploys/app.py",
        "deploys-supervisor/deploying.py",
        "deploys-supervisor/checking.py",
    }


def test_the_deploys_page_names_what_the_example_shows() -> None:
    text = page("examples/deploys.md")
    for fact in (
        "flow.lock(",
        'run_limit="10m"',
        "Limit(",
        "reset_counts",
        "count('failed') < 3",
        "retries=1",
        "ctx.schedule",
        "stateous serve --app app:plane",
    ):
        assert fact in text, fact
