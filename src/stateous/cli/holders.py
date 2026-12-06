"""`stateous holder ...`: release a holder from its tasks, cancel a pending release, and
release every task of a holder, over the control plane's HTTP API (see the docs,
Reference > The commands). The output is ASCII."""

from __future__ import annotations

from typing import Annotated, Any

import typer

from stateous.cli.errors import CommandError, reported
from stateous.cli.tokens import DEFAULT_URL, TokenId, Url, label_pairs, token_line
from stateous.client import Client

holder_app = typer.Typer(
    help="Release holders from their tasks: release, cancel-release, release-all.",
    no_args_is_help=True,
)

Holder = Annotated[
    str, typer.Argument(metavar="HOLDER", help="The holder's id.", show_default=False)
]


@holder_app.command("release")
@reported
def release(
    token: Annotated[
        str | None,
        typer.Option("--token", metavar="ID", help="Release the holder of this token's task."),
    ] = None,
    holder: Annotated[
        str | None,
        typer.Option("--holder", metavar="HOLDER", help="Release every task of this holder."),
    ] = None,
    at: Annotated[
        str | None,
        typer.Option(
            "--at",
            metavar="TIME",
            help="With --token: release at this time, ISO 8601 with a zone. Default: now.",
        ),
    ] = None,
    url: Url = DEFAULT_URL,
) -> None:
    """Release a token's holder (--token, now or --at a time), or all tasks of a holder
    (--holder). Give exactly one of --token and --holder."""
    if (token is None) == (holder is None):
        raise CommandError("give exactly one of --token and --holder")
    with Client(url) as client:
        if token is not None:
            typer.echo(token_line(client.release_holder(token, at)))
            return
        if at is not None:
            raise CommandError("--at is for --token only")
        assert holder is not None
        typer.echo(released_lines(client.release_all(holder)))


@holder_app.command("cancel-release")
@reported
def cancel_release(token: TokenId, url: Url = DEFAULT_URL) -> None:
    """Remove the release that is set for a token. With none set, nothing changes."""
    with Client(url) as client:
        typer.echo(token_line(client.cancel_release(token)))


@holder_app.command("release-all")
@reported
def release_all(
    holder: Holder,
    label: Annotated[
        list[str] | None,
        typer.Option(
            "--label",
            metavar="KEY=VALUE",
            help="Only tokens with this label. Give it once for each.",
        ),
    ] = None,
    url: Url = DEFAULT_URL,
) -> None:
    """Release every task of a holder, at the tokens that have the given labels."""
    labels = label_pairs(label or [])
    with Client(url) as client:
        typer.echo(released_lines(client.release_all(holder, labels)))


def released_lines(answer: dict[str, Any]) -> str:
    """`released: T-1, T-2`, `skipped: none` and `refused: none`, one on each line."""
    names = ("released", "skipped", "refused")
    return "\n".join(f"{name}: {', '.join(answer[name]) or 'none'}" for name in names)
