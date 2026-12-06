"""`stateous serve`: the control plane. It runs the HTTP API and the clock over one
database (see the docs, Reference > The commands).

`prepare_serve` does each check before the server starts, and binds the port. Each
refusal is a `ServeRefused` with one plain sentence. The app in `Serving.config`
runs the clock in its ASGI lifespan: about once a second the clock renews the hold
on the database and calls `engine.tick()`. `GracefulServer` stops gracefully on
Ctrl-C, SIGTERM or Ctrl-Break (Windows): requests in progress finish, and the
command exits 0. A second signal stops it at once. When another control plane takes
the database, the clock calls the callback of `Serving.on_lost`: `serve` then stops,
and exits 1."""

from __future__ import annotations

import asyncio
import errno
import importlib
import inspect
import ipaddress
import logging
import re
import socket
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import Any

import typer
import uvicorn
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from starlette.types import ASGIApp, Receive, Scope, Send

from stateous.control.api import Serve, create_app, refusal
from stateous.control.clock import LOST, Clock
from stateous.control.errors import GraphConflict
from stateous.control.graph import Graph
from stateous.control.plane import ControlPlane
from stateous.control.store import DatabaseHeld, ForeignDatabase
from stateous.control.waiting import WaitingClaims
from stateous.model.graph_file import GraphFileError, load_graph

log = logging.getLogger("stateous.serve")

LOCAL_HOSTS = ("127.0.0.1", "::1", "localhost")
"""The hosts that only this computer reaches: no warning."""

SHUTDOWN_WITHIN = 5
"""Seconds a graceful stop waits for the requests in progress."""

