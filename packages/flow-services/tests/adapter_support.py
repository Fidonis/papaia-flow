"""Adapters of a package outside the core, for the tests of the selection by
kind (ADR 0109). Imported under this name by the tests and by the entry
points the tests install."""

from __future__ import annotations

from papaia_flow_services.directory import Person
from papaia_flow_services.exchange import StepToken


class FakeTokens:
    def __init__(self, env: dict[str, str]) -> None:
        self.env = env

    async def for_caller(self, subject_token: str, audience: str, *, subject: str) -> StepToken:
        return StepToken("t", subject, 4e9)

    async def for_service(self, identity: str, audience: str) -> StepToken:
        return StepToken("t", identity, 4e9)


class FakeReader:
    async def listing(self) -> list[Person]:
        return []


def fake_tokens(env: dict[str, str]) -> FakeTokens:
    return FakeTokens(env)


def fake_reader(env: dict[str, str]) -> FakeReader:
    return FakeReader()


def not_a_token_source(env: dict[str, str]) -> object:
    return object()
