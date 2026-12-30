"""``flow-provider-test``: conformance suite of the provider contract (AR-60).

Runs against the provider side (``/v1``) of one endpoint and reports every
check with its result. Levels in this version:

* ``core``: manifest valid; health; ``connections:check``; same answer for a
  repeated idempotency key; deadline; error classes; cancel; no secrets in
  answers. A provider whose manifest declares ``run_context`` (ADR 0230) gets
  the context of a run with every call of the suite (``--run-context`` changes
  its values) and is checked in addition: a call without a context, with a
  broken one or with one in the input only fails, and a call of a run as a
  person, of a continued run and of a run an event started is answered.
* ``context`` (for a provider that is an OIDC resource, ADR 0056): with a
  test key the provider trusts, every call carries a bearer token and a
  context assertion; a call without assertion, with an assertion bound to
  another token or with a replayed assertion is refused with ``401`` and
  class ``auth``. A provider that is an OIDC resource must pass it: the
  toolkit enforces by default and ``off`` must be chosen explicitly.
* ``pull``: same ids when repeated from the same marker; page limit; size of
  the marker; restart from the marker without loss or repetition; valid
  envelopes.

* ``async``: an asynchronous action answers ``202`` with ``accepted``, then
  delivers exactly one answer to the one-time callback with its token; a
  repeated idempotency key gives the same acceptance and no second answer.
* ``back_channel``: the provider opens a session at the Flow side, fetches
  jobs and answers them (valid input, invalid input).
* ``stream``: session and heartbeats within the interval; valid events;
  ``429`` without loss (the throttled events arrive later); takeover (after
  the epoch rises the provider delivers with the new epoch).

The last three levels need a Flow side: the suite serves an in-memory
stand-in (:mod:`papaia_flow_sdk.flow_stub`) at ``--flow-listen``; the
provider under test is configured to use it (``--flow-url`` is what the
suite hands out in callback URLs). The report carries a digest that goes into
the manifest (``spec.conformance.report_digest``).

Usage::

    flow-provider-test http://127.0.0.1:8080 --level core --level pull \\
        --action write_file --input '{"path": "conformance/{n}.txt", "text": "x"}' \\
        --invalid-input '{"path": 5}' --trigger new_file --trigger-config '{}'

``{n}`` in an input is replaced by a fresh value per call. The level
``context`` needs ``--context-key`` (P-256 private key in PEM) with
``--context-issuer``, ``--context-audience`` and ``--context-kid``;
``--context-jwks-out`` writes the public keys for the provider's
configuration.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import hashlib
import json
import secrets
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from papaia_flow_contract_core import limits, spec
from papaia_flow_contract_core.context import HEADER as CONTEXT_HEADER
from papaia_flow_contract_core.context import ContextAssertions
from papaia_flow_sdk.flow_stub import FlowStub
from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS

LEVELS = ("core", "context", "pull", "async", "back_channel", "stream")
FLOW_LEVELS = {"async", "back_channel", "stream"}
ANSWER_STATUSES = {"succeeded", "accepted", "failed", "running", "cancelled"}


@dataclass(frozen=True)
class Target:
    """What the suite needs to know about the provider under test."""

    action: str | None = None
    input: Any = None  # may contain "{n}"
    invalid_input: Any = None
    trigger: str | None = None
    trigger_config: dict[str, Any] = field(default_factory=dict)
    connection: dict[str, Any] = field(default_factory=dict)
    wait_s: float = 10.0  # how long the Flow-side levels wait for the provider
    context: ContextAssertions | None = None  # test signer the provider trusts
    context_audience: str = ""
    # Values of the run context the suite sends to a provider that declares it
    # (ADR 0230), over those of RUN_CONTEXT.
    run_context: dict[str, Any] = field(default_factory=dict)


# The context of a run for a provider that declares it (ADR 0230): synthetic.
RUN_CONTEXT: dict[str, Any] = {
    "workflow": "conformance",
    "version": "sha256:" + "0" * 64,
    "identity": {"kind": "service", "subject": "svc-flow-conformance"},
    "run": 1,
    "first_run": 1,
    "test": False,
}


@dataclass(frozen=True)
class CheckResult:
    level: str
    name: str
    passed: bool
    detail: str = ""


@dataclass(frozen=True)
class Report:
    results: tuple[CheckResult, ...]

    @property
    def passed(self) -> bool:
        return all(r.passed for r in self.results)

    def failed(self) -> set[str]:
        return {r.name for r in self.results if not r.passed}

    def as_dict(self) -> dict[str, Any]:
        body = {
            "suite": "flow-provider-test/" + limits.CONTRACT_VERSION,
            "results": [r.__dict__ for r in self.results],
        }
        return {**body, "digest": "sha256:" + hashlib.sha256(spec.canonical(body)).hexdigest()}


class CheckFailedError(Exception):
    pass


def _fill(value: Any, n: str) -> Any:
    if isinstance(value, str):
        return value.replace("{n}", n)
    if isinstance(value, list):
        return [_fill(v, n) for v in value]
    if isinstance(value, dict):
        return {k: _fill(v, n) for k, v in value.items()}
    return value


def _ensure(cond: bool, detail: str) -> None:
    if not cond:
        raise CheckFailedError(detail)


class Suite:
    def __init__(
        self,
        http: httpx.AsyncClient,
        target: Target,
        flow: FlowStub | None = None,
        flow_url: str = "",
    ) -> None:
        self.http = http
        self.target = target
        self.flow = flow
        self.flow_url = flow_url.rstrip("/")
        self.secret = "conformance-" + secrets.token_hex(12)
        self.answers: list[str] = []
        self._async: tuple[str, str, int, dict[str, Any]] | None = None
        self.wants_run = False

    # -- helpers -------------------------------------------------------------------

    def _connection(self) -> dict[str, Any]:
        return {
            "config": self.target.connection,
            "secrets": {"password": self.secret},
        }

    def _deadline(self, seconds: float) -> str:
        return (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=seconds)).isoformat()

    def _envelope(self, data: Any, key: str, deadline_s: float = 30.0) -> dict[str, Any]:
        return {
            "execution_id": "exe-" + key,
            "idempotency_key": key,
            "deadline": self._deadline(deadline_s),
            "input": data,
            "connection": self._connection(),
            **({"run_context": self._run()} if self.wants_run else {}),
        }

    def _run(self) -> dict[str, Any]:
        return {**RUN_CONTEXT, **self.target.run_context}

    async def learn(self) -> None:
        """Whether the manifest declares the context of the run. A manifest
        that cannot be read is a finding of ``manifest_valid``."""
        with contextlib.suppress(httpx.HTTPError, ValueError):
            r = await self.http.get("/v1/manifest")
            self.wants_run = spec.declares_run_context(r.json())

    async def _call(
        self,
        data: Any,
        key: str | None = None,
        deadline_s: float = 30.0,
        extra: dict[str, Any] | None = None,
        auth: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        key = key or "conf-" + secrets.token_hex(8)
        headers = {"Idempotency-Key": key}
        if self.target.context is not None:
            bearer = "conformance-bearer-" + secrets.token_hex(8)
            headers["Authorization"] = "Bearer " + bearer
            headers[CONTEXT_HEADER] = self._assertion(bearer)
        r = await self.http.post(
            f"/v1/actions/{self.target.action}",
            headers={**headers, **(auth or {})},
            json={**self._envelope(data, key, deadline_s), **(extra or {})},
        )
        self.answers.append(r.text)
        try:
            body = r.json()
        except json.JSONDecodeError as exc:
            raise CheckFailedError(f"answer is not JSON (status {r.status_code})") from exc
        _ensure(isinstance(body, dict), "answer is not an object")
        return r.status_code, body

    def _assertion(self, bearer: str) -> str:
        signer = self.target.context
        _ensure(signer is not None, "no test key for the context assertion")
        assert signer is not None  # noqa: S101 - narrowed by _ensure
        return signer.issue(
            audience=self.target.context_audience,
            subject="conformance",
            workflow="conformance",
            digest="sha256:" + "0" * 64,
            scope=f"tool:conformance/{self.target.action}:write",
            bearer=bearer,
        )

    def _valid_input(self) -> Any:
        return _fill(self.target.input, secrets.token_hex(6))

    async def _poll(self, position: str | None, limit: int) -> dict[str, Any]:
        r = await self.http.post(
            f"/v1/triggers/{self.target.trigger}:poll",
            json={
                "subscription": "conformance",
                "source": "urn:conformance",
                "position": position,
                "limit": limit,
                "config": self.target.trigger_config,
                "connection": self._connection(),
            },
        )
        self.answers.append(r.text)
        _ensure(r.status_code == 200, f"poll answered {r.status_code}")  # noqa: PLR2004
        page = r.json()
        _ensure(isinstance(page, dict) and isinstance(page.get("events"), list), "invalid page")
        return dict(page)

    @staticmethod
    def _answer_ok(body: dict[str, Any]) -> None:
        _ensure(body.get("status") in ANSWER_STATUSES, f"status {body.get('status')!r}")
        if body["status"] == "failed":
            cls = (body.get("error") or {}).get("class")
            _ensure(cls in limits.ERROR_CLASSES, f"error class {cls!r} not in AR-57")

    # -- core ----------------------------------------------------------------------

    async def manifest_valid(self) -> None:
        r = await self.http.get("/v1/manifest")
        _ensure(r.status_code == 200, f"manifest answered {r.status_code}")  # noqa: PLR2004
        errors = spec.manifest_errors(r.json())
        _ensure(not errors, "; ".join(errors[:3]))

    async def health(self) -> None:
        r = await self.http.get("/v1/health")
        _ensure(r.status_code in (200, 503), f"health answered {r.status_code}")
        _ensure(r.json().get("status") in ("ok", "degraded", "unavailable"), "invalid status")

    async def connection_check(self) -> None:
        r = await self.http.post("/v1/connections:check", json={"connection": self._connection()})
        self.answers.append(r.text)
        _ensure(r.status_code == 200, f"check answered {r.status_code}")  # noqa: PLR2004
        self._answer_ok(r.json())

    async def idempotency(self) -> None:
        key = "conf-idem-" + secrets.token_hex(8)
        data = self._valid_input()
        _, first = await self._call(data, key)
        _, second = await self._call(data, key)
        self._answer_ok(first)
        _ensure(first.get("status") == "succeeded", f"valid input gave {first.get('status')}")
        _ensure(first == second, "a repeated idempotency key gave a different answer")

    async def deadline(self) -> None:
        _, body = await self._call(self._valid_input(), deadline_s=-5)
        self._answer_ok(body)
        _ensure(body["status"] == "failed", "a call past its deadline did not fail")

    async def error_classes(self) -> None:
        _, body = await self._call(self.target.invalid_input)
        self._answer_ok(body)
        _ensure(body["status"] == "failed", "invalid input did not fail")
        cls = body["error"]["class"]
        _ensure(cls == "invalid_input", f"invalid input gave class {cls!r}")

    async def run_context_required(self) -> None:
        """ADR 0230: no answer without the context Flow states beside the input."""
        valid = self._valid_input()
        cases: list[tuple[str, Any, Any]] = [
            ("no run context", valid, None),
            ("a run context without identity", valid, {**self._run(), "identity": None}),
        ]
        if isinstance(valid, dict):
            cases.append(
                ("a run context in the input only", {**valid, "run_context": self._run()}, None)
            )
        for case, data, block in cases:
            _, body = await self._call(data, extra={"run_context": block})
            self._answer_ok(body)
            _ensure(body["status"] == "failed", f"{case}: the call did not fail")

    async def run_context_accepted(self) -> None:
        """Every form of the block the contract knows for a run is taken."""
        person = {"kind": "person", "subject": "00000000-0000-4000-8000-000000000230"}
        event = {
            "origin": "provider:conformance",
            "provider": "conformance",
            "type": "x.conformance.event.v1",
            "subscription": "conformance.start",
            "id": "conformance-event",
        }
        forms: list[tuple[str, dict[str, Any]]] = [
            ("a run as a person", {"identity": person}),
            ("a continued run", {"run": 2}),
            ("a run an event started", {"event": event}),
        ]
        for case, values in forms:
            # A value the caller of the suite set stays: the provider may know it.
            block = {**self._run(), **values, **self.target.run_context}
            _, body = await self._call(self._valid_input(), extra={"run_context": block})
            self._answer_ok(body)
            _ensure(body["status"] == "succeeded", f"{case}: gave {body['status']}")

    async def cancel(self) -> None:
        key = "conf-cancel-" + secrets.token_hex(8)
        await self._call(self._valid_input(), key)
        r = await self.http.post(f"/v1/executions/exe-{key}:cancel")
        _ensure(r.status_code == 200, f"cancel answered {r.status_code}")  # noqa: PLR2004
        self._answer_ok(r.json())
        missing = await self.http.post("/v1/executions/exe-none-" + key + ":cancel")
        _ensure(missing.status_code == 404, "cancel of an unknown execution is not 404")  # noqa: PLR2004

    async def no_secrets(self) -> None:
        # Runs last in its level: looks at every answer seen so far.
        await self._call(self._valid_input())
        await self._call(self.target.invalid_input)
        leaked = [a for a in self.answers if self.secret in a]
        _ensure(not leaked, f"{len(leaked)} answers contain a connection secret")

    # -- pull ----------------------------------------------------------------------

    async def poll_events_valid(self) -> None:
        page = await self._poll(None, limits.PAGE_MAX_EVENTS)
        _ensure(page["events"], "the trigger delivered no events; prepare the source")
        for e in page["events"]:
            errors = spec.event_errors(e)
            _ensure(not errors, f"event {e.get('id')!r}: {errors[:1]}")

    async def poll_stable_ids(self) -> None:
        a = await self._poll(None, limits.PAGE_MAX_EVENTS)
        b = await self._poll(None, limits.PAGE_MAX_EVENTS)
        _ensure(
            [e.get("id") for e in a["events"]] == [e.get("id") for e in b["events"]],
            "ids differ between two polls from the same marker",
        )

    async def poll_limit(self) -> None:
        page = await self._poll(None, 1)
        _ensure(len(page["events"]) <= 1, f"limit 1 gave {len(page['events'])} events")

    async def poll_position_size(self) -> None:
        page = await self._poll(None, limits.PAGE_MAX_EVENTS)
        pos = page.get("position")
        _ensure(pos is None or isinstance(pos, str), "position is not a string")
        size = len(pos.encode("utf-8")) if isinstance(pos, str) else 0
        _ensure(size <= limits.POSITION_MAX_BYTES, f"position has {size} bytes")

    async def poll_resume(self) -> None:
        whole = [e.get("id") for e in (await self._poll(None, limits.PAGE_MAX_EVENTS))["events"]]
        seen: list[Any] = []
        position: str | None = None
        for _ in range(len(whole) + 2):
            page = await self._poll(position, 1)
            seen += [e.get("id") for e in page["events"]]
            position = page.get("position")
            if not page.get("more"):
                break
        _ensure(seen == whole, "paging from the marker lost or repeated events")

    # -- async ---------------------------------------------------------------------------

    def _stub(self) -> FlowStub:
        _ensure(self.flow is not None, "this level needs the Flow side (--flow-listen)")
        assert self.flow is not None  # noqa: S101 - for the type checker
        return self.flow

    async def async_accepted(self) -> None:
        flow = self._stub()
        cb_id, token = flow.open_callback()
        key = "conf-async-" + secrets.token_hex(8)
        callback = {"url": f"{self.flow_url}/provider/v1/callbacks/{cb_id}", "token": token}
        status, body = await self._call(self._valid_input(), key, extra={"callback": callback})
        _ensure(status == 202, f"an asynchronous action answered {status}, not 202")  # noqa: PLR2004
        _ensure(body.get("status") == "accepted", f"status {body.get('status')!r}, not accepted")
        _ensure(bool(body.get("execution_id")), "acceptance without execution_id")
        self._async = (cb_id, key, status, body)

    async def async_callback(self) -> None:
        flow = self._stub()
        _ensure(self._async is not None, "no accepted call")
        assert self._async is not None  # noqa: S101
        cb_id = self._async[0]
        arrived = await flow.until(lambda: cb_id in flow.callback_answers, self.target.wait_s)
        _ensure(arrived, f"no callback within {self.target.wait_s} s")
        answer = flow.callback_answers[cb_id][0]
        self.answers.append(json.dumps(answer))
        _ensure(isinstance(answer, dict), "callback answer is not an object")
        self._answer_ok(answer)
        _ensure(answer["status"] in ("succeeded", "failed"), "callback carries no final answer")

    async def async_single_answer(self) -> None:
        flow = self._stub()
        _ensure(self._async is not None, "no accepted call")
        assert self._async is not None  # noqa: S101
        cb_id, key, _, body = self._async
        _, again = await self._call(
            self._valid_input(),
            key,
            extra={"callback": {"url": f"{self.flow_url}/provider/v1/callbacks/x", "token": "x"}},
        )
        _ensure(
            again.get("execution_id") == body.get("execution_id")
            and again.get("status") in ("accepted", "succeeded", "failed"),
            "a repeated idempotency key started a new execution",
        )
        await asyncio.sleep(min(1.0, self.target.wait_s / 4))
        count = len(flow.callback_answers.get(cb_id, []))
        _ensure(count == 1, f"{count} answers to a one-time callback")

    # -- back channel ---------------------------------------------------------------------

    async def _session(self) -> FlowStub:
        flow = self._stub()
        opened = await flow.until(lambda: bool(flow.sessions), self.target.wait_s)
        _ensure(opened, f"the provider opened no session within {self.target.wait_s} s")
        return flow

    async def _job(self, data: Any) -> dict[str, Any]:
        flow = await self._session()
        call = self._envelope(data, "conf-" + secrets.token_hex(8))
        job = flow.enqueue(self.target.action or "", call)
        answered = await flow.until(lambda: job in flow.results, self.target.wait_s)
        _ensure(answered, f"job not answered within {self.target.wait_s} s")
        answer = flow.results[job]
        self.answers.append(json.dumps(answer))
        _ensure(isinstance(answer, dict), "job answer is not an object")
        self._answer_ok(answer)
        return dict(answer)

    async def back_channel_session(self) -> None:
        await self._session()

    async def back_channel_job(self) -> None:
        answer = await self._job(self._valid_input())
        _ensure(answer["status"] == "succeeded", f"valid input gave {answer['status']}")

    async def back_channel_invalid(self) -> None:
        answer = await self._job(self.target.invalid_input)
        _ensure(answer["status"] == "failed", "invalid input did not fail")
        cls = answer["error"]["class"]
        _ensure(cls == "invalid_input", f"invalid input gave class {cls!r}")

    # -- stream -----------------------------------------------------------------------------

    async def stream_heartbeat(self) -> None:
        flow = await self._session()
        start = len(flow.heartbeats)
        window = 3 * flow.heartbeat_interval_s
        beat = await flow.until(lambda: len(flow.heartbeats) >= start + 2, window)  # noqa: PLR2004
        _ensure(beat, f"fewer than two heartbeats within {window} s")

    async def stream_events_valid(self) -> None:
        flow = await self._session()
        got = await flow.until(lambda: bool(flow.accepted), self.target.wait_s)
        _ensure(got, "no event accepted; prepare the source")
        rejected = [
            r for d in flow.deliveries for r in d.results if r.get("reason") == "invalid_event"
        ]
        _ensure(not rejected, f"{len(rejected)} invalid events")

    async def stream_backpressure(self) -> None:
        flow = await self._session()
        before = len(flow.deliveries)
        flow.throttle = 1
        limited = await flow.until(
            lambda: any(d.status == 429 for d in flow.deliveries[before:]),  # noqa: PLR2004
            self.target.wait_s,
        )
        _ensure(limited, "no delivery while limited; prepare the source")
        lost = next(d for d in flow.deliveries[before:] if d.status == 429).ids  # noqa: PLR2004
        arrived = await flow.until(
            lambda: all(i in flow.accepted for i in lost), self.target.wait_s + flow.retry_after_s
        )
        _ensure(arrived, "events of a delivery answered with 429 never arrived (loss)")

    async def stream_takeover(self) -> None:
        flow = await self._session()
        epoch = flow.take_over()
        moved = await flow.until(
            lambda: any(d.epoch == epoch and d.status == 200 for d in flow.deliveries),  # noqa: PLR2004
            self.target.wait_s,
        )
        _ensure(moved, "no delivery with the new epoch after the takeover")
        # The stand-in itself refuses stale epochs (AR-63); what is checked is
        # that the provider follows the new lease.

    # -- context (ADR 0056) -----------------------------------------------------------

    async def _refused(self, auth: dict[str, str], case: str) -> None:
        status, body = await self._call(self._valid_input(), auth=auth)
        _ensure(status == 401, f"{case}: answered {status}, expected 401")  # noqa: PLR2004
        cls = (body.get("error") or {}).get("class")
        _ensure(body.get("status") == "failed" and cls == "auth", f"{case}: class {cls!r}")

    async def context_missing(self) -> None:
        bearer = "conformance-bearer-" + secrets.token_hex(8)
        await self._refused({"Authorization": "Bearer " + bearer, CONTEXT_HEADER: ""}, "missing")

    async def context_token_binding(self) -> None:
        other = self._assertion("conformance-other-" + secrets.token_hex(8))
        bearer = "conformance-bearer-" + secrets.token_hex(8)
        await self._refused(
            {"Authorization": "Bearer " + bearer, CONTEXT_HEADER: other}, "token binding"
        )

    async def context_replay(self) -> None:
        bearer = "conformance-bearer-" + secrets.token_hex(8)
        once = {"Authorization": "Bearer " + bearer, CONTEXT_HEADER: self._assertion(bearer)}
        status, body = await self._call(self._valid_input(), auth=once)
        _ensure(status == 200 and body.get("status") == "succeeded", "valid assertion refused")  # noqa: PLR2004
        await self._refused(once, "replay")

    # -- run -------------------------------------------------------------------------

    def checks(self, levels: list[str]) -> list[tuple[str, str, Callable[[], Awaitable[None]]]]:
        out: list[tuple[str, str, Callable[[], Awaitable[None]]]] = []
        if "core" in levels:
            out += [
                ("core", "manifest_valid", self.manifest_valid),
                ("core", "health", self.health),
                ("core", "connection_check", self.connection_check),
            ]
            if self.target.action:
                out += [
                    ("core", "idempotency", self.idempotency),
                    ("core", "deadline", self.deadline),
                    ("core", "error_classes", self.error_classes),
                    ("core", "cancel", self.cancel),
                ]
            if self.target.action and self.wants_run:
                out += [
                    ("core", "run_context_required", self.run_context_required),
                    ("core", "run_context_accepted", self.run_context_accepted),
                ]
        if "context" in levels and self.target.action:
            out += [
                ("context", "context_missing", self.context_missing),
                ("context", "context_token_binding", self.context_token_binding),
                ("context", "context_replay", self.context_replay),
            ]
        if "pull" in levels and self.target.trigger:
            out += [
                ("pull", "poll_events_valid", self.poll_events_valid),
                ("pull", "poll_stable_ids", self.poll_stable_ids),
                ("pull", "poll_limit", self.poll_limit),
                ("pull", "poll_position_size", self.poll_position_size),
                ("pull", "poll_resume", self.poll_resume),
            ]
        if "async" in levels and self.target.action:
            out += [
                ("async", "async_accepted", self.async_accepted),
                ("async", "async_callback", self.async_callback),
                ("async", "async_single_answer", self.async_single_answer),
            ]
        if "back_channel" in levels and self.target.action:
            out += [
                ("back_channel", "back_channel_session", self.back_channel_session),
                ("back_channel", "back_channel_job", self.back_channel_job),
                ("back_channel", "back_channel_invalid", self.back_channel_invalid),
            ]
        if "stream" in levels:
            out += [
                ("stream", "stream_heartbeat", self.stream_heartbeat),
                ("stream", "stream_events_valid", self.stream_events_valid),
                ("stream", "stream_backpressure", self.stream_backpressure),
                ("stream", "stream_takeover", self.stream_takeover),
            ]
        if "core" in levels and self.target.action:
            out.append(("core", "no_secrets", self.no_secrets))
        return out

    async def run(self, levels: list[str]) -> Report:
        results = []
        await self.learn()
        for level, name, check in self.checks(levels):
            try:
                await check()
                results.append(CheckResult(level, name, True))
            except CheckFailedError as exc:
                results.append(CheckResult(level, name, False, str(exc)))
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                results.append(CheckResult(level, name, False, f"{type(exc).__name__}: {exc}"))
        return Report(tuple(results))


async def run_suite(
    http: httpx.AsyncClient,
    target: Target,
    levels: list[str],
    flow: FlowStub | None = None,
    flow_url: str = "",
) -> Report:
    return await Suite(http, target, flow, flow_url).run(levels)


def _context_signer(
    parser: argparse.ArgumentParser, args: argparse.Namespace
) -> ContextAssertions | None:
    if not args.context_key:
        return None
    key = serialization.load_pem_private_key(Path(args.context_key).read_bytes(), None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        parser.error("--context-key must be a P-256 private key")
    signer = ContextAssertions(key, args.context_kid, args.context_issuer, "conformance")
    if args.context_jwks_out:
        Path(args.context_jwks_out).write_text(json.dumps(signer.jwks()), "utf-8")
    return signer


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="flow-provider-test", description=__doc__.split("\n")[0])
    parser.add_argument("url")
    parser.add_argument("--level", action="append", choices=LEVELS, default=None)
    parser.add_argument("--action")
    parser.add_argument("--input", type=json.loads)
    parser.add_argument("--invalid-input", type=json.loads)
    parser.add_argument("--trigger")
    parser.add_argument("--trigger-config", type=json.loads, default={})
    parser.add_argument("--connection", type=json.loads, default={})
    parser.add_argument("--provider", default="", help="provider name expected in sessions")
    parser.add_argument("--flow-listen", help="HOST:PORT of the Flow-side stand-in")
    parser.add_argument("--flow-url", help="URL of the stand-in as the provider sees it")
    parser.add_argument("--wait-s", type=float, default=10.0)
    parser.add_argument("--context-key", help="P-256 private key (PEM) the provider trusts")
    parser.add_argument("--context-issuer", default="urn:papaia:flow:conformance")
    parser.add_argument("--context-audience", default="")
    parser.add_argument("--context-kid", default="conformance")
    parser.add_argument("--context-jwks-out", help="write the public JWKS of the test key")
    parser.add_argument(
        "--run-context",
        type=json.loads,
        default={},
        help="values of the run context (JSON object) for a provider that declares it",
    )
    args = parser.parse_args(argv)
    levels = args.level or ["core"]
    if FLOW_LEVELS & set(levels) and not args.flow_listen:
        parser.error("the levels async, back_channel and stream need --flow-listen")
    signer = _context_signer(parser, args)
    if "context" in levels and (signer is None or not args.context_audience):
        parser.error("the level context needs --context-key and --context-audience")
    target = Target(
        action=args.action,
        input=args.input,
        invalid_input=args.invalid_input,
        trigger=args.trigger,
        trigger_config=args.trigger_config,
        connection=args.connection,
        wait_s=args.wait_s,
        context=signer,
        context_audience=args.context_audience,
        run_context=args.run_context,
    )

    async def go() -> Report:
        flow: FlowStub | None = None
        server: uvicorn.Server | None = None
        serving: asyncio.Task[None] | None = None
        if args.flow_listen:
            host, _, port = args.flow_listen.rpartition(":")
            flow = FlowStub(args.provider, args.trigger, args.trigger_config)
            server = uvicorn.Server(
                uvicorn.Config(
                    flow.app(),
                    host=host,
                    port=int(port),
                    log_level="warning",
                    timeout_keep_alive=KEEP_ALIVE_SECONDS,
                )
            )
            serving = asyncio.create_task(server.serve())
        try:
            async with httpx.AsyncClient(base_url=args.url, timeout=30) as http:
                return await run_suite(
                    http, target, levels, flow, args.flow_url or f"http://{args.flow_listen}"
                )
        finally:
            if server is not None and serving is not None:
                server.should_exit = True
                await serving

    report = asyncio.run(go())
    print(json.dumps(report.as_dict(), indent=2))
    return 0 if report.passed else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
