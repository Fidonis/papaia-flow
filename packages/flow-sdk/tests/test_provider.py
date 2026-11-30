"""Decorator API and schema derivation (AR-35): the manifest comes from the
type annotations, passes the contract's validator, and a provider built with
it passes the conformance levels ``core`` and ``pull`` (AR-60)."""

from __future__ import annotations

import asyncio
import enum
from dataclasses import dataclass
from typing import Annotated, Any, Literal, NotRequired, TypedDict

import httpx
import pytest

from papaia_flow_contract_core import spec
from papaia_flow_sdk import ActionFailure
from papaia_flow_sdk.conformance import Report, Target, run_suite
from papaia_flow_sdk.provider import Call, Item, Page, PollRequest, Provider
from papaia_flow_sdk.schema import SchemaError, check, schema_of, to_json, to_value


class Colour(enum.Enum):
    RED = "red"
    GREEN = "green"


@dataclass
class Address:
    """Postal address."""

    city: str
    zip: str | None = None


@dataclass
class Order:
    number: Annotated[int, {"minimum": 1}]
    lines: list[str]
    address: Address
    colour: Colour = Colour.RED
    mode: Literal["fast", "slow"] = "slow"


class Filter(TypedDict):
    table: str
    limit: NotRequired[int]


@dataclass
class Node:
    child: Node | None = None


def test_schemas_from_annotations() -> None:
    assert schema_of(str) == {"type": "string"}
    assert schema_of(int | None) == {"type": ["integer", "null"]}
    assert schema_of(dict[str, float]) == {
        "type": "object",
        "additionalProperties": {"type": "number"},
    }
    assert schema_of(tuple[int, str])["prefixItems"] == [{"type": "integer"}, {"type": "string"}]
    assert schema_of(Any) == {}
    order = schema_of(Order)
    assert order["required"] == ["number", "lines", "address"]
    assert order["properties"]["number"] == {"type": "integer", "minimum": 1}
    assert order["properties"]["colour"] == {"enum": ["red", "green"]}
    assert order["properties"]["mode"] == {"enum": ["fast", "slow"]}
    assert order["properties"]["address"]["description"] == "Postal address."
    assert schema_of(Filter) == {
        "type": "object",
        "properties": {"table": {"type": "string"}, "limit": {"type": "integer"}},
        "required": ["table"],
    }
    with pytest.raises(SchemaError):
        schema_of(Node)
    with pytest.raises(SchemaError):
        schema_of(dict[int, str])


def test_check_keeps_the_annotated_bounds() -> None:
    text = schema_of(Annotated[str, {"minLength": 1, "maxLength": 3, "pattern": "^[a-z]+$"}])
    check(text, "ab")
    for bad, match in (("", "shorter"), ("abcd", "longer"), ("A1", "match")):
        with pytest.raises(ValueError, match=match):
            check(text, bad)
    number = schema_of(Annotated[int, {"minimum": 1, "maximum": 9}])
    check(number, 5)
    for bad_n, match in ((0, "below"), (10, "above")):
        with pytest.raises(ValueError, match=match):
            check(number, bad_n)
    items = schema_of(Annotated[list[int], {"minItems": 1, "maxItems": 2}])
    for bad_l, match in (([], "fewer"), ([1, 2, 3], "more")):
        with pytest.raises(ValueError, match=match):
            check(items, bad_l)


def test_values_to_and_from_json() -> None:
    value = to_value(Order, {"number": 2, "lines": ["a"], "address": {"city": "Passau"}})
    assert isinstance(value, Order) and isinstance(value.address, Address)
    assert to_json(value)["colour"] == "red"
    with pytest.raises(ValueError, match="unknown fields"):
        to_value(Address, {"city": "x", "street": "y"})
    with pytest.raises(ValueError, match="missing number"):
        check(schema_of(Order), {"lines": [], "address": {"city": "x"}})
    with pytest.raises(ValueError, match=r"input\.lines\[0\]"):
        check(schema_of(Order), {"number": 1, "lines": [3], "address": {"city": "x"}})
    with pytest.raises(ValueError, match="expected integer"):
        check(schema_of(Order), {"number": True, "lines": [], "address": {"city": "x"}})


# -- a provider written with the decorators ---------------------------------------------

