"""`GET /locks/{name}?key=...`, the token's `locks`, and `Client.lock` (6.2)."""

from collections.abc import Iterator
from typing import Any

import pytest
from starlette.testclient import TestClient

from stateous import Client
from stateous.client import Refused
from stateous.control.api import create_app
from stateous.control.plane import ControlPlane

from ..unit.control.test_locks import document


@pytest.fixture
def sdlc() -> dict[str, Any]:
    """The lanes workflow instead of the sdlc one, for each fixture of the API."""
    return document()


def started(http: TestClient, *tokens: str) -> None:
    for token in tokens:
        body = {"token": token, "context": {"repo": "r"}, "labels": {"sprint": "s1"}}
        assert http.post("/tokens", json=body).status_code in (200, 201)


def test_get_locks_answers_the_holder_and_the_queue(http: TestClient) -> None:
    started(http, "T-1", "T-2")

    answer = http.get("/locks/lane", params={"key": "s1:r"})

    assert answer.status_code == 200
    assert answer.json() == {
        "name": "lane",
        "key": "s1:r",
        "holder_token": "T-1",
        "queue": ["T-2"],
    }
    assert http.get("/tokens/T-2").json()["locks"] == [
        {"name": "lane", "key": "s1:r", "position": 1}
    ]
    assert http.get("/tokens/T-1").json()["locks"] == [
        {"name": "lane", "key": "s1:r", "position": 0}
    ]


def test_an_unknown_lock_or_a_missing_key_is_invalid_argument(http: TestClient) -> None:
    unknown = http.get("/locks/nope", params={"key": "x"})
    assert unknown.status_code == 422
    assert unknown.json()["code"] == "invalid_argument"
    missing = http.get("/locks/lane")
    assert missing.status_code == 422
    assert missing.json()["code"] == "invalid_argument"


def test_a_refused_read_of_a_lock_is_403() -> None:
    with (
        ControlPlane(
            document(), database="sqlite://", migrate=True, authorize=lambda _c, _a, _l: False
        ) as plane,
        TestClient(create_app(plane)) as http,
    ):
        assert http.get("/locks/lane", params={"key": "s1:r"}).status_code == 403


@pytest.fixture
def client(served: str) -> Iterator[Client]:
    with Client(served) as opened:
        yield opened


def test_client_lock_calls_the_route(client: Client) -> None:
    client.start("T-1", {"repo": "r"}, labels={"sprint": "s1"})

    assert client.lock("lane", "s1:r") == {
        "name": "lane",
        "key": "s1:r",
        "holder_token": "T-1",
        "queue": [],
    }
    with pytest.raises(Refused) as refused:
        client.lock("nope", "x")
    assert refused.value.code == "invalid_argument"