_IN_USE: frozenset[int] = frozenset(
    {errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", errno.EADDRINUSE)}
)
"""The error numbers of "the address is in use", on POSIX and on Windows."""

_NEAR = {"0.0.0.0": "127.0.0.1", "::": "::1"}
"""For a host that means "every address": the address that this computer uses."""


class ServeRefused(Exception):
    """`serve` cannot start. The message is one plain sentence."""


# ── where to listen ─────────────────────────────────────────────────────


def host_and_port(listen: str) -> tuple[str, int]:
    """`--listen` as the host to bind (an IPv6 address without its brackets;
    127.0.0.1 when empty) and the port, from 0 to 65535. Port 0: the operating
    system picks a free port."""
    host, _, port = listen.rpartition(":")
    usage = (
        f"--listen {listen!r} is not HOST:PORT with a port from 0 to 65535; "
        "write, for example, 127.0.0.1:8080 or [::1]:8080"
    )
    if re.fullmatch(r"[0-9]{1,5}", port) is None or not 0 <= int(port) <= 65535:
        raise ServeRefused(usage)
    if host.startswith("[") and host.endswith("]"):
        try:
            return str(ipaddress.IPv6Address(host[1:-1])), int(port)
        except ValueError:
            raise ServeRefused(usage) from None
    if any(bracket in host for bracket in ":[]"):
        raise ServeRefused(usage)
    return host or "127.0.0.1", int(port)


def listen_warning(host: str) -> str | None:
    """One warning line when other computers can reach the API; else None."""
    if host in LOCAL_HOSTS:
        return None
    return (
        f"warning: other computers can reach {host}, and the API has no authentication; "
        "put a proxy or a VPN in front of it"
    )


def bound(host: str, port: int) -> socket.socket:
    """A socket that listens on `host:port`, bound now, before the database is opened.
    `OSError` if it cannot be bound. It never shares the port: on Windows a second
    socket could otherwise bind it too. `::` also takes IPv4 where the system can."""
    try:
        family = socket.AF_INET6 if ipaddress.ip_address(host).version == 6 else socket.AF_INET
    except ValueError:
        family = socket.AF_INET  # a name: uvicorn would bind it as IPv4 too
    dualstack = host == "::" and socket.has_dualstack_ipv6()
    return socket.create_server((host, port), family=family, dualstack_ipv6=dualstack)


# ── the clock ───────────────────────────────────────────────────────────


class ClockedApp:
    """The API as `serve` runs it. Its ASGI lifespan runs the clock while the server
    serves: the clock starts when the server starts, and the server's stop waits for
    the tick in progress. After a lost hold, each request gets 503, `LOST` and the
    code `not_serving`."""

    def __init__(self, api: ASGIApp, clock: Clock) -> None:
        self.api = api
        self.clock = clock

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._lifespan(receive, send)
        elif self.clock.lost and scope["type"] == "http":
            await refusal(503, LOST, "not_serving")(scope, receive, send)
        else:
            await self.api(scope, receive, send)

    async def _lifespan(self, receive: Receive, send: Send) -> None:
        ticking: asyncio.Task[None] | None = None
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                ticking = asyncio.create_task(self.clock.run())
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                self.clock.stop()
                if ticking is not None:
                    await ticking
                await send({"type": "lifespan.shutdown.complete"})
                return


# ── ready to serve ──────────────────────────────────────────────────────


@dataclass
class Serving:
    """A control plane that is ready to serve: its port is bound, and its database is
    held. `config` is uvicorn's configuration; its app runs the clock while it serves.
    `url` is where a client on this computer reaches it (with port 0: the port that
    the listener got). `clock` is the clock that the app runs; `clock.lost` is True
    after another control plane took the database."""

    config: uvicorn.Config
    listener: socket.socket
    url: str
    plane: ControlPlane
    clock: Clock
    waiting: WaitingClaims

    def on_lost(self, callback: Callable[[], None]) -> None:
        """Call `callback()` once when another control plane takes the database. The
        clock calls it on the server's event loop, after it logs the line of the lost
        hold, so it must not block: it stops the server (`server.should_exit = True`)
        and what runs beside it. Until the server stops, each request gets 503. Call
        `on_lost` before the server runs; a second call replaces the callback."""
        self.clock.on_lost = callback

    def close(self) -> None:
        """Close the listener and the control plane. Closing the control plane gives up
        the hold. A second call does nothing more."""
        self.listener.close()
        self.plane.close()


def prepare_serve(graph: Path, db: str, listen: str, *, namespace: str | None = None) -> Serving:
    """Do each check before the server starts, in this order: `--listen`, the graph
    file, the port, the database and its hold, the structure on record. Each refusal
    is a `ServeRefused` with one sentence, and leaves no port and no database open.
    Then print the warning line for a wide `--listen`."""
    host, port = host_and_port(listen)
    document = _load(graph)
    listener = _listen(host, port)
    try:
        plane = _open(document, db, namespace)
    except BaseException:
        listener.close()
        raise
    return _serving(plane, listener, host)


def prepare_serve_app(app: str, listen: str) -> Serving:
    """As `prepare_serve`, for `--app module:function`: `--listen`, the reference, the
    port, then the call of the function, which returns the `ControlPlane` or a `Serve` (it sets the
    database, the namespace and the options). The module is imported with the working
    directory first on `sys.path`. Each refusal is a `ServeRefused` with one sentence,
    and leaves no port and no database open. `serve` closes the plane when it stops."""
    host, port = host_and_port(listen)
    module, function = _reference(app)
    listener = _listen(host, port)
    try:
        serve = _call(app, module, function)
    except BaseException:
        listener.close()
        raise
    return _serving(serve.plane, listener, host, serve)


def _serving(
    plane: ControlPlane, listener: socket.socket, host: str, serve: Serve | None = None
) -> Serving:
    """The `Serving` of an open plane and a bound listener. A failure closes both."""
    try:
        if (warning := listen_warning(host)) is not None:
            typer.echo(warning, err=True)
        waiting = WaitingClaims()
        serve = serve or Serve(plane)
        api = create_app(plane, waiting=waiting, caller=serve.caller, routes=serve.routes)
        app = ClockedApp(api, plane.clock)
        config = uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=SHUTDOWN_WITHIN)
        url = _url(host, listener)
    except BaseException:
        plane.close()
        listener.close()
        raise
    return Serving(
        config=config,
        listener=listener,
        url=url,
        plane=plane,
        clock=plane.clock,
        waiting=waiting,
    )


def _reference(app: str) -> tuple[str, str]:
    """`module:function` as its two parts, or a `ServeRefused`."""
    module, colon, function = app.partition(":")
    usage = f"--app {app!r} is not module:function; write, for example, --app app:plane"
    if not colon or not module or not function:
        raise ServeRefused(usage)
    if not all(part.isidentifier() for part in module.split(".")) or not all(
        part.isidentifier() for part in function.split(".")
    ):
        raise ServeRefused(usage)
    return module, function


