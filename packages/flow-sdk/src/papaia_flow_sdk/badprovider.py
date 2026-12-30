"""Deliberately faulty reference provider for the conformance suite (AR-60).

Without violations it is a correct provider with one action ``echo`` and one
pull trigger ``items`` over five fixed events. Each violation switches on one
fault; the suite has to find every one of them.
"""

from __future__ import annotations

import datetime as dt
import itertools
import json
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_contract_core import spec

# violation -> the check that has to find it
VIOLATIONS: dict[str, str] = {
    "manifest": "manifest_valid",
    "health": "health",
    "check": "connection_check",
    "idempotency": "idempotency",
    "deadline": "deadline",
    "error_class": "error_classes",
    "cancel": "cancel",
    "secret": "no_secrets",
    "run_context_ignored": "run_context_required",
    "run_context_refused": "run_context_accepted",
    "invalid_event": "poll_events_valid",
    "unstable_ids": "poll_stable_ids",
    "page_limit": "poll_limit",
    "position_size": "poll_position_size",
    "resume_loss": "poll_resume",
}

ITEMS = 5

MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1alpha",
    "kind": "Provider",
    "metadata": {
        "name": "reference",
        "vendor": "fidonis",
        "version": "0.1.0",
        "license": "MIT",
        "contract": "v1alpha",
    },
    "spec": {
        "endpoint": {"base_path": "/v1"},
        "triggers": [
            {
                "name": "items",
                "version": 1,
                "title": {"en": "Items"},
                "delivery": "pull",
                "guarantee": "at_least_once",
                "replay": "source",
                "config_schema": {"type": "object"},
                "events": [{"type": "x.reference.item.v1"}],
                "trust": "untrusted",
            }
        ],
        "actions": [
            {
                "name": "echo",
                "version": 1,
                "title": {"en": "Echo"},
                "effect": "read",
                "retry": "safe",
                "input_schema": {"type": "object", "required": ["value"]},
                "output_schema": {"type": "object"},
                "errors": ["invalid_input"],
            }
        ],
    },
}


def create_app(  # noqa: PLR0915 - one closure per route
    violations: set[str] | frozenset[str] = frozenset(),
) -> Starlette:
    unknown = set(violations) - set(VIOLATIONS)
    if unknown:
        raise ValueError(f"unknown violations {sorted(unknown)}")
    on = set(violations).__contains__
    counter = itertools.count(1)
    answers: dict[str, dict[str, Any]] = {}
    polls = itertools.count(1)

    async def manifest(request: Request) -> Response:
        # It declares the context of the run (ADR 0230), so that the suite
        # checks it; MANIFEST itself stays the plain example.
        shown = json.loads(json.dumps(MANIFEST))
        shown["spec"]["run_context"] = True
        if on("manifest"):
            shown["spec"]["actions"][0]["errors"] = ["whatever"]
        return JSONResponse(shown)

    async def health(request: Request) -> Response:
        if on("health"):
            return Response("down", status_code=500)
        return JSONResponse({"status": "ok"})

    async def check(request: Request) -> Response:
        if on("check"):
            return JSONResponse({"status": "maybe"})
        return JSONResponse({"status": "succeeded"})

    async def action(request: Request) -> Response:
        call = await request.json()
        key = str(call.get("idempotency_key"))
        if key in answers and not on("idempotency"):
            return JSONResponse(answers[key])
        deadline = dt.datetime.fromisoformat(call["deadline"])
        data = call.get("input")
        secret = str((call.get("connection") or {}).get("secrets", {}).get("password", ""))
        block = call.get("run_context")
        valid = spec.run_context_valid(block)
        refused = not valid and not on("run_context_ignored")
        if valid and on("run_context_refused"):
            refused = block["identity"]["kind"] == "person"
        if deadline < dt.datetime.now(dt.UTC) and not on("deadline"):
            answer: dict[str, Any] = {"status": "failed", "error": {"class": "retryable"}}
        elif refused:
            answer = {"status": "failed", "error": {"class": "auth"}}
        elif not isinstance(data, dict) or "value" not in data:
            cls = "bad_input" if on("error_class") else "invalid_input"
            answer = {"status": "failed", "error": {"class": cls}}
        else:
            output: dict[str, Any] = {"value": data["value"], "n": next(counter)}
            if on("secret"):
                output["debug"] = f"login with {secret}"
            answer = {"status": "succeeded", "output": output}
        answer["execution_id"] = call.get("execution_id")
        answers[key] = answer
        answers["exe:" + str(call.get("execution_id"))] = answer
        return JSONResponse(answer)

    async def execution(request: Request) -> Response:
        found = answers.get("exe:" + request.path_params["id"])
        if found is None:
            return JSONResponse({"status": "failed", "error": {"class": "not_found"}}, 404)
        return JSONResponse(found)

    async def cancel(request: Request) -> Response:
        if on("cancel"):
            return Response("not supported", status_code=500)
        return await execution(request)

    async def poll(request: Request) -> Response:
        body = await request.json()
        start = int(body["position"]) if body.get("position") else 0
        limit = int(body["limit"])
        if on("page_limit"):
            limit += 2
        end = min(ITEMS, start + limit)
        salt = f"-{next(polls)}" if on("unstable_ids") else ""
        events = [
            {
                "specversion": "1.0",
                "id": f"item-{i}{salt}",
                "source": body.get("source", "urn:reference"),
                "type": "x.reference.item.v1",
                "data": {"i": i},
            }
            for i in range(start, end)
        ]
        if on("invalid_event") and events:
            del events[0]["type"]
        position: str | None = str(end)
        if on("resume_loss") and end < ITEMS:
            position = str(end + 1)
        if on("position_size"):
            position = "p" * 5000
        return JSONResponse({"events": events, "position": position, "more": end < ITEMS})

    async def drain(request: Request) -> Response:
        return Response(status_code=202)

    return Starlette(
        routes=[
            Route("/v1/manifest", manifest, methods=["GET"]),
            Route("/v1/health", health, methods=["GET"]),
            Route("/v1/connections:check", check, methods=["POST"]),
            Route("/v1/actions/{name}", action, methods=["POST"]),
            Route("/v1/executions/{id}", execution, methods=["GET"]),
            Route("/v1/executions/{id}:cancel", cancel, methods=["POST"]),
            Route("/v1/triggers/{name}:poll", poll, methods=["POST"]),
            Route("/v1/drain", drain, methods=["POST"]),
        ]
    )
