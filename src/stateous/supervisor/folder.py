"""A supervisor's folder: `stateous.yaml`, the generated `contract.py`, the routines.

`stateous init supervisor` writes it (`write_folder`). `stateous supervise` reads it
(`load_folder`). The folder never holds the graph: `contract.py` is its only
knowledge of the workflow."""

from __future__ import annotations

import ast
import json
import re
import socket
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import httpx2
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from stateous.model.contract import EVENT_PREFIX
from stateous.model.host import host_problem

CONFIG = "stateous.yaml"
CONTRACT = "contract.py"
DEFAULT_TASKS = 4
MAX_TASKS = 1000
"""The most routines at once: the API takes at most 1000 tasks in one heartbeat."""

TAKEN_NAMES = frozenset({"contract", "stateous", *sys.stdlib_module_names})
"""Module names that a stub file must not have: a file of the folder with such a
name would hide that module (the folder is first on the import path)."""

_CHECKSUM = re.compile(r'^__checksum__ = "(sha256:[0-9a-f]{64})"$', re.MULTILINE)


class FolderError(Exception):
    """A supervisor's folder that cannot be used. The message is one plain sentence."""


class FolderConfig(BaseModel):
    """`stateous.yaml`."""

    model_config = ConfigDict(extra="forbid")

    url: str
    """The control plane."""
    tasks: int = Field(default=DEFAULT_TASKS, ge=1, le=MAX_TASKS)
    """How many routines run at once."""
    name: str | None = Field(default=None, min_length=1, max_length=128)
    """The supervisor's name in the token's history. Default: the host name."""
    labels: dict[str, str] | None = None
    """Labels that each claim asks for: only a task whose token has each of them."""

    @field_validator("url")
    @classmethod
    def _http(cls, url: str) -> str:
        if not url.startswith(("http://", "https://")):
            raise ValueError(f"url: {url!r} is not an http:// or https:// address")
        try:
            parsed = httpx2.URL(url)
        except (httpx2.InvalidURL, ValueError) as error:
            said = str(error)
            raise ValueError(
                f"url: {url!r} is not a valid address: {said[:1].lower()}{said[1:]}"
            ) from None
        if not parsed.host:
            raise ValueError(f"url: {url!r} has no host")
        problem = host_problem(parsed.host)
        if problem is not None:
            raise ValueError(f"url: {url!r} has a host that is not valid: {problem}")
        if parsed.port is not None and not 0 < parsed.port <= 65535:
            raise ValueError(f"url: {url!r} has the port {parsed.port}; a port is 1 to 65535")
        return url.rstrip("/")

    def supervisor_name(self) -> str:
        return self.name or socket.gethostname()


@dataclass(frozen=True)
class Folder:
    """A supervisor's folder, loaded."""

    path: Path
    config: FolderConfig
    checksum: str
    """The checksum of the graph that `contract.py` was generated from."""
    collected: tuple[str, ...] = ()
    """The claim names of the events the workflow collects (`__collected__` in
    `contract.py`): `@event:<name>`. Empty when the workflow collects nothing."""


def load_folder(path: Path) -> Folder:
    """Read the folder's `stateous.yaml` and the checksum in its `contract.py`.
    The routines are not imported here."""
    if not path.is_dir():
        raise FolderError(f"{path} is not a folder")
    contract, config = path / CONTRACT, path / CONFIG
    for needed in (contract, config):
        if not needed.is_file():
            raise FolderError(
                f"{path} has no {needed.name}: run `stateous init supervisor URL {path}`"
            )
    try:
        text = contract.read_text(encoding="utf-8")
        data: Any = yaml.safe_load(config.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise FolderError(f"cannot read {path}: {_one_line(str(error))}") from None
    found = _CHECKSUM.search(text)
    if found is None:
        raise FolderError(
            f"{contract} has no __checksum__: run `stateous init supervisor URL {path}` again"
        )
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise FolderError(f"cannot use {config}: it is not a mapping of settings")
    try:
        settings = FolderConfig.model_validate(data)
    except ValidationError as error:
        raise FolderError(f"cannot use {config}: {plain_problems(error)}") from None
    return Folder(path.resolve(), settings, found.group(1), _collected(text))


def _collected(contract: str) -> tuple[str, ...]:
    """The tuple `__collected__` of a contract's text, read without importing it."""
    try:
        tree = ast.parse(contract)
    except (SyntaxError, ValueError):
        return ()
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "__collected__"
        ):
            try:
                value: object = ast.literal_eval(node.value)
            except ValueError:
                return ()
            if isinstance(value, tuple):
                return tuple(str(name) for name in cast("tuple[object, ...]", value))
    return ()


def plain_problems(error: ValidationError) -> str:
    """What is wrong with a settings file, in plain words on one line: each setting
    named as it is written, and what is wrong with it. No pydantic types or links."""
    said: list[str] = []
    for problem in error.errors():
        where = ".".join(str(part) for part in problem["loc"])
        if problem["type"] == "value_error":
            said.append(problem["msg"].removeprefix("Value error, "))
        elif problem["type"] == "extra_forbidden":
            said.append(f"{where}: there is no such setting")
        elif problem["type"] == "missing":
            said.append(f"{where}: missing")
        else:
            said.append(f"{where}: {problem['msg'][:1].lower()}{problem['msg'][1:]}")
    return "; ".join(said)


