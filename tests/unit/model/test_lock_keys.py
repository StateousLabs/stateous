"""Lock keys: a template of `{labels.<key>}`, `{ctx.<field>}` and literal text (6.1)."""

import pytest

from stateous.model.lock_keys import MAX_LOCK_KEY, LockKeyError, parse_key, render_key


def test_lock_keys_render_labels_and_context_and_refuse_a_missing_one() -> None:
    parts = parse_key("{labels.sprint}:{ctx.repo}")

    assert parts == (("labels", "sprint"), ("text", ":"), ("ctx", "repo"))
    assert render_key(parts, {"sprint": "s1"}, {"repo": "acme/api"}) == "s1:acme/api"
    with pytest.raises(LockKeyError, match="label 'sprint'"):
        render_key(parts, {}, {"repo": "acme/api"})
    with pytest.raises(LockKeyError, match=r"ctx\.repo"):
        render_key(parts, {"sprint": "s1"}, {})


def test_a_literal_key_is_one_lock_for_every_token() -> None:
    assert render_key(parse_key("deploys"), {}, {}) == "deploys"


def test_a_label_key_with_dots_and_dashes_is_one_label() -> None:
    assert parse_key("{labels.team.web-1}") == (("labels", "team.web-1"),)


@pytest.mark.parametrize(
    "template",
    ["", "{labels.}", "{ctx.}", "{repo}", "{ctx.repo", "ctx.repo}", "{labels.Sprint}", "{ctx.1x}"],
)
def test_a_template_that_is_not_a_key_is_refused(template: str) -> None:
    with pytest.raises(ValueError):
        parse_key(template)


def test_a_rendered_key_is_1_to_256_characters() -> None:
    parts = parse_key("{ctx.repo}")

    assert render_key(parts, {}, {"repo": "r" * MAX_LOCK_KEY}) == "r" * MAX_LOCK_KEY
    with pytest.raises(LockKeyError, match="257 characters"):
        render_key(parts, {}, {"repo": "r" * (MAX_LOCK_KEY + 1)})
    with pytest.raises(LockKeyError, match="empty"):
        render_key(parts, {}, {"repo": ""})


def test_a_context_value_that_is_not_text_is_refused() -> None:
    with pytest.raises(LockKeyError, match="not a string"):
        render_key(parse_key("{ctx.repo}"), {}, {"repo": 3})
