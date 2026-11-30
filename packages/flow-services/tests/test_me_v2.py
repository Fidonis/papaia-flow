"""The module API of the personal area in version 2 of its contract (FL-28,
D-08; FLO-41, PLT-57; ADR 0142).

The kit's ``me-v2`` suite drives flow-api over ASGI with tokens the API
trusts; the other cases cover what the suite leaves to the module: the
deletion of the own notifications with its receipt and its entry in the
block protocol, the summary by declared category, the refusal of service
tokens and foreign audiences, the audit entry of a settings write and that
a change made in Flow shows in the personal area and back.

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from jsonschema import Draft202012Validator
from papaia_kit._resources import schemas_dir
from papaia_kit.conformance import MeTarget, run_me_v2_suite
from papaia_kit.conformance.me_v2 import DECLARATION_SCHEMA
from services_support import PSEUDONYMS
from test_oidc import token

from papaia_flow_services import blocklog, me_settings, platform_audit
from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.problems import ApiError

ADDON = Path(__file__).resolve().parents[3] / "deploy" / "papaia-addon"
DECLARATION = yaml.safe_load((ADDON / "papaia-app.yaml").read_text())["personal_settings"]
SETTINGS = PREFIX + "/me/settings"
ERASE = PREFIX + "/me/data/notifications/erase"
SUMMARY = PREFIX + "/me/data/summary"
SCHEMA = json.loads((schemas_dir() / DECLARATION_SCHEMA).read_text(encoding="utf-8"))
ANNA = "P-anna"
GROUP = {"channels": [], "mute_info": False, "locale": "de", "quiet_hours": False, "digest": "off"}


def _shape(value: object, definition: str) -> list[str]:
    schema = {
        "$schema": SCHEMA["$schema"],
        "$defs": SCHEMA["$defs"],
        "$ref": f"#/$defs/{definition}",
    }
    return [e.message for e in Draft202012Validator(schema).iter_errors(value)]


@dataclass(frozen=True)
class _Reply:
    """What the suite reads of an answer."""

    status: int
    headers: Mapping[str, str]
    body: bytes

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError:
            return None

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").partition(";")[0].strip().lower()


class AsgiHttp:
    """The suite's HTTP, sent to the rig's ASGI client on the loop of the test."""

    def __init__(self, client: httpx.AsyncClient, loop: asyncio.AbstractEventLoop) -> None:
        self.client = client
        self.loop = loop

    def send(
        self,
        method: str,
        url: str,
        body: bytes | None,
        headers: Mapping[str, str],
        timeout: float,  # noqa: ASYNC109 - the suite's signature
    ) -> _Reply:
        path = httpx.URL(url).raw_path.decode()
        sent = self.client.request(method, path, content=body, headers=dict(headers))
        answer = asyncio.run_coroutine_threadsafe(sent, self.loop).result(timeout)
        lowered = {k.lower(): v for k, v in answer.headers.items()}
        return _Reply(answer.status_code, lowered, answer.content)


class RigTokens:
    """Person tokens of the rig's issuer, in the claims the kit issuer writes."""

    def token(
        self, *, sub: str, azp: str, aud: str | list[str], roles: Any, auth_age: int = 0
    ) -> str:
        return token(
            sub=sub,
            person_id=sub,
            azp=azp,
            aud=aud,
            realm_access={"roles": list(roles)},
            kc_groups=[],
            auth_time=int(time.time()) - auth_age,
        )


def _headers(sub: str = "anna", *, fresh: bool = True, key: bool = True) -> dict[str, str]:
    return auth(
        "flow-user",
        sub=sub,
        groups=(),
        key=str(uuid.uuid4()) if key else None,
        auth_time=time.time() if fresh else time.time() - 600,
    )


async def _delivery(r: ApiRig, person: str, run_id: int = 1) -> int:
    """A notification of a run delivered to ``person``."""
    now = dt.datetime.now(dt.UTC)
    notification = await r.env.pool.fetchval(
        "INSERT INTO flow_api.notifications (dedup_key, kind, run_id, step, workflow, folder,"
        " data_class, urgency, subject, recipients, created_at)"
        " VALUES ($1, 'step', $2, 'tell', 'asking', 'demo', 'internal', 'info', 'Hallo', 1, $3)"
        " RETURNING id",
        f"k-{person}-{run_id}",
        run_id,
        now,
    )
    delivery: int = await r.env.pool.fetchval(
        "INSERT INTO flow_api.notification_deliveries (notification_id, person_id, channel, mode,"
        " state, not_before, created_at, updated_at)"
        " VALUES ($1, $2, 'mail', 'full', 'sent', $3, $3, $3) RETURNING id",
        notification,
        person,
        now,
    )
    return delivery