def stub_name(state: str) -> str:
    """The file a state's stub goes in: `<state>.py`; `<workflow>_<state>.py` for a
    state of a child workflow (`<workflow>/<state>`); or with `_routine` added when the
    name is that of a module that the file would hide (`TAKEN_NAMES`). The stub of a
    collected event (`@event:<event>`) is `collect_<event>.py`, or
    `collect_<workflow>_<event>.py` in a child workflow."""
    name = _stem(state)
    if name in TAKEN_NAMES:
        return f"{name}_routine.py"
    return f"{name}.py"


def stub_names(states: Sequence[str]) -> dict[str, str]:
    """The stub file of each state: `stub_name`, unless an earlier state has that
    name. Then `<stem>_2.py`, `<stem>_3.py` …, never the name of another state's
    file. The main state `a_b` and the child state `a/b` both map to `a_b.py`."""
    natural = {state: stub_name(state) for state in states}
    used = set(natural.values())
    names: dict[str, str] = {}
    taken: set[str] = set()
    for state in states:
        name = natural[state]
        if name in taken:
            stem, number = name.removesuffix(".py"), 2
            while f"{stem}_{number}.py" in used:
                number += 1
            name = f"{stem}_{number}.py"
            used.add(name)
        taken.add(name)
        names[state] = name
    return names


def implemented_states(folder: Path) -> set[str]:
    """The states that a file in `folder` marks with `@on_state(states.<state>)`, as
    Python names: `in_progress`, or `security.triage` for `states.security.triage`. The
    events it marks with `@on_event(events.<event>)` count too, as `@event:<event>`, or
    `security.@event:<event>` for `events.security.<event>`. The files are parsed, not
    imported. A file that does not parse is not counted."""
    found: set[str] = set()
    for path in sorted(folder.glob("*.py")):
        if path.name == CONTRACT:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                for decorator in node.decorator_list:
                    state = _marked_state(decorator)
                    if state is not None:
                        found.add(state)
    return found


def write_folder(
    folder: Path,
    *,
    url: str,
    contract: str,
    states: Sequence[str],
    stub: Callable[[str], str],
) -> list[str]:
    """Write `contract.py` (always), a stub for each state that no file implements
    (never over an existing file), and `stateous.yaml` (only when absent). Two states
    never share a stub file (`stub_names`). Returns one line for each file: `wrote`,
    `kept` or `skipped`."""
    folder.mkdir(parents=True, exist_ok=True)
    done: list[str] = []
    target = folder / CONTRACT
    target.write_text(contract, encoding="utf-8", newline="\n")
    done.append(f"wrote    {target}")
    implemented = implemented_states(folder)
    names = stub_names(states)
    owners = {stub_name(state): state for state in reversed(states)}
    for state in states:
        path = folder / names[state]
        if _identifier(state) in implemented:
            done.append(f"kept     the routine of {state!r}")
        elif path.exists():
            done.append(f"skipped  {path}: the file exists and has no routine for {state!r}")
        else:
            path.write_text(stub(state), encoding="utf-8", newline="\n")
            why = ""
            if names[state] != stub_name(state):
                why = f" ({stub_name(state)} is the stub of {owners[stub_name(state)]!r})"
            elif _stem(state) in TAKEN_NAMES:
                why = f" ({_stem(state)}.py would hide a Python module)"
            done.append(f"wrote    {path}{why}")
    config = folder / CONFIG
    if config.exists():
        done.append(f"kept     {config}")
    else:
        config.write_text(_config_text(url), encoding="utf-8", newline="\n")
        done.append(f"wrote    {config}")
    return done


def _config_text(url: str) -> str:
    return (
        "# A Stateous supervisor. Run it with: stateous supervise <this folder>\n"
        f"url: {json.dumps(url)}    # the control plane\n"
        f"tasks: {DEFAULT_TASKS}    # how many routines run at once\n"
        "# name: build-box-1    # optional; default: the host name\n"
    )


def _identifier(state: str) -> str:
    """A state as `states.<...>` names it: `in_progress`; `security_review.triage` for
    the state `triage` of the child workflow `security-review`. A collected event keeps
    its `@event:`: `@event:answer_noted`, `security_review.@event:answer_noted`."""
    return state.replace("-", "_").replace("/", ".")


def _stem(state: str) -> str:
    """A state as a file name, without `.py`: `security_review_triage`; for a collected
    event, `collect_answer_noted` or `collect_security_review_answer_noted`."""
    stem = _identifier(state).replace(".", "_")
    if EVENT_PREFIX in stem:
        return "collect_" + stem.replace(EVENT_PREFIX, "")
    return stem


def _marked_state(decorator: ast.expr) -> str | None:
    """`x` for a decorator `on_state(states.x)` or `stateous.on_state(contract.states.x)`;
    `w.x` for `on_state(states.w.x)`, a state of the child workflow `w`. For
    `on_event(events.x)`: `@event:x`, or `w.@event:x` for `on_event(events.w.x)`."""
    if not isinstance(decorator, ast.Call) or len(decorator.args) != 1:
        return None
    called = decorator.func
    if isinstance(called, ast.Name):
        name = called.id
    elif isinstance(called, ast.Attribute):
        name = called.attr
    else:
        return None
    if name not in ("on_state", "on_event"):
        return None
    root = "states" if name == "on_state" else "events"
    parts: list[str] = []
    node = decorator.args[0]
    while isinstance(node, ast.Attribute):
        parts.insert(0, node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.insert(0, node.id)
    if root not in parts:
        return None
    after = parts[len(parts) - parts[::-1].index(root) :]
    if not 1 <= len(after) <= 2:
        return None
    if name == "on_event":
        after[-1] = f"{EVENT_PREFIX}{after[-1]}"
    return ".".join(after)


def _one_line(text: str) -> str:
    return " ".join(text.split())
