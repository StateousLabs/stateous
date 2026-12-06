"""The reference pages list exactly what the code has: the commands and their options,
the routes and the refusal codes. Each file and each limit has its place."""

from __future__ import annotations

import inspect
import re

from typer.core import TyperGroup

import stateous
import stateous.client
from stateous.control import errors
from stateous.control.store.errors import DatabaseHeld, ForeignDatabase, SchemaNotReady
from stateous.supervisor.folder import _config_text  # pyright: ignore[reportPrivateUsage]

from .pages import ROOT, TYPER_OWN, Command, child, cli, commands, options, page, section

HEADING = re.compile(r"^### stateous ([\w -]+)$", re.MULTILINE)
ROUTE = re.compile(r"`(GET|POST|PUT|DELETE) (/[^`]*)`")
CODE_ROW = re.compile(r"^\| `([a-z_]+)` \| \d{3}", re.MULTILINE)
"""A row of the table of refusal codes: the code, then its status. A row of a table of
fields has no status."""
LITERAL_CODE = re.compile(
    r'(?:refusal|Problem|_answer)\(\s*\d+,[^\n]*?"([a-z_]+)"\s*\)'
    r'|code="([a-z_]+)"|"code": "([a-z_]+)"'
)
"""A code that the API or `serve` writes as text: in `refusal(...)`, `Problem(...)` and
`_answer(...)`, as `code=` and as a JSON key."""
API_ROUTE = re.compile(r'Route\("([^"]+)", [^\n]*methods=\["([A-Z]+)"\]\)')
PATH_PART = re.compile(r"\{\w+(:\w+)?\}")
LISTING = "GET /tokens?parent=<id>"
"""The one route form on the page that is a query, not a path of its own."""


def real_routes() -> set[str]:
    """Each route of the API as `METHOD /path`, with `{id}` for a token or a task."""
    source = (ROOT / "src/stateous/control/api.py").read_text(encoding="utf-8")
    found: set[str] = set()
    for path, method in API_ROUTE.findall(source):
        shown = PATH_PART.sub("{id}", path).replace("{id}/events/{id}", "{id}/events/{event}")
        found.add(f"{method} {shown}")
    return found


def subclasses(cls: type[errors.ControlPlaneError]) -> set[type[errors.ControlPlaneError]]:
    """Every subclass of `cls`, at every depth."""
    found: set[type[errors.ControlPlaneError]] = set(cls.__subclasses__())
    for sub in list(found):
        found |= subclasses(sub)
    return found


def real_codes() -> set[str]:
    """Each refusal code: those of the engine's errors, and those that the API and
    `serve` write as text."""
    library_only = {  # the library's own: never sent
        errors.GraphConflict,
        errors.NoticesOff,
        DatabaseHeld,
        ForeignDatabase,
        SchemaNotReady,
        errors.ScopeConflict,
    }
    codes: set[str] = {
        cls.code for cls in subclasses(errors.ControlPlaneError) if cls not in library_only
    }
    codes.add(errors.ControlPlaneError.code)
    for name in ("src/stateous/control/api.py", "src/stateous/cli/serving.py"):
        text = (ROOT / name).read_text(encoding="utf-8")
        for groups in LITERAL_CODE.findall(text):
            codes |= {code for code in groups if code}
    return codes


def test_there_are_eight_commands() -> None:
    group = cli()

    assert set(group.commands) == {
        "compile",
        "serve",
        "migrate",
        "init",
        "supervise",
        "token",
        "holder",
        "install",
    }
    token = child(group, "token")
    assert isinstance(token, TyperGroup)
    assert set(token.commands) == {
        "start", "fire", "show", "pause", "resume", "cancel", "purge", "reset-counts",
    }  # fmt: skip
    holder = child(group, "holder")
    assert isinstance(holder, TyperGroup)
    assert set(holder.commands) == {"release", "cancel-release", "release-all"}
    install = child(group, "install")
    assert isinstance(install, TyperGroup)
    assert set(install.commands) == {"skill"}


def test_the_cli_reference_has_exactly_the_commands() -> None:
    real = {
        " ".join(path)
        for path, command in commands(cli()).items()
        if not isinstance(command, TyperGroup)
    }

    assert set(HEADING.findall(page("reference/cli.md"))) == real


def test_the_cli_reference_names_every_option_in_its_command() -> None:
    text = page("reference/cli.md").replace("### ", "## ")
    for path, command in commands(cli()).items():
        if isinstance(command, TyperGroup):
            continue
        part = section(text, "## stateous " + " ".join(path))
        for option in options(command):
            assert f"`{option}" in part, (path, option)


