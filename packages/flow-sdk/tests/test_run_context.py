"""The context of the run for a provider that declares it (ADR 0230): the
declaration, the check before an action runs, the typed view, and the answers
kept for a repeated idempotency key."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

import httpx
import pytest

from papaia_flow_contract_core import spec
from papaia_flow_sdk import ActionFailure, RunContext, run_context
from papaia_flow_sdk.conformance import Report, Target, run_suite
from papaia_flow_sdk.provider import Call, Provider

ANNA = "5f0c1e2a-1111-4222-8333-944455556666"
BLOCK: dict[str, Any] = {
    "workflow": "inbox-reply",
    "version": "sha256:" + "a" * 64,
    "identity": {"kind": "person", "subject": ANNA},
    "run": 12,
    "first_run": 9,
    "event": {
        "origin": "provider:desk",
        "provider": "desk",
        "type": "x.desk.message.v1",
        "subscription": "inbox-reply.incoming",
        "id": "m-1",
    },
    "test": False,
}
TEST_BLOCK = {
    "workflow": "inbox-reply",
    "version": "sha256:" + "b" * 64,
    "identity": {"kind": "person", "subject": ANNA},
    "test": True,
}


@dataclass
class Text:
    value: str


def _provider(seen: list[RunContext], *, declares: bool = True) -> Provider:
    provider = Provider("desk", vendor="example", run_context=declares)

    @provider.action(effect="read", retry="safe")
    async def echo(data: Text, call: Call) -> Text:
        seen.append(run_context(call))
        return Text(f"{data.value} {len(seen)}")

    return provider


def _call(key: str, block: Any = None, **extra: Any) -> dict[str, Any]:
    return {
        "idempotency_key": key,
        "execution_id": f"e-{key}",
        "deadline": "2999-01-01T00:00:00+00:00",
        "input": {"value": "x"},
        **({} if block is None else {"run_context": block}),
        **extra,
    }


def _answers(provider: Provider, *calls: dict[str, Any]) -> list[dict[str, Any]]:
    async def go() -> list[dict[str, Any]]:
        transport = httpx.ASGITransport(app=provider.app())
        async with httpx.AsyncClient(transport=transport, base_url="http://p") as http:
            return [
                (
                    await http.post(
                        "/v1/actions/echo",
                        json=call,
                        headers={"Idempotency-Key": call["idempotency_key"]},
                    )
                ).json()
                for call in calls
            ]

    return asyncio.run(go())


def test_the_declaration_is_in_the_manifest_only_when_asked_for() -> None:
    assert _provider([]).manifest()["spec"]["run_context"] is True
    assert "run_context" not in _provider([], declares=False).manifest()["spec"]


def test_the_block_of_the_contract() -> None:
    assert spec.run_context_valid(BLOCK)
    assert spec.run_context_valid({k: v for k, v in BLOCK.items() if k != "event"})
    assert spec.run_context_valid(TEST_BLOCK)
    broken: list[Any] = [None, {}, "x"]
    broken += [{k: v for k, v in BLOCK.items() if k != gone} for gone in BLOCK if gone != "event"]
    broken += [{**BLOCK, "more": 1}]
    event = BLOCK["event"]
    broken += [{**BLOCK, "event": {k: v for k, v in event.items() if k != gone}} for gone in event]
    broken += [{**BLOCK, "identity": {"kind": "service", "subject": ""}}]
    # A test run has no run, no chain and no event.
    broken += [{**TEST_BLOCK, k: BLOCK[k]} for k in ("run", "first_run", "event")]
    assert [b for b in broken if spec.run_context_valid(b)] == []


def test_an_action_reads_the_run_as_values() -> None:
    seen: list[RunContext] = []
    answers = _answers(_provider(seen), _call("a", BLOCK), _call("b", TEST_BLOCK))
    assert [a["status"] for a in answers] == ["succeeded", "succeeded"]
    run, test = seen
    assert (run.workflow, run.run, run.first_run, run.test) == ("inbox-reply", 12, 9, False)
    assert (run.identity.kind, run.identity.subject) == ("person", ANNA)
    assert run.event is not None
    assert run.event.origin == "provider:desk"
    assert (run.event.provider, run.event.type) == ("desk", "x.desk.message.v1")
    assert (run.event.subscription, run.event.id) == ("inbox-reply.incoming", "m-1")
    assert (test.test, test.run, test.first_run, test.event) == (True, None, None, None)
    # The subject is not in what a log line would show of the object.
    assert ANNA not in repr(run)


def test_a_call_without_a_valid_block_never_reaches_the_action(
    caplog: pytest.LogCaptureFixture,
) -> None:
    seen: list[RunContext] = []
    in_input = _call("c", input={"value": "x", "run_context": BLOCK})
    with caplog.at_level(logging.WARNING, logger="flow.provider"):
        answers = _answers(
            _provider(seen), _call("a"), _call("b", {**BLOCK, "test": "no"}), in_input
        )
    for answer in answers:
        assert answer["error"] == {"class": "auth", "message": "run_context_missing"}
    assert seen == []
    assert [r.getMessage() for r in caplog.records] == [
        "call refused: action=echo class=auth reason=run_context_missing"
    ] * 3
    assert ANNA not in caplog.text


def test_a_provider_that_does_not_declare_it_never_sees_one() -> None:
    provider = Provider("desk", vendor="example")

    @provider.action(effect="read", retry="safe")
    async def echo(data: Text, call: Call) -> Text:
        with pytest.raises(LookupError):
            run_context(call)
        return Text(str("run_context" in call))

    (plain, sent) = _answers(provider, _call("a"), _call("b", BLOCK))
    assert plain["output"] == sent["output"] == {"value": "False"}


def test_a_kept_answer_is_given_to_the_chain_and_to_the_identity_that_got_it() -> None:
    """The key of a step may be chosen by the author: another workflow that
    names the same one must not get the answer of this one from memory. A run
    of the same chain gets it, whoever continues it: the effect happened."""
    seen: list[RunContext] = []
    ben = {"kind": "person", "subject": "6a1d2f3b-2222-4333-8444-a55566667777"}
    blocks = [
        BLOCK,
        {**BLOCK, "workflow": "other"},
        {**BLOCK, "workflow": "other", "identity": ben, "run": 14},  # chain of ``other``
        {**BLOCK, "identity": ben, "run": 13},  # continued by another person
        {**BLOCK, "run": 20, "first_run": 20},  # another run of the same person
        {**BLOCK, "identity": ben, "run": 21, "first_run": 21},  # a run of someone else
        BLOCK,
    ]
    answers = _answers(
        _provider(seen),
        *(_call("same", block, execution_id=f"e-{n}") for n, block in enumerate(blocks)),
    )
    values = [a["output"]["value"] for a in answers]
    assert values == ["x 1", "x 2", "x 2", "x 1", "x 1", "x 3", "x 1"]


def test_an_attempt_that_sent_nothing_is_kept_for_neither_the_chain_nor_the_identity() -> None:
    provider = Provider("desk", vendor="example", run_context=True)
    seen: list[RunContext] = []

    @provider.action(effect="send", retry="idempotent")
    async def echo(data: Text, call: Call) -> Text:
        seen.append(run_context(call))
        if len(seen) == 1:
            raise ActionFailure("retryable", nothing_sent=True)
        return data

    ben = {"kind": "person", "subject": "6a1d2f3b-2222-4333-8444-a55566667777"}
    continued = {**BLOCK, "run": 13, "identity": ben}
    blocks = (BLOCK, continued, BLOCK)
    answers = _answers(
        provider,
        *(_call("same", block, execution_id=f"e-{n}") for n, block in enumerate(blocks)),
    )
    # The second attempt runs again and is kept; the chain then finds it.
    assert [a["status"] for a in answers] == ["failed", "succeeded", "succeeded"]
    assert len(seen) == 2


# -- conformance ----------------------------------------------------------------------------


def _suite(provider: Provider, **values: Any) -> Report:
    async def go() -> Report:
        transport = httpx.ASGITransport(app=provider.app())
        async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
            target = Target(
                action="echo", input={"value": "v-{n}"}, invalid_input={"value": 5}, **values
            )
            return await run_suite(http, target, ["core"])

    return asyncio.run(go())


def test_the_suite_checks_a_declaring_provider_and_leaves_others_alone() -> None:
    declared = _suite(_provider([]))
    assert declared.passed, [r for r in declared.results if not r.passed]
    names = {r.name for r in declared.results}
    assert {"run_context_required", "run_context_accepted"} <= names

    plain = Provider("plain", vendor="example")

    @plain.action(effect="read", retry="safe")
    async def echo(data: Text, call: Call) -> Text:
        return data

    report = _suite(plain)
    assert report.passed
    assert not {r.name for r in report.results} & {"run_context_required", "run_context_accepted"}


def test_the_suite_sends_the_values_a_provider_knows() -> None:
    provider = Provider("desk", vendor="example", run_context=True)

    @provider.action(effect="read", retry="safe")
    async def echo(data: Text, call: Call) -> Text:
        event = run_context(call).event
        if event is None or (event.origin, event.id) != ("provider:desk", "known"):
            raise ActionFailure("forbidden", "not the event of this run")
        return data

    assert "run_context_accepted" in _suite(provider).failed()
    event = {
        "origin": "provider:desk",
        "provider": "desk",
        "type": "x.t",
        "subscription": "s.start",
        "id": "known",
    }
    report = _suite(provider, run_context={"event": event})
    assert report.passed, [r for r in report.results if not r.passed]
