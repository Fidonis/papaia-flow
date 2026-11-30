"""Shared rules of the answer to the caller of a webhook (ADR 0121)."""

from __future__ import annotations

import pytest

from papaia_flow_contract_core import answer


def test_an_answer_is_built_and_rendered_with_fixed_safety_headers() -> None:
    got = answer.build(
        {"status": 201, "body": {"ticket": "T-1"}, "headers": {"content-language": "de"}}
    )
    assert (got.status, got.media_type) == (201, "application/json")
    assert got.body == b'{"ticket":"T-1"}'
    headers = answer.response_headers(got)
    assert headers["content-type"] == "application/json; charset=utf-8"
    assert headers["cache-control"] == "no-store"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["content-language"] == "de"
    assert got.digest.startswith("sha256:")
    assert answer.from_wire(answer.to_wire(got)) == got


def test_plain_text_and_no_content() -> None:
    text = answer.build({"status": 200, "media_type": "text/plain", "body": "Danke, T-1"})
    assert text.body == b"Danke, T-1"
    assert answer.response_headers(text)["content-type"] == "text/plain; charset=utf-8"
    empty = answer.build({"status": 204})
    assert empty.body == b""
    assert answer.build({}).status == 200  # noqa: PLR2004


@pytest.mark.parametrize(
    ("spec", "reason"),
    [
        ({"status": 500}, "status"),
        ({"status": "200"}, "status"),
        ({"status": True}, "status"),
        ({"media_type": "text/html", "body": "<b>"}, "media_type"),
        ({"media_type": "text/plain", "body": {"a": 1}}, "body"),
        ({"status": 204, "body": {"a": 1}}, "body"),
        ({"headers": {"set-cookie": "a=b"}}, "headers"),
        ({"headers": {"location": "https://elsewhere.example"}}, "headers"),
        ({"headers": {"etag": "a\r\nset-cookie: b"}}, "headers"),
        ({"headers": {"etag": "x" * 201}}, "headers"),
        ({"headers": {"etag": 5}}, "headers"),
        ({"headers": "etag"}, "headers"),
        ({"body": "x" * (answer.BODY_MAX_BYTES + 1)}, "too_large"),
        ({"body": float("nan")}, "body"),
        ("no answer", "answer"),
    ],
)
def test_what_is_not_allowed_is_refused(spec: object, reason: str) -> None:
    with pytest.raises(answer.AnswerError) as caught:
        answer.build(spec)
    assert caught.value.reason == reason


def test_policy_from_the_subscription() -> None:
    assert answer.policy({"path": "x"}) is None
    ack = answer.policy({"answer": {"mode": "ack"}})
    assert ack is not None
    assert (ack.mode, ack.timeout_s, ack.data_class) == ("ack", 10, "public")
    assert ack.fallback == answer.build(answer.DEFAULT_FALLBACK)
    assert ack.fallback.status == 202  # noqa: PLR2004
    step = answer.policy(
        {
            "answer": {
                "mode": "step",
                "timeout_s": 25,
                "data_class": "internal",
                "fallback": {"status": 200, "media_type": "text/plain", "body": "später"},
            }
        }
    )
    assert step is not None
    assert (step.mode, step.timeout_s, step.data_class) == ("step", 25, "internal")
    assert step.fallback.body == "später".encode()
    # A broken declaration is no policy: the caller gets today's 202.
    for broken in (
        {"mode": "now"},
        {"mode": "step", "timeout_s": 99},
        {"mode": "step", "data_class": "personal"},
        {"mode": "step", "fallback": {"status": 302}},
        "step",
    ):
        with pytest.raises(answer.AnswerError):
            answer.policy({"answer": broken})


def test_the_ceiling_bounds_the_wait() -> None:
    step = answer.policy({"answer": {"mode": "step", "timeout_s": 25}})
    assert step is not None
    assert step.wait_s(ceiling_s=10) == 10  # noqa: PLR2004
    assert step.wait_s(ceiling_s=30) == 25  # noqa: PLR2004
    assert answer.ceiling({}) == answer.TIMEOUT_DEFAULT_CEILING_S
    assert answer.ceiling({"FLOW_ANSWER_TIMEOUT_MAX_S": "30"}) == 30  # noqa: PLR2004
    assert answer.ceiling({"FLOW_ANSWER_TIMEOUT_MAX_S": "99"}) == answer.TIMEOUT_MAX_S
    assert answer.ceiling({"FLOW_ANSWER_TIMEOUT_MAX_S": "x"}) == answer.TIMEOUT_DEFAULT_CEILING_S
    kritis = {"FLOW_SECURITY_PROFILE": "kritis", "FLOW_ANSWER_TIMEOUT_MAX_S": "30"}
    assert answer.ceiling(kritis) == answer.TIMEOUT_DEFAULT_CEILING_S
