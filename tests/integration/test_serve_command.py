"""`stateous serve`: its refusals as one sentence, and a real process that a signal
stops gracefully."""

import json
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx2
import pytest
from sqlalchemy import create_engine, update
from typer.testing import CliRunner

from stateous import Client
from stateous.cli.main import app
from stateous.cli.serving import prepare_serve
from stateous.control.store import tables

from .supervising import compile_flow, wait_for
from .test_supervise_process import FLOW, interrupt, released_folder, started, text_of

runner = CliRunner()


def write(path: Path, document: dict[str, Any]) -> Path:
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return path


def free() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def database(tmp_path: Path) -> str:
    return f"sqlite:///{(tmp_path / 'stateous.db').as_posix()}"


def test_serve_is_a_command() -> None:
    assert "serve" in runner.invoke(app, ["--help"]).output


def test_serve_refuses_a_port_in_use_with_one_sentence(
    tmp_path: Path, sdlc: dict[str, Any]
) -> None:
    graph = write(tmp_path / "sdlc.json", sdlc)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        result = runner.invoke(
            app,
            ["serve", str(graph), "--db", database(tmp_path), "--listen", f"127.0.0.1:{port}"],
        )

    assert result.exit_code == 1
    assert "already uses that port" in result.output
    assert "Traceback" not in result.output
    assert len(result.output.strip().splitlines()) == 1


def test_serve_refuses_a_listen_that_is_not_host_and_port(
    tmp_path: Path, sdlc: dict[str, Any]
) -> None:
    graph = write(tmp_path / "sdlc.json", sdlc)

    result = runner.invoke(
        app, ["serve", str(graph), "--db", database(tmp_path), "--listen", "0.0.0.0"]
    )

    assert result.exit_code == 1
    assert "is not HOST:PORT" in result.output
    assert not (tmp_path / "stateous.db").exists()


def test_serve_refuses_a_database_that_another_control_plane_serves(
    tmp_path: Path, sdlc: dict[str, Any]
) -> None:
    graph = write(tmp_path / "sdlc.json", sdlc)
    first = prepare_serve(graph, database(tmp_path), "127.0.0.1:0")
    try:
        result = runner.invoke(
            app,
            ["serve", str(graph), "--db", database(tmp_path), "--listen", f"127.0.0.1:{free()}"],
        )
    finally:
        first.close()

    assert result.exit_code == 1
    assert "serves this database" in result.output
    assert len(result.output.strip().splitlines()) == 1


def wait_for_health(url: str, process: subprocess.Popen[str]) -> None:
    deadline = time.monotonic() + 30
    with httpx2.Client(timeout=1) as http:
        while time.monotonic() < deadline:
            assert process.poll() is None, process.communicate()[1]
            try:
                if http.get(f"{url}/health").status_code == 200:
                    return
            except httpx2.TransportError:
                pass
            time.sleep(0.1)
    raise AssertionError("serve did not answer within 30 seconds")


def start_serve(tmp_path: Path, graph: Path, port: int) -> subprocess.Popen[str]:
    """`stateous serve` in its own process (on Windows: its own process group, so
    that CTRL_BREAK_EVENT reaches only it)."""
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    command = [
        sys.executable, "-m", "stateous", "serve", str(graph),
        "--db", database(tmp_path), "--listen", f"127.0.0.1:{port}",
    ]  # fmt: skip
    return subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, creationflags=flags
    )


STOP: int = signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGINT
"""The signal that stops `serve` gracefully."""


def test_serve_runs_until_a_signal_and_then_releases_the_database(
    tmp_path: Path, sdlc: dict[str, Any]
) -> None:
    graph = write(tmp_path / "sdlc.json", sdlc)
    port = free()
    url = f"http://127.0.0.1:{port}"
    process = start_serve(tmp_path, graph, port)
    try:
        wait_for_health(url, process)
        with Client(url) as client:
            assert client.start("T-1", {"repo": "acme/api"})["state"] == "coding"
        process.send_signal(STOP)
        _, err = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()

    assert process.returncode == 0, err
    assert f"serving on {url}" in err
    assert "stopped" in err
    assert "Traceback" not in err
    prepare_serve(graph, database(tmp_path), "127.0.0.1:0").close()  # the hold was given up