def test_the_http_reference_has_exactly_the_routes() -> None:
    shown = {f"{method} {path}" for method, path in ROUTE.findall(page("reference/http.md"))}

    assert real_routes() <= shown
    assert shown - {LISTING} <= real_routes()


def test_the_http_reference_has_exactly_the_codes() -> None:
    assert set(CODE_ROW.findall(page("reference/http.md"))) == real_codes()


def test_the_files_page_shows_each_file() -> None:
    text = page("reference/files.md")
    for said in (
        "stateous.yaml",
        "url:",
        "contract.py",
        "pyproject.toml",
        "build/",
        ".json",
        "--stateous-path",
        ".stateous/outbox.db",
    ):
        assert said in text, said


def test_the_limits_page_has_both_parts() -> None:
    text = page("reference/limits.md")

    assert "## What Stateous does not do" in text
    assert "## Known limits" in text


def test_the_python_reference_covers_every_public_name() -> None:
    text = page("reference/python.md")
    for name in stateous.__all__:
        assert f"::: stateous.{name}\n" in text, name
    for name in stateous.client.__all__:
        if name != "Client":
            assert f"::: stateous.client.{name}\n" in text, name


def test_every_public_name_has_a_docstring() -> None:
    for name in stateous.__all__:
        value: object = getattr(stateous, name)
        if not (inspect.isclass(value) or inspect.isfunction(value)):
            continue
        assert inspect.getdoc(value), name
        members: dict[str, object] = dict(vars(value)) if inspect.isclass(value) else {}
        for member_name, member in members.items():
            if not member_name.startswith("_") and inspect.isfunction(member):
                assert inspect.getdoc(member), f"{name}.{member_name}"


def test_the_files_page_shows_stateous_yaml_as_init_writes_it() -> None:
    blocks = re.findall(r"```yaml\n(.*?)```", page("reference/files.md"), re.DOTALL)

    assert _config_text("http://127.0.0.1:8080") in blocks


HANDLED = re.compile(r"^\s+(\w+): _answer\((\d{3})", re.MULTILINE)
"""A row of the API's map of an engine error to its status."""
LITERAL_STATUS = re.compile(r'(?:refusal|Problem)\(\s*(\d{3}),[^\n]*?"([a-z_]+)"\s*\)')
"""A code that the API writes as text, with its status."""
CODE_STATUS_ROW = re.compile(r"^\| `([a-z_]+)` \| (\d{3})", re.MULTILINE)
SYNOPSIS = re.compile(r"```text\n(stateous [^\n]+)\n```")
OPTION = re.compile(r"`(--[a-z][a-z-]*)")


def real_statuses() -> dict[str, int]:
    """The status of each refusal code that has one fixed status."""
    source = (ROOT / "src/stateous/control/api.py").read_text(encoding="utf-8")
    handled = {name: int(status) for name, status in HANDLED.findall(source)}
    found: dict[str, int] = {}
    for cls in subclasses(errors.ControlPlaneError):
        status = next((handled[c.__name__] for c in cls.__mro__ if c.__name__ in handled), None)
        if status is not None:
            found[cls.code] = status
    for name in ("src/stateous/control/api.py", "src/stateous/cli/serving.py"):
        text = (ROOT / name).read_text(encoding="utf-8")
        for status, code in LITERAL_STATUS.findall(text):
            found.setdefault(code, int(status))
    return found


def test_the_http_reference_gives_each_code_its_status() -> None:
    shown = {
        code: int(status) for code, status in CODE_STATUS_ROW.findall(page("reference/http.md"))
    }
    real = real_statuses()

    assert {"attempt_over", "task_not_held", "not_found", "database_busy"} <= set(real)
    for code, status in real.items():
        assert shown.get(code) == status, (code, shown.get(code), status)


def test_every_option_on_the_cli_reference_is_real() -> None:
    real: set[str] = set(options(cli())) | TYPER_OWN
    for command in commands(cli()).values():
        real |= options(command)
    shown = set(OPTION.findall(page("reference/cli.md")))

    assert shown, "no option found"
    assert shown <= real, shown - real


def test_every_synopsis_on_the_cli_reference_is_real() -> None:
    group = cli()
    found = SYNOPSIS.findall(page("reference/cli.md"))
    assert len(found) >= 5
    for line in found:
        words = line.replace("[", " ").replace("]", " ").split()[1:]
        command: Command = group
        while isinstance(command, TyperGroup) and words and words[0] in command.commands:
            command = child(command, words.pop(0))
        assert not isinstance(command, TyperGroup), line
        for word in words:
            if word.startswith("--"):
                assert word in options(command) | options(group), (line, word)