async def _deliveries(r: ApiRig, person: str) -> int:
    count: int = await r.env.pool.fetchval(
        "SELECT count(*) FROM flow_api.notification_deliveries WHERE person_id = $1", person
    )
    return count


async def _chain(r: ApiRig, action: str) -> list[dict[str, Any]]:
    rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    return [b for b in (json.loads(x["body"]) for x in rows) if b["action"] == action]


def test_the_kit_me_v2_suite_passes_against_flow_api(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _delivery(r, ANNA)
            target = MeTarget(
                url="http://127.0.0.1" + SETTINGS,
                declaration=DECLARATION,
                tokens=RigTokens(),
                audience="flow",
                subject=ANNA,
                roles=("flow-user",),
            )
            http = AsgiHttp(r.http, asyncio.get_running_loop())
            result = await asyncio.to_thread(run_me_v2_suite, target, http=http)  # type: ignore[arg-type]
            failed = {c.name: c.failures for c in result.cases if c.failures}
            assert failed == {}
            names = {c.name for c in result.cases}
            assert {"read", "idempotency", "fresh-login", "deletion-receipt"} <= names
            # Nothing was left out as not applicable: Flow serves every case.
            assert not [k for k, _ in result.properties if k.startswith("not_applicable.")]

    run(body())


def test_the_person_erases_own_notifications_with_a_receipt(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _delivery(r, ANNA, 1)
            await _delivery(r, ANNA, 2)
            await _delivery(r, "P-bea", 3)
            stale = await r.http.post(ERASE, json={}, headers=_headers(fresh=False))
            assert (stale.status_code, stale.json()["code"]) == (403, "step_up_required")
            assert stale.json()["max_age"] == 300  # noqa: PLR2004
            assert stale.headers["cache-control"] == "no-store"
            odd = await r.http.post(ERASE, json={"runs": [1]}, headers=_headers())
            assert (odd.status_code, odd.json()["code"]) == (400, "malformed_request")
            assert await _deliveries(r, ANNA) == 2  # noqa: PLR2004
            headers = _headers()
            done = await r.http.post(ERASE, json={}, headers=headers)
            assert done.status_code == 200, done.text
            receipt = done.json()
            assert _shape(receipt, "erasure_receipt") == []
            assert (receipt["mode"], receipt["state"], receipt["deleted"]) == ("self", "done", 2)
            assert done.headers["cache-control"] == "no-store"
            # Only the caller's deliveries go; the notification of the run stays with it.
            assert (await _deliveries(r, ANNA), await _deliveries(r, "P-bea")) == (0, 1)
            again = await r.http.post(ERASE, json={}, headers=headers)
            assert (again.status_code, again.json()) == (200, receipt)
            # The receipt is kept in the chain and copied to the block protocol,
            # so a restore deletes the deliveries again (SE-66).
            [entry] = await _chain(r, "person.notifications_erased")
            assert entry["object"] == ANNA
            assert entry["detail"]["receipt_id"] == receipt["receipt_id"]
            assert entry["detail"]["operation_id"] == receipt["operation_id"]
            assert "Hallo" not in json.dumps(entry)
            assert "person.notifications_erased" in blocklog.BLOCK_ACTIONS
            await _delivery(r, ANNA, 4)  # as if restored from an older backup
            restore = blocklog.Restore(
                r.env.pool, r.env.layer, r.api.access, blocklog.BlockLog(Path("/nonexistent"))
            )
            await restore._apply(entry)  # noqa: SLF001 - the step of the restore
            assert await _deliveries(r, ANNA) == 0
            row = platform_audit.submission(
                "person.notifications_erased",
                object_kind="person",
                object_id=ANNA,
                actor=ANNA,
                writer="flow-control",
            )
            assert row["effect"] == "delete"

    run(body())


def test_the_summary_names_the_declared_categories_without_content(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            control = r.api.control
            assert isinstance(control, LocalControl)
            control.pseudonyms = PSEUDONYMS
            await _delivery(r, ANNA)
            got = await r.http.get(SUMMARY, headers=_headers(key=False))
            assert got.status_code == 200, got.text
            doc = got.json()
            assert _shape(doc, "summary_response") == []
            declared = [c["id"] for c in DECLARATION["data"]["categories"]]
            assert [c["id"] for c in doc["categories"]] == declared
            counts = {c["id"]: c["count"] for c in doc["categories"]}
            assert counts["notifications"] == 1
            assert "Hallo" not in got.text
            for category in doc["categories"]:
                assert set(category["purpose"]) == set(category["retention"]) == {"de", "en"}

    run(body())


def test_service_tokens_and_foreign_audiences_are_refused(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            service = auth("flow-user", sub="svc", person="")
            for path in (SETTINGS, SUMMARY, SETTINGS + "/deputies/items"):
                got = await r.http.get(path, headers=service)
                assert (got.status_code, got.json()["code"]) == (403, "forbidden"), path
                assert got.headers["content-type"] == "application/problem+json"
                assert got.headers["cache-control"] == "no-store"
                assert _shape(got.json(), "error") == []
            foreign = token(
                sub="anna",
                person_id=ANNA,
                aud=["papaia-studio-me"],
                realm_access={"roles": ["flow-user"]},
            )
            got = await r.http.get(SETTINGS, headers={"Authorization": "Bearer " + foreign})
            assert (got.status_code, got.json()["code"]) == (401, "unauthorized")
            assert _shape(got.json(), "error") == []

    run(body())


def test_a_settings_write_leaves_one_entry_with_the_keys_and_no_values(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            read = (await r.http.get(SETTINGS, headers=_headers(key=False))).json()
            etag = read["groups"]["notifications"]["etag"]
            headers = {**_headers(), "If-Match": etag}
            wanted = {**GROUP, "digest": "daily", "quiet_hours": True}
            done = await r.http.put(SETTINGS + "/notifications", json=wanted, headers=headers)
            assert done.status_code == 200, done.text
            result = done.json()
            assert _shape(result, "settings_write_result") == []
            assert done.headers["etag"] == result["etag"]
            [entry] = await _chain(r, "me.settings_replaced")
            assert (entry["object_kind"], entry["object"]) == ("me_group", "notifications")
            assert entry["detail"] == {
                "keys": ["digest", "quiet_hours"],
                "operation_id": result["operation_id"],
            }
            # The repeat of the same request answers the first answer and writes nothing.
            again = await r.http.put(SETTINGS + "/notifications", json=wanted, headers=headers)
            assert again.json() == result
            assert again.headers["etag"] == result["etag"]
            assert len(await _chain(r, "me.settings_replaced")) == 1

    run(body())


def test_a_change_in_flow_shows_in_me_and_a_change_in_me_in_flow(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            prefs = PREFIX + "/me/notification-preferences"
            changed = await r.http.put(prefs, json={"digest": "daily"}, headers=_headers())
            assert changed.status_code == 200, changed.text
            read = (await r.http.get(SETTINGS, headers=_headers(key=False))).json()
            group = read["groups"]["notifications"]
            assert group["values"]["digest"] == "daily"
            headers = {**_headers(), "If-Match": group["etag"]}
            body = {**group["values"], "digest": "off", "locale": "en"}
            done = await r.http.put(SETTINGS + "/notifications", json=body, headers=headers)
            assert done.status_code == 200, done.text
            seen = (await r.http.get(prefs, headers=_headers(key=False))).json()
            assert (seen["digest"], seen["locale"]) == ("off", "en")
            # Another person reads only their own values.
            theirs = (await r.http.get(SETTINGS, headers=_headers("bea", key=False))).json()
            assert theirs["groups"]["notifications"]["values"]["digest"] == "off"
            assert theirs["groups"]["notifications"]["values"]["locale"] == "de"

    run(body())


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (ApiError("FLOW-API-UNAUTHENTICATED", "wrong audience"), 401, "unauthorized"),
        (ApiError("FLOW-API-FORBIDDEN", "a person only"), 403, "forbidden"),
        (ApiError("FLOW-API-BODY-TOO-LARGE", "at most"), 400, "malformed_request"),
        (ApiError("FLOW-API-IDEMPOTENCY-KEY-REUSED", "k"), 409, "conflict"),
        (
            ApiError("FLOW-API-DELEGATION-REFUSED", "x", contract_code="not_allowed_now"),
            409,
            "not_allowed_now",
        ),
        (ApiError("FLOW-ME-SETTINGS-COLLECTION", "items"), 405, "not_allowed_now"),
        (ApiError("FLOW-ME-SETTINGS-STALE", "changed", etag='"a-1"'), 412, "stale"),
        (
            ApiError("FLOW-ME-STEP-UP-REQUIRED", "again", max_age=300, max_age_s=300),
            403,
            "step_up_required",
        ),
        (
            ApiError("FLOW-API-RATE-LIMITED", "slow", retry_after=3, contract_code="rate_limited"),
            429,
            "rate_limited",
        ),
    ],
)
def test_refusals_answer_in_the_error_shape_of_the_contract(
    error: ApiError, status: int, code: str
) -> None:

    answer = me_settings.contract_error_response(error, "c0a8-4e2f-91")
    doc = json.loads(bytes(answer.body))
    assert (answer.status_code, doc["code"], doc["status"]) == (status, code, status)
    assert doc["module_code"] == error.code
    assert doc["correlation_id"] == "c0a8-4e2f-91"
    assert answer.headers["cache-control"] == "no-store"
    assert answer.media_type == "application/problem+json"
    assert _shape(doc, "error") == []