def test_serve_stops_with_exit_1_when_another_control_plane_takes_the_database(
    tmp_path: Path, sdlc: dict[str, Any]
) -> None:
    graph = write(tmp_path / "sdlc.json", sdlc)
    port = free()
    process = start_serve(tmp_path, graph, port)
    try:
        wait_for_health(f"http://127.0.0.1:{port}", process)
        engine = create_engine(database(tmp_path))
        with engine.begin() as connection:
            connection.execute(update(tables.ControlPlane).values(serving="another-control-plane"))
        engine.dispose()
        _, err = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.send_signal(STOP)
            try:
                process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()

    assert process.returncode == 1, err
    assert "another control plane took this database" in err
    assert err.strip().splitlines()[-1].startswith("error: ")
    assert "Traceback" not in err


APP = """
import json

from stateous import ControlPlane, Limit

DOCUMENT = json.loads({document!r})


def authorize(caller, action, labels, target):
    return action != "release"


def capacity(caller, labels):
    return [Limit("all", 1)]


def plane():
    return ControlPlane(
        DOCUMENT,
        database={database!r},
        migrate=True,
        authorize=authorize,
        capacity=capacity,
    )
"""

WORK: dict[str, Any] = {
    "stateous": 1,
    "workflow": "w",
    "states": {"work": {"emits": ["done"]}},
    "events": {"done": {}},
    "transitions": [
        {"from": "__start__", "to": "work"},
        {"from": "work", "to": "__end__", "on": "done"},
        {"from": "work", "to": "work", "on": "holder_lost"},
    ],
    "schemas": {},
}


def write_app(tmp_path: Path, document: dict[str, Any] = WORK) -> None:
    source = APP.format(document=json.dumps(document), database=database(tmp_path))
    (tmp_path / "app.py").write_text(source, encoding="utf-8")


SERVE_APP = """
import json

from stateous import ControlPlane, Serve

DOCUMENT = json.loads({document!r})


def authorize(caller, action, labels, target):
    return action != "release" or caller == target.holder


def plane():
    control = ControlPlane(
        DOCUMENT, database={database!r}, migrate=True, authorize=authorize
    )
    return Serve(control, caller=lambda request: request.headers.get("x-device"), routes={routes!r})
"""


def write_serve_app(tmp_path: Path, routes: str) -> None:
    source = SERVE_APP.format(document=json.dumps(WORK), database=database(tmp_path), routes=routes)
    (tmp_path / "serveapp.py").write_text(source, encoding="utf-8")


def start_app(
    tmp_path: Path, port: int, *extra: str, app: str = "app:plane"
) -> subprocess.Popen[str]:
    """`stateous serve --app app:plane` with `tmp_path` as the working directory (on Windows: its
    own process group, so that CTRL_BREAK_EVENT reaches only it, as in `start_serve`)."""
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    command = [
        sys.executable, "-m", "stateous", "serve", "--app", app,
        "--listen", f"127.0.0.1:{port}", *extra,
    ]  # fmt: skip
    return subprocess.Popen(
        command,
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=flags,
    )


def test_serve_app_serves_a_plane_with_a_four_parameter_authorizer_and_a_capacity(
    tmp_path: Path,
) -> None:
    write_app(tmp_path)
    port = free()
    url = f"http://127.0.0.1:{port}"
    process = start_app(tmp_path, port)
    try:
        wait_for_health(url, process)
        with httpx2.Client(base_url=url, timeout=5) as http:
            for token in ("T-1", "T-2"):
                assert http.post("/tokens", json={"token": token, "context": {}}).status_code == 201
            claim = {"supervisor": "m1", "states": ["work"]}
            assert http.post("/tasks/claim", json=claim).status_code == 200
            assert http.post("/tasks/claim", json=claim).status_code == 204  # beyond the limit
            assert http.post("/tokens/T-1/release", json={}).status_code == 403
        process.send_signal(STOP)
        _, err = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()

    assert process.returncode == 0, err
    assert f"serving on {url}" in err
    assert "stopped" in err
    assert "Traceback" not in err


def test_serve_app_closes_the_plane_when_it_stops(tmp_path: Path) -> None:
    write_app(tmp_path)
    first = free()
    process = start_app(tmp_path, first)
    try:
        wait_for_health(f"http://127.0.0.1:{first}", process)
        process.send_signal(STOP)
        process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()

    port = free()
    again = start_app(tmp_path, port)  # the hold on the database was given up
    try:
        wait_for_health(f"http://127.0.0.1:{port}", again)
    finally:
        again.kill()
        again.communicate()


