"""`stateous holder ...` against a real control plane."""

import copy
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from stateous.cli.main import app
from stateous.client import Client
from stateous.control.plane import ControlPlane

runner = CliRunner()


@pytest.fixture
def sdlc(sdlc: dict[str, Any]) -> dict[str, Any]:
    """The sdlc graph, where `coding` takes `holder_lost` back to itself."""
    document = copy.deepcopy(sdlc)
    document["transitions"].append({"from": "coding", "to": "coding", "on": "holder_lost"})
    return document


def run(*args: str) -> Result:
    return runner.invoke(app, list(args))


def ok(*args: str) -> str:
    result = run(*args)
    assert result.exit_code == 0, result.output
    return result.stdout


def start(served: str, token: str, *labels: str) -> None:
    flags = [part for label in labels for part in ("--label", label)]
    ok("token", "start", token, '{"repo": "acme/api"}', *flags, "--url", served)


def kinds(served: str, token: str) -> list[str]:
    with Client(served) as client:
        return [str(entry["kind"]) for entry in client.history(token)]


def one_hour_from_now() -> str:
    return (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_holder_release_a_token_now(served: str, engine: ControlPlane) -> None:
    start(served, "T-1")
    engine.claim("h1", ["coding"])

    said = ok("holder", "release", "--token", "T-1", "--url", served)

    assert said == "T-1: coding (visit 2), active\n"
    assert "holder_lost" in " ".join(
        str(entry.data.get("event")) for entry in engine.history("T-1")
    )


def test_holder_release_a_token_at_a_time(served: str, engine: ControlPlane) -> None:
    start(served, "T-1")
    engine.claim("h1", ["coding"])

    ok("holder", "release", "--token", "T-1", "--at", one_hour_from_now(), "--url", served)

    assert "release_set" in kinds(served, "T-1")
    assert engine.get("T-1").visit == 1


def test_holder_release_a_holder_releases_all(served: str, engine: ControlPlane) -> None:
    start(served, "T-1")
    engine.claim("h1", ["coding"])

    said = ok("holder", "release", "--holder", "h1", "--url", served)

    assert said == "released: T-1\nskipped: none\nrefused: none\n"
    assert engine.get("T-1").visit == 2


def test_holder_release_needs_exactly_one_of_token_and_holder(
    served: str, engine: ControlPlane
) -> None:
    start(served, "T-1")
    engine.claim("h1", ["coding"])

    for given in ([], ["--token", "T-1", "--holder", "h1"]):
        result = run("holder", "release", *given, "--url", served)

        assert result.exit_code == 1
        assert "error: give exactly one of --token and --holder" in result.output
    assert engine.get("T-1").visit == 1


def test_holder_release_at_with_a_holder_is_refused(served: str, engine: ControlPlane) -> None:
    start(served, "T-1")
    engine.claim("h1", ["coding"])

    given = ["--holder", "h1", "--at", one_hour_from_now()]
    result = run("holder", "release", *given, "--url", served)

    assert result.exit_code == 1
    assert "error: --at is for --token only" in result.output
    assert engine.get("T-1").visit == 1


def test_holder_release_an_unknown_token_fails_and_releases_no_holder(
    served: str, engine: ControlPlane
) -> None:
    start(served, "T-1")
    engine.claim("h1", ["coding"])

    result = run("holder", "release", "--token", "h1", "--url", served)

    assert result.exit_code == 1
    assert result.output.startswith("error: ")
    assert engine.get("T-1").visit == 1
    assert "holder_lost" not in kinds(served, "T-1")


def test_holder_cancel_release(served: str, engine: ControlPlane) -> None:
    start(served, "T-1")
    engine.claim("h1", ["coding"])
    ok("holder", "release", "--token", "T-1", "--at", one_hour_from_now(), "--url", served)

    said = ok("holder", "cancel-release", "T-1", "--url", served)

    assert said == "T-1: coding, active\n"
    assert "release_cancelled" in kinds(served, "T-1")


def test_holder_release_all_with_labels_prints_released_skipped_and_refused(
    served: str, engine: ControlPlane
) -> None:
    start(served, "T-1", "team=a")
    start(served, "T-2", "team=b")
    engine.claim("h1", ["coding"])
    engine.claim("h1", ["coding"])

    said = ok("holder", "release-all", "h1", "--label", "team=a", "--url", served)

    assert said == "released: T-1\nskipped: none\nrefused: none\n"
    assert engine.get("T-1").visit == 2
    assert engine.get("T-2").visit == 1
    bad = run("holder", "release-all", "h1", "--label", "team", "--url", served)
    assert bad.exit_code == 1