provider = Provider("demo", vendor="example")
STORE: list[dict[str, Any]] = [{"n": i} for i in range(1, 6)]


@dataclass
class Echo:
    value: str


@dataclass
class Echoed:
    value: str
    length: int


@dataclass
class ItemsConfig:
    prefix: str = "item"


@dataclass
class ItemData:
    n: int


@provider.action(effect="read", retry="safe", title={"en": "Echo", "de": "Echo"})
async def echo(data: Echo, call: Call) -> Echoed:
    if data.value == "boom":
        raise ActionFailure("permanent", "asked to fail")
    return Echoed(data.value, len(data.value))


@provider.poll_trigger(event_type="example.demo.item.v1", title="Items")
async def items(req: PollRequest[ItemsConfig]) -> Page[ItemData]:
    start = int(req.position or 0)
    chunk = STORE[start : start + req.limit]
    page = [Item(ItemData(r["n"]), id=f"{req.config.prefix}-{r['n']}") for r in chunk]
    end = start + len(chunk)
    return Page(page, str(end), more=end < len(STORE))


def test_manifest_is_derived_and_valid() -> None:
    manifest = provider.manifest()
    assert spec.manifest_errors(manifest) == []
    action = manifest["spec"]["actions"][0]
    assert action["input_schema"]["required"] == ["value"]
    assert action["output_schema"]["properties"]["length"] == {"type": "integer"}
    trigger = manifest["spec"]["triggers"][0]
    assert trigger["delivery"] == "pull"
    assert trigger["config_schema"]["properties"] == {"prefix": {"type": "string"}}
    assert trigger["events"][0]["data_schema"]["required"] == ["n"]


def _suite(target: Target, levels: list[str]) -> Report:
    async def go() -> Report:
        transport = httpx.ASGITransport(app=provider.app())
        async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
            return await run_suite(http, target, levels)

    return asyncio.run(go())


def test_decorated_provider_passes_core_and_pull() -> None:
    report = _suite(
        Target(
            action="echo",
            input={"value": "v-{n}"},
            invalid_input={"value": 5},
            trigger="items",
        ),
        ["core", "pull"],
    )
    assert report.passed, [r for r in report.results if not r.passed]


def test_invalid_input_never_reaches_the_handler() -> None:
    async def go() -> list[dict[str, Any]]:
        transport = httpx.ASGITransport(app=provider.app())
        async with httpx.AsyncClient(transport=transport, base_url="http://p") as http:
            out = []
            for i, data in enumerate([{"value": 5}, {"value": "x", "other": 1}, {"value": "boom"}]):
                call = {
                    "idempotency_key": f"k{i}",
                    "execution_id": f"e{i}",
                    "deadline": "2999-01-01T00:00:00+00:00",
                    "input": data,
                }
                r = await http.post(
                    "/v1/actions/echo", json=call, headers={"Idempotency-Key": f"k{i}"}
                )
                out.append(r.json())
            return out

    a, b, c = asyncio.run(go())
    assert a["error"]["class"] == "invalid_input"
    assert b["error"]["class"] == "invalid_input"
    assert c["error"]["class"] == "permanent"


def test_declarations_are_checked() -> None:
    p = Provider("checks", vendor="example")
    with pytest.raises(ValueError, match="AR-57"):

        @p.action(effect="read", retry="safe", errors=["oops"])
        async def bad(data: Echo, call: Call) -> Echoed:
            raise AssertionError

    with pytest.raises(TypeError, match="takes"):

        @p.action(effect="read", retry="safe")  # type: ignore[arg-type]
        async def short(data: Echo) -> Echoed:
            raise AssertionError

    p.action(effect="nothing", retry="safe")(echo)
    with pytest.raises(ValueError, match="invalid manifest"):
        p.manifest()


def test_poll_with_an_invalid_config_is_refused() -> None:
    async def go() -> httpx.Response:
        transport = httpx.ASGITransport(app=provider.app())
        async with httpx.AsyncClient(transport=transport, base_url="http://p") as http:
            body = {"config": {"prefix": 7}, "limit": 5, "source": "urn:x", "position": None}
            return await http.post("/v1/triggers/items:poll", json=body)

    r = asyncio.run(go())
    assert r.status_code == 400 and r.json()["reason"] == "invalid_input"
