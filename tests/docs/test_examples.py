"""The pages under docs/examples/ show the example files as they are."""

from __future__ import annotations

import json
import re

from .pages import ROOT, page

EXAMPLE_FILE = re.compile(r"\A# ((?:deploys|render-farm|expense-approval)[\w-]*/\w+\.py)\b")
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


def test_the_expense_approval_page_shows_the_example_files_as_they_are() -> None:
    shown: set[str] = set()
    for block in PYTHON.findall(page("examples/expense-approval.md")):
        found = EXAMPLE_FILE.match(block)
        if found is not None:
            example = ROOT / "examples" / found.group(1)
            assert block == example.read_text(encoding="utf-8"), found.group(1)
            shown.add(found.group(1))
    assert shown == {
        "expense-approval/schemas.py",
        "expense-approval/flow.py",
        "expense-approval/app.py",
        "expense-approval-supervisor/manager_review.py",
        "expense-approval-supervisor/work.py",
        "expense-approval-supervisor/collect_comment_added.py",
    }


def test_the_expense_approval_page_names_what_the_example_shows() -> None:
    text = page("examples/expense-approval.md")
    for fact in (
        "collect=True",
        "count('rejected') < 3",
        'reset_counts(["rejected"])',
        'target.event == "paid"',
        "return None",
        'timeout="7d"',
        "ctx.schedule",
        "pause",
        "purge",
        "stateous serve build/expense-approval.json",
        "in-process test",
        "no authorizer",
    ):
        assert fact in text, fact


CURL_BODY = re.compile(r"-d (?:'(?P<single>\{[^']*)'|\"(?P<double>\{(?:[^\"\\]|\\.)*)\")")
DOCUMENTS = (
    "docs/examples/deploys.md",
    "docs/examples/render-farm.md",
    "examples/deploys/README.md",
    "examples/render-farm/README.md",
    "docs/examples/expense-approval.md",
    "examples/expense-approval/README.md",
)


def test_every_curl_body_in_the_example_docs_is_valid_json() -> None:
    """The commands of a walk-through must work as written: a body is JSON once the shell
    has replaced its variables (here by a sample time) and its escapes."""
    bodies = 0
    for name in DOCUMENTS:
        text = (ROOT / name).read_text(encoding="utf-8")
        for found in CURL_BODY.finditer(text):
            if found.group("single") is not None:
                body = found.group("single")
            else:
                body = found.group("double").replace('\\"', '"').replace("\\\\", "\\")
            body = body.replace("$AT", "2026-12-07T12:00:00Z")
            try:
                json.loads(body)
            except ValueError as error:
                raise AssertionError(f"{name}: not JSON: {body}") from error
            bodies += 1
    # the render-farm page and README start 3 jobs and release 1, each; the expense-approval
    # page and README add a comment, each
    assert bodies >= 10
