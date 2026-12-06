"""Lock keys: the template of `flow.lock(name, key)`, and the key it gives a token.

A template is literal text with `{labels.<key>}` and `{ctx.<field>}` parts, such as
`{labels.sprint}:{ctx.repo}`. A token's key is rendered when it enters a state that
holds the lock, from its labels and its context (see the docs, Concepts > Locks).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Literal

KeyPart = tuple[Literal["text", "labels", "ctx"], str]
"""One part of a template: literal text, a label's key, or a context field."""

MAX_LOCK_KEY = 256
"""The most characters of a rendered lock key."""

LABEL_KEY = r"[a-z][a-z0-9_.-]{0,63}"
"""A label's key, as the control plane checks it."""

CONTEXT_FIELD = r"[A-Za-z_][A-Za-z0-9_]*"
"""A context field that a template names."""

_PART = re.compile(r"\{([^{}]*)\}")


class LockKeyError(ValueError):
    """A token's lock key cannot be rendered: a label or a field is missing, or the
    key is not 1 to `MAX_LOCK_KEY` characters."""


def parse_key(template: str) -> tuple[KeyPart, ...]:
    """The parts of `template`, in order. `ValueError` names what is wrong: an empty
    template, a stray brace, or a part that is not `{labels.<key>}` or `{ctx.<field>}`."""
    if not template:
        raise ValueError("a lock key template is not empty")
    parts: list[KeyPart] = []
    at = 0
    for found in _PART.finditer(template):
        _text(template[at : found.start()], parts)
        parts.append(_named(found.group(1)))
        at = found.end()
    _text(template[at:], parts)
    return tuple(parts)


def _text(text: str, parts: list[KeyPart]) -> None:
    if "{" in text or "}" in text:
        raise ValueError(
            "a lock key template has a brace that opens or closes no part; parts are "
            "{labels.<key>} and {ctx.<field>}"
        )
    if text:
        parts.append(("text", text))


def _named(inside: str) -> KeyPart:
    source, dot, name = inside.partition(".")
    if dot and source == "labels" and re.fullmatch(LABEL_KEY, name):
        return ("labels", name)
    if dot and source == "ctx" and re.fullmatch(CONTEXT_FIELD, name):
        return ("ctx", name)
    raise ValueError(
        f"the part {{{inside}}} is not {{labels.<key>}} (a label key such as 'sprint') "
        "or {ctx.<field>} (a context field such as 'repo')"
    )


def render_key(
    parts: tuple[KeyPart, ...], labels: Mapping[str, str], context: Mapping[str, Any]
) -> str:
    """The key of a token with `labels` and `context`. `LockKeyError` when a label or a
    context field is missing, a field is not text, or the key is not 1 to
    `MAX_LOCK_KEY` characters."""
    rendered: list[str] = []
    for source, name in parts:
        if source == "text":
            rendered.append(name)
        elif source == "labels":
            if name not in labels:
                raise LockKeyError(f"the key names the label {name!r}, which the token lacks")
            rendered.append(labels[name])
        else:
            if name not in context:
                raise LockKeyError(f"the key names ctx.{name}, which the context lacks")
            value = context[name]
            if not isinstance(value, str):
                raise LockKeyError(f"the key names ctx.{name}, which is not a string")
            rendered.append(value)
    key = "".join(rendered)
    if not key:
        raise LockKeyError("the key is empty; a lock key is 1 to 256 characters")
    if len(key) > MAX_LOCK_KEY:
        raise LockKeyError(
            f"the key is {len(key)} characters; a lock key is 1 to {MAX_LOCK_KEY} characters"
        )
    return key