def test_serve_app_with_db_or_namespace_or_a_graph_file_is_refused(
    tmp_path: Path, sdlc: dict[str, Any]
) -> None:
    graph = write(tmp_path / "sdlc.json", sdlc)
    for extra in (
        ["--db", database(tmp_path)],
        ["--namespace", "other"],
        [str(graph)],
    ):
        result = runner.invoke(app, ["serve", "--app", "app:plane", *extra])

        assert result.exit_code == 1, extra
        assert "--app cannot be combined with" in result.output
        assert "Traceback" not in result.output
        assert len(result.output.strip().splitlines()) == 1
    assert not (tmp_path / "stateous.db").exists()


def test_serve_without_a_graph_file_or_app_is_refused() -> None:
    result = runner.invoke(app, ["serve"])

    assert result.exit_code == 1
    assert "give a GRAPH file or --app module:function" in result.output
    assert "Traceback" not in result.output


def test_serve_app_that_does_not_return_a_controlplane_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "wrongreturn.py").write_text("def plane():\n    return 42\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", list(sys.path))

    result = runner.invoke(app, ["serve", "--app", "wrongreturn:plane", "--listen", "127.0.0.1:0"])

    assert result.exit_code == 1
    assert "plane() must return a ControlPlane or a Serve, not int" in result.output
    assert "Traceback" not in result.output
    assert len(result.output.strip().splitlines()) == 1


def test_serve_app_with_supervise_runs_the_folder(tmp_path: Path) -> None:
    graph = compile_flow(tmp_path, FLOW)
    folder = released_folder(tmp_path, graph)
    document = json.loads(graph.read_text(encoding="utf-8"))
    write_app(tmp_path, document)
    port = free()
    url = f"http://127.0.0.1:{port}"
    log = tmp_path / "serve.log"
    command = [
        "serve", "--app", "app:plane", "--listen", f"127.0.0.1:{port}", "--supervise", str(folder),
    ]  # fmt: skip

    with started(command, log, cwd=tmp_path) as process:
        wait_for(lambda: log.exists() and f"serving on {url}" in text_of(log))
        with Client(url) as client:
            client.start("T-1")
            wait_for(lambda: client.get("T-1")["status"] == "completed")
        interrupt(process)
        assert process.wait(timeout=30) == 0, text_of(log)

    assert "Traceback" not in text_of(log)


def stopped(process: subprocess.Popen[str]) -> str:
    process.send_signal(STOP)
    _, err = process.communicate(timeout=30)
    assert process.returncode == 0, err
    return err


def test_serve_app_with_a_serve_names_the_caller_of_each_request(tmp_path: Path) -> None:
    write_serve_app(tmp_path, "all")
    port = free()
    process = start_app(tmp_path, port, app="serveapp:plane")
    try:
        wait_for_health(f"http://127.0.0.1:{port}", process)
        with httpx2.Client(base_url=f"http://127.0.0.1:{port}", timeout=5) as http:
            assert http.post("/tokens", json={"token": "T-1", "context": {}}).status_code == 201
            claim = {"supervisor": "m1", "states": ["work"]}
            assert http.post("/tasks/claim", json=claim).status_code == 200
            other = http.post("/tokens/T-1/release", json={}, headers={"x-device": "m2"})
            nobody = http.post("/tokens/T-1/release", json={})
            owner = http.post("/tokens/T-1/release", json={}, headers={"x-device": "m1"})
        stopped(process)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()

    assert (other.status_code, nobody.status_code, owner.status_code) == (403, 403, 200)


def test_serve_app_with_a_serve_of_tasks_routes_serves_no_other_route(tmp_path: Path) -> None:
    write_serve_app(tmp_path, "tasks")
    port = free()
    process = start_app(tmp_path, port, app="serveapp:plane")
    try:
        wait_for_health(f"http://127.0.0.1:{port}", process)
        with httpx2.Client(base_url=f"http://127.0.0.1:{port}", timeout=5) as http:
            started_token = http.post("/tokens", json={"token": "T-1", "context": {}})
            claim = http.post("/tasks/claim", json={"supervisor": "m1", "states": ["work"]})
        stopped(process)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()

    assert started_token.status_code in (404, 405)
    assert claim.status_code == 204


def test_serve_app_that_returns_a_wrong_type_names_both_accepted_types(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "wrongtype.py").write_text("def plane():\n    return {}\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", list(sys.path))

    result = runner.invoke(app, ["serve", "--app", "wrongtype:plane", "--listen", "127.0.0.1:0"])

    assert result.exit_code == 1
    assert "must return a ControlPlane or a Serve, not dict" in result.output