def _call(app: str, module: str, function: str) -> Serve:
    """Import the module, call the function and check that it returns a `ControlPlane`
    or a `Serve`."""
    cwd = str(Path.cwd())
    if not sys.path or sys.path[0] != cwd:
        sys.path.insert(0, cwd)
    try:
        imported = importlib.import_module(module)
    except ModuleNotFoundError as error:
        if error.name is not None and (module == error.name or module.startswith(error.name + ".")):
            raise ServeRefused(
                f"--app {app}: cannot find the module {module!r} in {cwd}; "
                "cd into its folder or fix the name"
            ) from None
        raise ServeRefused(f"--app {app}: importing {module!r} failed: {one_line(error)}") from None
    except BaseException as error:  # user code: SystemExit too
        if isinstance(error, KeyboardInterrupt):
            raise
        raise ServeRefused(
            f"--app {app}: importing {module!r} failed: {type(error).__name__}: {one_line(error)}"
        ) from None
    target: object = imported
    for name in function.split("."):
        try:
            target = getattr(target, name)
        except AttributeError:
            raise ServeRefused(f"--app {app}: the module {module!r} has no {function!r}") from None
    if not callable(target):
        raise ServeRefused(f"--app {app}: {function!r} is not a function")
    try:
        plane: object = target()
    except BaseException as error:  # user code: SystemExit too
        if isinstance(error, KeyboardInterrupt):
            raise
        raise ServeRefused(
            f"--app {app}: {function}() failed: {type(error).__name__}: {one_line(error)}"
        ) from None
    if isinstance(plane, ControlPlane):
        return Serve(plane)
    if isinstance(plane, Serve):
        return plane
    if inspect.iscoroutine(plane):
        plane.close()
    raise ServeRefused(
        f"--app {app}: {function}() must return a ControlPlane or a Serve, "
        f"not {type(plane).__name__}"
    )


class GracefulServer(uvicorn.Server):
    """Uvicorn's server. A first signal stops it gracefully, and a second stops it at
    once. It does not raise the signal again after it stops, so `serve` exits 0.

    `on_exit` is called when the server begins to stop, by a signal or by code: it wakes
    the claims that wait, so the stop does not wait for them."""

    on_exit: Callable[[], None] | None = None

    @property
    def should_exit(self) -> bool:  # pyright: ignore[reportIncompatibleVariableOverride]
        return bool(self.__dict__.get("_should_exit", False))

    @should_exit.setter
    def should_exit(self, value: bool) -> None:
        self.__dict__["_should_exit"] = value
        if value and self.on_exit is not None:
            self.on_exit()

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        if self.should_exit:
            self.force_exit = True
        else:
            self.should_exit = True


def configure_logging() -> None:
    """Set up logging for `serve`. The `stateous` logger stays at INFO: the
    supervisor reads these lines. Each line goes to stderr, one line each."""
    if not logging.getLogger().handlers:
        logging.basicConfig(format="%(asctime)s %(name)s: %(message)s")
    logging.getLogger("stateous").setLevel(logging.INFO)


def _load(path: Path) -> dict[str, Any]:
    """The graph document in the file at `path`. A file that `load_graph` accepts but
    that `Graph` cannot read is also not a graph file."""
    try:
        document = load_graph(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ServeRefused(
            f"cannot read the graph file {path}: {error.strerror or error}"
        ) from None
    except (GraphFileError, UnicodeDecodeError) as error:
        raise ServeRefused(f"{path} is not a graph file: {one_line(error)}") from None
    try:
        Graph(document)
    except Exception as error:
        raise ServeRefused(f"{path} is not a graph file: {one_line(error)}") from None
    return document


def _listen(host: str, port: int) -> socket.socket:
    try:
        return bound(host, port)
    except OSError as error:
        if error.errno in _IN_USE:
            raise ServeRefused(
                f"cannot listen on {host}:{port}: another program already uses that port; "
                "stop it, or choose another port with --listen"
            ) from None
        raise ServeRefused(f"cannot listen on {host}:{port}: {error.strerror or error}") from None


def _open(document: dict[str, Any], db: str, namespace: str | None = None) -> ControlPlane:
    """The control plane, with its hold on the database, its tables migrated and its
    graph on record."""
    try:
        return ControlPlane(document, database=db, namespace=namespace, migrate=True)
    except DatabaseHeld as error:
        raise ServeRefused(one_line(error)) from None
    except ForeignDatabase as error:
        raise ServeRefused(f"cannot use the database {shown_db(db)}: {one_line(error)}") from None
    except (GraphConflict, ValueError) as error:  # ValueError: a namespace it refuses
        raise ServeRefused(one_line(error)) from None
    except Exception as error:  # a driver, a connection or a migration: one sentence
        raise ServeRefused(f"cannot open the database {shown_db(db)}: {one_line(error)}") from None


def _url(host: str, listener: socket.socket) -> str:
    """Where a client on this computer reaches the listener."""
    port = int(listener.getsockname()[1])
    near = _NEAR.get(host, host)
    shown = f"[{near}]" if ":" in near else near
    return f"http://{shown}:{port}"


def shown_db(db: str) -> str:
    """The database URL as a message shows it: without its password."""
    try:
        return make_url(db).render_as_string(hide_password=True)
    except ArgumentError:
        return db


def one_line(error: BaseException) -> str:
    return " ".join(str(error).split()) or type(error).__name__
