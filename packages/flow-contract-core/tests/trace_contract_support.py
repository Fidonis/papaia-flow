"""The trace contract, version 1, as the tests use it (ADR 0237).

``trace_contract/`` holds the schema and the content rules of the contract as
the telemetry add-on publishes them; only ``$id``, ``title`` and ``format``,
which carry no rule, are named neutrally. The functions are the reference rule
of the contract, copied unchanged: :func:`filtered` is what the add-on passes
on of a request. What Flow sends has to pass it without a change.

:class:`Collector` takes the requests of an exporter and :func:`conforming`
checks them together, as the add-on sees them.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterator
from functools import cache
from pathlib import Path
from typing import Any

import httpx
from jsonschema import Draft202012Validator

from papaia_flow_contract_core import tracing

CONTRACT = Path(__file__).resolve().parent / "trace_contract"


def load(name: str) -> Any:
    return json.loads((CONTRACT / name).read_text(encoding="utf-8"))


CONTENT = load("content.json")
CLASSES: list[str] = CONTENT["data_classes"]
CONTENT_FIELDS: list[str] = CONTENT["content_fields"]
SCHEMAS = {name: load(f"{name}.schema.json") for name in ("trace", "rating", "deletion")}
VALIDATORS = {name: Draft202012Validator(schema) for name, schema in SCHEMAS.items()}
DEFS = SCHEMAS["trace"]["$defs"]
ATTRIBUTES: dict[str, Any] = DEFS["attributes"]["properties"]
SPAN: dict[str, Any] = DEFS["span"]["properties"]

REASON = "papaia.redaction.reason"
RELEASE = ("papaia.debug.scope", "papaia.debug.expires_at", "papaia.debug.max_class")
NUMBER = "papaia.debug.number"
OPERATION = "gen_ai.operation.name"
ROOTS = ("flow.run", "work.turn")
CALLS = ("chat", "execute_tool")
REQUIRED_CODE = {
    "flow.run": "flow.workflow",
    "chat": "gen_ai.request.model",
    "execute_tool": "gen_ai.tool.name",
}


# --- reading ---------------------------------------------------------------


def flatten(node: Any) -> Any:
    """OTLP/JSON with every attribute list as an object. A key given twice and
    a value that is no string, integer or boolean become None, which no field
    allows."""
    if isinstance(node, list):
        return [flatten(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {}
    for key, value in node.items():
        if key == "attributes" and isinstance(value, list):
            flat: dict[str, Any] = {}
            for item in value:
                ((kind, raw),) = item["value"].items()
                plain = raw if kind in ("stringValue", "boolValue") else None
                plain = int(raw) if kind == "intValue" else plain
                flat[item["key"]] = None if item["key"] in flat else plain
            out[key] = flat
        else:
            out[key] = flatten(value)
    return out


def spans(body: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for resource in body["resourceSpans"]:
        for scope in resource["scopeSpans"]:
            yield from scope["spans"]


def violations(message: str, data: Any) -> list[str]:
    return [
        f"{error.json_path}: {error.message}" for error in VALIDATORS[message].iter_errors(data)
    ]


@cache
def validator(rule: str) -> Draft202012Validator:
    return Draft202012Validator({"$defs": DEFS, **json.loads(rule)})


def valid(rule: dict[str, Any], value: Any) -> bool:
    return validator(json.dumps(rule)).is_valid(value)


# --- content ---------------------------------------------------------------


def notice(data_class: str | None, language: str = "de") -> str:
    words = CONTENT["notice"][language]
    return str(words["text"].format(level=words["levels"][data_class or "unknown"]))


def refusal(attributes: dict[str, Any], now: int, central: str) -> str | None:
    """Why the content may not be shown, or None. The release is complete or
    absent here."""
    scope = attributes.get("papaia.debug.scope")
    if scope is None:
        return "no_release"
    longest = CONTENT["scopes"][scope]["max_seconds"]
    if not now < attributes["papaia.debug.expires_at"] <= now + longest:
        return "no_release"
    limit = central if scope == "central" else CONTENT["scopes"]["own"]["max_class_highest"]
    highest = min(CLASSES.index(limit), CLASSES.index(attributes["papaia.debug.max_class"]))
    data_class = attributes.get("papaia.data_class")
    if data_class is None or CLASSES.index(data_class) > highest:
        return "data_class"
    return None


def redact(attributes: dict[str, Any], now: int, central: str, *, bad_reason: bool) -> None:
    fields = [field for field in CONTENT_FIELDS if field in attributes]
    if not fields:
        attributes.pop(REASON, None)
        return
    replaced = [attributes[field] in DEFS["notice"]["enum"] for field in fields]
    given = attributes.get(REASON)
    found = refusal(attributes, now, central)
    if all(replaced):
        reason = given or found or "unknown"
    elif given in CONTENT["reasons_without_content"]:
        reason = given
    elif found or bad_reason or (any(replaced) and given is None):
        reason = found or "unknown"
    else:
        return
    data_class = attributes.get("papaia.data_class")
    texts = [notice(data_class, language) for language in CONTENT["notice"]]
    for field in fields:
        if attributes[field] not in texts:
            attributes[field] = texts[0]
    attributes[REASON] = reason


# --- the filter ------------------------------------------------------------


def clean_attributes(
    name: str, given: dict[str, Any], now: int, central: str
) -> dict[str, Any] | None:
    """The attributes that pass, or None if the span cannot be kept."""
    out = {k: v for k, v in given.items() if k in ATTRIBUTES and valid(ATTRIBUTES[k], v)}
    if "papaia.mode" not in out or "papaia.outcome" not in out:
        return None
    operation = out.get(OPERATION)
    if name in CALLS and operation != name:
        return None
    if name not in CALLS and not (name == "flow.step" and operation == "execute_tool"):
        out.pop(OPERATION, None)
    for field, rule in DEFS["attributes"]["dependentSchemas"].items():
        wanted = rule.get("properties", {}).get(OPERATION, {}).get("const")
        if wanted and out.get(OPERATION) != wanted:
            out.pop(field, None)
    for kind in (name, out.get(OPERATION)):
        if kind in REQUIRED_CODE:
            out.setdefault(REQUIRED_CODE[kind], "other")
    if not {"papaia.prompt.name", "papaia.prompt.version"} <= out.keys():
        out.pop("papaia.prompt.name", None)
        out.pop("papaia.prompt.version", None)
    complete = out["papaia.mode"] == "debug" and all(field in out for field in RELEASE)
    own = out.get("papaia.debug.scope") == "own"
    if not complete or (own and NUMBER not in out):
        for field in (*RELEASE, NUMBER):
            out.pop(field, None)
    elif not own:
        out.pop(NUMBER, None)
    redact(out, now, central, bad_reason=REASON in given and REASON not in out)
    return out


class RefusedError(Exception):
    """The request is no trace export, names no known service, or the scope of
    another one."""


def part(node: Any, key: str, kind: type) -> Any:
    """An object or a list of objects inside a request; anything else is no OTLP."""
    found = node.get(key, kind())
    if not isinstance(found, kind) or (
        isinstance(found, list) and not all(isinstance(item, dict) for item in found)
    ):
        raise RefusedError(key)
    return found


def checked(key: str, value: Any) -> Any:
    """The value of a span field, or None if it is not allowed."""
    return value if value is not None and valid(SPAN[key], value) else None


def clean_span(given: dict[str, Any], names: list[str]) -> dict[str, Any] | None:
    """A new span of the known fields only, without its attributes."""
    if given.get("name") not in names:
        return None
    out = {"name": given["name"]}
    for key in ("traceId", "spanId", "kind", "startTimeUnixNano", "endTimeUnixNano"):
        value = checked(key, given.get(key))
        if value is None:
            return None
        out[key] = value
    code = part(given, "status", dict).get("code", 0)
    out["status"] = {"code": code if valid(SPAN["status"]["properties"]["code"], code) else 0}
    parent = checked("parentSpanId", given.get("parentSpanId"))
    if parent is not None and parent != out["spanId"] and out["name"] not in ROOTS:
        out["parentSpanId"] = parent
    return out


def origins() -> dict[str, dict[str, Any]]:
    """Scope, span names and field rules of every service, as the schema has them."""
    found = {}
    branches = SCHEMAS["trace"]["properties"]["resourceSpans"]["items"]["allOf"]
    for branch in branches:
        resource = branch["if"]["properties"]["resource"]["properties"]["attributes"]
        then = branch["then"]["properties"]["scopeSpans"]["items"]["properties"]
        for service in resource["properties"]["service.name"]["enum"]:
            found[service] = {
                "scope": then["scope"]["properties"]["name"]["const"],
                "names": then["spans"]["items"]["properties"]["name"]["enum"],
            }
    return found


ORIGINS = origins()


def own_fields(service: str, attributes: dict[str, Any]) -> dict[str, Any]:
    """Without the fields this service may not send: Work has no flow.*, Flow
    only central releases up to internal."""
    if service == "work-bff":
        return {k: v for k, v in attributes.items() if not k.startswith("flow.")}
    out = dict(attributes)
    if out.get("papaia.debug.scope") == "own":
        del out["papaia.debug.scope"]
    if out.get("papaia.debug.max_class") == "personal":
        del out["papaia.debug.max_class"]
    return out


Removed = dict[tuple[str, str], str | None]


def parent_of(span: dict[str, Any], removed: Removed, roots: dict[str, str]) -> str | None:
    """The next span above that is not removed, else the root of the trace in
    this request, else the parent the span named."""
    named = above = span.get("parentSpanId")
    seen = {span["spanId"]}
    while above is not None and above not in seen and (span["traceId"], above) in removed:
        seen.add(above)
        above = removed[span["traceId"], above]
    if above is None or above in seen:
        above = roots.get(span["traceId"], named)
    return above


def filtered(body: dict[str, Any], now: int, central: str) -> dict[str, Any] | None:
    """What the filter passes on of a flattened request, or None for nothing.
    Every level is built anew from the known fields; nothing is copied along."""
    removed: Removed = {}
    groups: list[tuple[str, str, list[dict[str, Any]]]] = []
    for resource in part(body, "resourceSpans", list):
        service = part(part(resource, "resource", dict), "attributes", dict).get("service.name")
        if not isinstance(service, str) or service not in ORIGINS:
            raise RefusedError("service.name")
        limit = central if service == "work-bff" else "internal"
        for scope in part(resource, "scopeSpans", list):
            if part(scope, "scope", dict).get("name") != ORIGINS[service]["scope"]:
                raise RefusedError("scope.name")
            kept = []
            for given in part(scope, "spans", list):
                fields = own_fields(service, part(given, "attributes", dict))
                span = clean_span(given, ORIGINS[service]["names"])
                attributes = span and clean_attributes(span["name"], fields, now, limit)
                if span and attributes:
                    kept.append({**span, "attributes": attributes})
                    continue
                trace, own = (checked(key, given.get(key)) for key in ("traceId", "spanId"))
                if trace and own:
                    removed[trace, own] = checked("parentSpanId", given.get("parentSpanId"))
            groups.append((service, ORIGINS[service]["scope"], kept))
    every = [span for _, _, kept in groups for span in kept]
    roots = {span["traceId"]: span["spanId"] for span in every if span["name"] in ROOTS}
    out: list[dict[str, Any]] = []
    for service, name, kept in groups:
        placed = []
        for span in kept:
            parent = None if span["name"] in ROOTS else parent_of(span, removed, roots)
            if parent is not None:
                placed.append({**span, "parentSpanId": parent})
            elif span["name"] in ROOTS:
                placed.append(span)
        if placed:
            resource = {"attributes": {"service.name": service}}
            scopes = [{"scope": {"name": name}, "spans": placed}]
            out.append({"resource": resource, "scopeSpans": scopes})
    return {"resourceSpans": out} if out else None


# --- what Flow sends --------------------------------------------------------


class Collector:
    """An OTLP/HTTP collector that keeps every request."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self._take))

    def _take(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        return httpx.Response(200, json={})

    @property
    def text(self) -> str:
        return json.dumps(self.bodies, ensure_ascii=False)


async def quality(runs: Collection[int]) -> dict[int, tracing.Mode]:
    """Every run may leave its measurements (ADR 0240)."""
    return dict.fromkeys(runs, tracing.Mode())


def conforming(bodies: list[dict[str, Any]], now: int = 1) -> list[dict[str, Any]]:
    """The spans of all requests by start time, each with its ``service``;
    fails unless every one conforms to the schema and passes the reference
    rule unchanged at ``now`` (Unix seconds; it counts for content only)."""
    out = []
    for body in bodies:
        flat = flatten(body)
        assert violations("trace", flat) == []
        assert filtered(flat, now, "internal") == flat
        for resource in flat["resourceSpans"]:
            service = resource["resource"]["attributes"]["service.name"]
            for scope in resource["scopeSpans"]:
                out += [{**span, "service": service} for span in scope["spans"]]
    return sorted(out, key=lambda span: int(span["startTimeUnixNano"]))
