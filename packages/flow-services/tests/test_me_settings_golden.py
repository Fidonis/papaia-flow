"""Recorded answers of the module API of the personal area (contract v2,
ADR 0124, ADR 0142).

The settings area replays these files in its own tests, so a change of a
shape breaks a test on both sides. The routes run for real: the API over
ASGI on the test database, tokens signed with the test key. Values that
change from run to run are replaced by placeholders (``README.md`` next to
the files). Regenerate after an intended change with::

    FLOW_UPDATE_GOLDEN=1 FLOW_TEST_DSN=... uv run pytest \\
        packages/flow-services/tests/test_me_settings_golden.py

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from services_support import PSEUDONYMS
from test_me_settings import ITEMS, PERSONS, SETTINGS, _bind, _channels, _day, _people
from test_run_delegation_db import OFFLINE, SEALER, _reset

from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.run_delegation import Limits, RunDelegations

GOLDEN = Path(__file__).parent / "golden" / "personal-settings"
UPDATE = os.environ.get("FLOW_UPDATE_GOLDEN") == "1"
FILES = (
    "get.json",
    "get-401.json",
    "put-200.json",
    "put-422.json",
    "put-412.json",
    "put-428.json",
    "items.json",
    "item-create-201.json",
    "item-create-409-conflict.json",
    "item-create-403-step-up.json",
    "item-renew-201.json",
    "item-end-200.json",
    "persons.json",
    "persons-400.json",
    "summary.json",
    "delegations.json",
    "delegation-get.json",
    "delegation-revoke-404.json",
    "delegation-revoke-200.json",
)
# The delegations are recorded under a fixed clock: their times are values.
GRANTED = dt.datetime(2026, 11, 2, 9, 0, tzinfo=dt.UTC)
_ETAG = re.compile(r'^"[0-9a-f]{32}"$')
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_OPERATION = re.compile(r"^op-[0-9a-f]{16}$")
_ID_KEYS = ("correlation_id",)
RECORDED_HEADERS = ("content-type", "cache-control", "etag", "retry-after", "location")
SENT_HEADERS = ("if-match", "idempotency-key")


class Recorder:
    """Sends requests as one person and keeps each exchange under a name."""

    def __init__(self, rig: ApiRig) -> None:
        self.rig = rig
        self.exchanges: dict[str, dict[str, Any]] = {}
        self.items: list[str] = []

    async def send(  # noqa: PLR0913 - the parts of one exchange
        self,
        name: str,
        method: str,
        path: str,
        body: Any = None,
        *,
        sent: dict[str, str] | None = None,
        fresh: bool = False,
        anonymous: bool = False,
    ) -> httpx.Response:
        sent = dict(sent or {})
        who: dict[str, Any] = {"sub": "anna", "groups": ()}
        if fresh:
            who["auth_time"] = time.time()
        # An author: the default folder offers folders to create workflows in (ADR 0210).
        headers = ({} if anonymous else auth("flow-user", "flow-author", **who)) | sent
        answer = await self.rig.http.request(method, path, json=body, headers=headers)
        request: dict[str, Any] = {"method": method, "path": path}
        if sent:
            request["headers"] = {k.lower(): v for k, v in sent.items()}
        if body is not None:
            request["body"] = body
        self.exchanges[name] = {
            "request": request,
            "status": answer.status_code,
            "headers": {h: answer.headers[h] for h in RECORDED_HEADERS if h in answer.headers},
            "body": answer.json(),
        }
        return answer

    def item(self, answer: httpx.Response) -> dict[str, Any]:
        found: dict[str, Any] = answer.json()["item"]
        self.items.append(str(found["id"]))
        return found


def _today() -> dt.date:
    return dt.datetime.now(dt.UTC).date()


def normalise(value: Any, items: list[str]) -> Any:
    """Placeholders for what changes between runs: tags, days, item ids."""
    if isinstance(value, dict):
        return {
            k: f"<{k.replace('_', '-')}>" if k in _ID_KEYS else normalise(v, items)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [normalise(v, items) for v in value]
    if not isinstance(value, str):
        return value
    if _ETAG.match(value) or _OPERATION.match(value):
        return '"<etag>"' if _ETAG.match(value) else "<operation-id>"
    if _DAY.match(value):
        return f"<today{(dt.date.fromisoformat(value) - _today()).days:+d}>"
    names = {item: f"<item-{index}>" for index, item in enumerate(items, start=1)}
    # An item id is a whole value or a whole segment of a path, nothing else.
    return "/".join(names.get(part, part) for part in value.split("/"))


async def record(r: ApiRig) -> dict[str, Any]:
    control = r.api.control
    assert isinstance(control, LocalControl)
    control.pseudonyms = PSEUDONYMS
    await _people(r)
    await _channels(r)
    await _bind(r, "P-anna", "/sales")
    rec = Recorder(r)
    got = await rec.send("get.json", "GET", SETTINGS)
    await rec.send("get-401.json", "GET", SETTINGS, anonymous=True)
    first = got.json()["groups"]["notifications"]["etag"]
    group = SETTINGS + "/notifications"
    values = {
        "channels": ["mail"],
        "mute_info": False,
        "locale": "de",
        "quiet_hours": True,
        "digest": "daily",
    }
    put = {"Idempotency-Key": "golden-put-428"}
    await rec.send("put-428.json", "PUT", group, values, sent=put)
    put = {"If-Match": first, "Idempotency-Key": "golden-put-200"}
    saved = await rec.send("put-200.json", "PUT", group, values, sent=put)
    put = {"If-Match": first, "Idempotency-Key": "golden-put-412"}
    await rec.send("put-412.json", "PUT", group, values, sent=put)
    current = saved.json()["etag"]
    wrong = {"channels": ["fax"], "mute_info": "no", "locale": "de", "quiet_hours": True}
    # "digest" is missing: required.
    put = {"If-Match": current, "Idempotency-Key": "golden-put-422"}
    await rec.send("put-422.json", "PUT", group, wrong, sent=put)

    deputy = {"delegate": "P-xaver", "folder": "/sales", "until": _day(14)}
    key = {"Idempotency-Key": "golden-create"}
    await rec.send("item-create-403-step-up.json", "POST", ITEMS, deputy, sent=key)
    made = rec.item(
        await rec.send(
            "item-create-201.json",
            "POST",
            ITEMS,
            deputy,
            sent={"Idempotency-Key": "golden-create-fresh"},
            fresh=True,
        )
    )
    # The same key with another request: a conflict of the contract.
    await rec.send(
        "item-create-409-conflict.json",
        "POST",
        ITEMS,
        {**deputy, "until": _day(3)},
        sent={"Idempotency-Key": "golden-create-fresh"},
        fresh=True,
    )
    await rec.send("items.json", "GET", ITEMS)
    renewed = rec.item(
        await rec.send(
            "item-renew-201.json",
            "POST",
            f"{ITEMS}/{made['id']}/renew",
            {"until": _day(30)},
            sent={"If-Match": made["etag"], "Idempotency-Key": "golden-renew"},
            fresh=True,
        )
    )
    await rec.send(
        "item-end-200.json",
        "POST",
        f"{ITEMS}/{renewed['id']}/end",
        {},
        sent={"If-Match": renewed["etag"], "Idempotency-Key": "golden-end"},
    )
    await rec.send("persons.json", "GET", PERSONS + "?q=xa")
    await rec.send("persons-400.json", "GET", PERSONS + "?q=x")
    await rec.send("summary.json", "GET", PREFIX + "/me/data/summary")
    await record_delegations(r, rec)
    recorded: dict[str, Any] = normalise(rec.exchanges, rec.items)
    return recorded


async def record_delegations(r: ApiRig, rec: Recorder) -> None:
    """Anna lists her delegation, reads it, fails on Bea's and revokes her own
    in the form per purpose the personal area sends (ADR 0137, ADR 0139)."""
    control = r.api.control
    assert isinstance(control, LocalControl)
    await _reset(r.env.dsn)
    store = RunDelegations(r.env.pool, SEALER, Limits(), lambda: GRANTED)
    control.delegations = store
    signed_in = GRANTED.timestamp() - 30
    mine = await store.grant("P-anna", OFFLINE, auth_time=signed_in)
    theirs = await store.grant("P-bea", "offline-material-of-bea", auth_time=signed_in)
    rec.items += [str(mine.delegation_id), str(theirs.delegation_id)]
    mine_path = f"{PREFIX}/me/delegations/{mine.delegation_id}"
    await rec.send("delegations.json", "GET", PREFIX + "/me/delegations")
    await rec.send("delegation-get.json", "GET", mine_path)
    await rec.send(
        "delegation-revoke-404.json",
        "DELETE",
        f"{PREFIX}/me/delegations/{theirs.delegation_id}/flow.run",
        sent={"Idempotency-Key": "golden-revoke-other"},
    )
    await rec.send(
        "delegation-revoke-200.json",
        "DELETE",
        mine_path + "/flow.run",
        sent={"Idempotency-Key": "golden-revoke"},
    )


def test_the_recorded_answers_are_the_ones_flow_gives(dsn: str) -> None:  # noqa: F811
    async def body() -> dict[str, Any]:
        async with api_rig(dsn) as r:
            return await record(r)

    exchanges = run(body())
    assert sorted(exchanges) == sorted(FILES)
    if UPDATE:
        GOLDEN.mkdir(parents=True, exist_ok=True)
        for name, exchange in exchanges.items():
            text = json.dumps(exchange, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
            (GOLDEN / name).write_text(text, encoding="utf-8")
    on_disk = sorted(p.name for p in GOLDEN.glob("*.json"))
    assert on_disk == sorted(FILES), "golden files and recorded exchanges differ"
    for name, exchange in exchanges.items():
        kept = json.loads((GOLDEN / name).read_text(encoding="utf-8"))
        assert exchange == kept, f"{name} changed; review and regenerate with FLOW_UPDATE_GOLDEN=1"
