"""The refusals of `serve` for a host name, a port, a database and a stored graph."""

# pyright: reportPrivateUsage=false
from __future__ import annotations

import errno
import socket
import sys
from pathlib import Path
from typing import Any

import pytest

from stateous.cli import serving
from stateous.cli.serving import ServeRefused
from stateous.control.store import ForeignDatabase


def test_a_host_name_is_bound_as_ipv4() -> None:
    listener = serving.bound("localhost", 0)
    try:
        assert listener.family == socket.AF_INET
    finally:
        listener.close()


def test_a_port_error_other_than_in_use_shows_the_system_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(host: str, port: int) -> socket.socket:
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(serving, "bound", refuse)

    with pytest.raises(ServeRefused) as raised:
        serving._listen("127.0.0.1", 80)

    assert str(raised.value) == "cannot listen on 127.0.0.1:80: Permission denied"


def test_a_database_of_another_program_is_refused_in_one_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def foreign(document: dict[str, Any], **options: Any) -> object:
        raise ForeignDatabase("a table  has\nanother shape")

    monkeypatch.setattr(serving, "ControlPlane", foreign)

    with pytest.raises(ServeRefused) as raised:
        serving._open({}, "postgresql://user:secret@host/db")

    assert str(raised.value) == (
        "cannot use the database postgresql://user:***@host/db: a table has another shape"
    )


def test_a_failure_while_reading_the_stored_graph_is_one_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def lost(document: dict[str, Any], **options: Any) -> object:
        raise RuntimeError("the connection\nwas lost")

    monkeypatch.setattr(serving, "ControlPlane", lost)

    with pytest.raises(ServeRefused) as raised:
        serving._open({}, "sqlite:///s.db")

    assert str(raised.value) == "cannot open the database sqlite:///s.db: the connection was lost"


def test_a_database_text_that_is_not_a_url_shows_as_it_is() -> None:
    assert serving.shown_db("not a url") == "not a url"


# ── `--app module:function` ─────────────────────────────────────────────


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A working directory for the app modules, and a `sys.path` and `sys.modules`
    that the test may change."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "modules", dict(sys.modules))
    return tmp_path


def refused(app: str) -> str:
    with pytest.raises(ServeRefused) as raised:
        serving.prepare_serve_app(app, "127.0.0.1:0")
    return str(raised.value)


@pytest.mark.parametrize("app", ["app", "app:", ":plane", "", "my-app:plane", "app:1plane"])
def test_an_app_that_is_not_module_colon_function_is_refused(app: str) -> None:
    assert refused(app) == (
        f"--app {app!r} is not module:function; write, for example, --app app:plane"
    )


def test_an_app_module_that_is_missing_is_refused_and_names_the_folder(folder: Path) -> None:
    message = refused("nomodule_here:plane")

    assert message.startswith("--app nomodule_here:plane: cannot find the module 'nomodule_here'")
    assert str(folder) in message


def test_an_app_module_that_imports_a_missing_module_is_not_called_missing(folder: Path) -> None:
    (folder / "needs_other.py").write_text("import not_installed_anywhere\n", encoding="utf-8")

    message = refused("needs_other:plane")

    assert "importing 'needs_other' failed" in message
    assert "not_installed_anywhere" in message


def test_an_app_module_that_raises_when_imported_is_refused(folder: Path) -> None:
    (folder / "raises_on_import.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")

    assert refused("raises_on_import:plane") == (
        "--app raises_on_import:plane: importing 'raises_on_import' failed: RuntimeError: boom"
    )


def test_an_app_module_that_exits_when_imported_is_refused(folder: Path) -> None:
    (folder / "exits_on_import.py").write_text("raise SystemExit(3)\n", encoding="utf-8")

    assert "importing 'exits_on_import' failed: SystemExit" in refused("exits_on_import:plane")


def test_an_app_function_that_is_missing_is_refused(folder: Path) -> None:
    (folder / "no_function.py").write_text("other = 1\n", encoding="utf-8")

    assert refused("no_function:plane") == (
        "--app no_function:plane: the module 'no_function' has no 'plane'"
    )


def test_an_app_that_is_not_a_function_is_refused(folder: Path) -> None:
    (folder / "not_callable.py").write_text("plane = 5\n", encoding="utf-8")

    assert refused("not_callable:plane") == "--app not_callable:plane: 'plane' is not a function"


def test_an_app_function_that_raises_is_refused(folder: Path) -> None:
    (folder / "raises_on_call.py").write_text(
        "def plane():\n    raise ValueError('no database\\nhere')\n", encoding="utf-8"
    )

    assert refused("raises_on_call:plane") == (
        "--app raises_on_call:plane: plane() failed: ValueError: no database here"
    )


def test_an_app_function_that_returns_another_type_is_refused(folder: Path) -> None:
    (folder / "returns_none.py").write_text("def plane():\n    pass\n", encoding="utf-8")

    assert refused("returns_none:plane") == (
        "--app returns_none:plane: plane() must return a ControlPlane or a Serve, not NoneType"
    )


def test_a_refused_app_leaves_its_port_free(folder: Path) -> None:
    (folder / "returns_text.py").write_text("def plane():\n    return 'x'\n", encoding="utf-8")
    listener = serving.bound("127.0.0.1", 0)
    port = listener.getsockname()[1]
    listener.close()

    with pytest.raises(ServeRefused):
        serving.prepare_serve_app("returns_text:plane", f"127.0.0.1:{port}")

    serving.bound("127.0.0.1", port).close()


def test_an_app_function_that_returns_a_serve_is_accepted(folder: Path) -> None:
    (folder / "returns_serve.py").write_text(
        "from stateous import ControlPlane, Serve\n"
        "DOC = {'stateous': 1, 'workflow': 'w', 'states': {'a': {'emits': ['d']}},"
        " 'events': {'d': {}}, 'transitions': [{'from': '__start__', 'to': 'a'},"
        " {'from': 'a', 'to': '__end__', 'on': 'd'}], 'schemas': {}}\n"
        "def plane():\n"
        "    return Serve(ControlPlane(DOC, database='sqlite://', migrate=True), routes='tasks')\n",
        encoding="utf-8",
    )

    ready = serving.prepare_serve_app("returns_serve:plane", "127.0.0.1:0")
    ready.close()
