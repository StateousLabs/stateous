"""The pages under docs/examples/ show the example files as they are."""

from __future__ import annotations

import re

from .pages import ROOT, page

EXAMPLE_FILE = re.compile(r"\A# ((?:deploys|render-farm)[\w-]*/\w+\.py)\b")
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


def test_the_render_farm_page_shows_the_example_files_as_they_are() -> None:
    shown: set[str] = set()
    for block in PYTHON.findall(page("examples/render-farm.md")):
        found = EXAMPLE_FILE.match(block)
        if found is not None:
            example = ROOT / "examples" / found.group(1)
            assert block == example.read_text(encoding="utf-8"), found.group(1)
            shown.add(found.group(1))
    assert shown == {
        "render-farm/schemas.py",
        "render-farm/flow.py",
        "render-farm/app.py",
        "render-farm-supervisor/work.py",
        "render-farm-supervisor/shard_1_rendering.py",
        "render-farm-supervisor/collect_shard_1_holder_quiet.py",
    }


def test_the_render_farm_page_names_what_the_example_shows() -> None:
    text = page("examples/render-farm.md")
    for fact in (
        "same_holder_of=rendering",
        'on_silence="wait"',
        "quiet_after",
        "release_holder",
        'collect("holder_quiet")',
        'collect("holder_back")',
        "OWNERS[target.holder] == caller",
        'scope=["team"]',
        'join="all"',
        "ctx.memory",
        "Serve(build(...), caller=owner_of)",
        "x-machine-owner",
        "is not security",
        "two shards",
        "machine.py",
        "403",
        "stateous serve --app app:plane",
    ):
        assert fact in text, fact
