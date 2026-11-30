"""Mini flow-provider-test (AR-60), levels `core` and `pull`. Level `stream` is
exercised by the harness scenarios (session, leases, stale epoch, broker ack
after answer), because it needs a running Flow side.

Usage: uv run --locked python -m flowspike.conformance --url http://127.0.0.1:56513
The suite prepares its own fixture tables in the target database.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import httpx

from flowspike import common

ERROR_CLASSES = {"retryable", "rate_limited", "invalid_input", "auth", "forbidden",
                 "not_found", "conflict", "permanent", "unknown_outcome"}
RETRY_CLASSES = {"safe", "idempotent", "at_most_once"}
LICENSES = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "MPL-2.0", "EUPL-1.2",
            "AGPL-3.0-only", "AGPL-3.0-or-later", "GPL-3.0-only", "LGPL-3.0-only"}
SECRET_PROBE = "s3cr3t-probe-" + uuid.uuid4().hex[:8]
FIXTURE_ROWS = 600

# violation in the reference provider -> the check that must catch it
EXPECTED = {
    "missing_license": "manifest_license",
    "bad_retry_class": "manifest_retry_classes",
    "check_always_ok": "connections_check",
    "key_ignored": "idempotent_same_answer",
    "deadline_ignored": "deadline_respected",
    "cancel_ignored": "cancel",
    "unknown_error_class": "error_classes",
    "secret_echo": "no_secret_echo",
    "unstable_ids": "pull_stable_ids",
    "page_limit_ignored": "pull_limits",
}
VIOLATIONS = list(EXPECTED)


async def _fixture() -> None:
    conn = await asyncpg.connect(common.TARGET_DSN)
    await conn.execute(
        "CREATE TABLE IF NOT EXISTS flow_idempotency (key text PRIMARY KEY, response jsonb NOT NULL);"
        "DROP TABLE IF EXISTS conf_items, conf_orders;"
        "CREATE TABLE conf_items (id bigserial PRIMARY KEY, val text, version int NOT NULL DEFAULT 1);"
        "CREATE TABLE conf_orders (id bigserial PRIMARY KEY, ref text UNIQUE);"
    )
    await conn.executemany("INSERT INTO conf_items (val) VALUES ($1)",
                           [(f"c{i}",) for i in range(FIXTURE_ROWS)])
    await conn.close()


def _deadline(seconds: float) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()


def _call(c: httpx.Client, action: str, inp: dict[str, Any], key: str | None = None,
          execution: str | None = None, deadline_s: float = 10) -> dict[str, Any]:
    return dict(c.post(f"/v1/actions/{action}", json={
        "execution": execution or str(uuid.uuid4()), "idempotency_key": key or str(uuid.uuid4()),
        "deadline": _deadline(deadline_s), "input": inp}).json())


def manifest_license(c: httpx.Client) -> tuple[bool, Any]:
    lic = c.get("/v1/manifest").json().get("metadata", {}).get("license")
    return lic in LICENSES, lic


def manifest_retry_classes(c: httpx.Client) -> tuple[bool, Any]:
    acts = c.get("/v1/manifest").json()["spec"]["actions"]
    values = {a["name"]: a.get("retry") for a in acts}
    return all(v in RETRY_CLASSES for v in values.values()), values


def connections_check(c: httpx.Client) -> tuple[bool, Any]:
    good = c.post("/v1/connections:check", json={"connection": {"dsn": common.TARGET_DSN}}).json()
    bad_dsn = common.TARGET_DSN.replace("/target", "/no_such_db_conf")
    bad = c.post("/v1/connections:check", json={"connection": {"dsn": bad_dsn}}).json()
    ok = good.get("ok") is True and bad.get("ok") is False and bad.get("error") in ERROR_CLASSES
    return ok, {"valid": good, "invalid": bad}


def idempotent_same_answer(c: httpx.Client) -> tuple[bool, Any]:
    key = str(uuid.uuid4())
    sql = f"INSERT INTO conf_orders (ref) VALUES ('{uuid.uuid4()}')"
    first = _call(c, "execute", {"sql": sql}, key=key)
    second = _call(c, "execute", {"sql": sql}, key=key)
    return first == second and first.get("status") == "succeeded", [first, second]


def deadline_respected(c: httpx.Client) -> tuple[bool, Any]:
    t0 = time.monotonic()
    res = _call(c, "query", {"sql": "SELECT pg_sleep(6)"}, deadline_s=1)
    took = time.monotonic() - t0
    return took < 3 and res.get("error") == "retryable", {"took_s": round(took, 2), "result": res}  # noqa: PLR2004


def cancel(c: httpx.Client) -> tuple[bool, Any]:
    exe = str(uuid.uuid4())
    box: dict[str, Any] = {}

    def run() -> None:
        with httpx.Client(base_url=str(c.base_url), timeout=30) as c2:
            box["result"] = _call(c2, "query", {"sql": "SELECT pg_sleep(8)"}, execution=exe,
                                  deadline_s=20)

    t = threading.Thread(target=run)
    t0 = time.monotonic()
    t.start()
    time.sleep(1)
    c.post(f"/v1/executions/{exe}:cancel")
    t.join(timeout=15)
    took = time.monotonic() - t0
    res = box.get("result", {})
    return res.get("status") == "cancelled" and took < 4, {"took_s": round(took, 2), "result": res}  # noqa: PLR2004


def error_classes(c: httpx.Client) -> tuple[bool, Any]:
    cases = {
        "syntax": ("execute", "INSERT INTO conf_orders VALUES (", "invalid_input"),
        "missing_table": ("query", "SELECT * FROM conf_missing_table", "not_found"),
        "duplicate": ("execute", "INSERT INTO conf_orders (id, ref) VALUES (1, 'a'), (1, 'b')",
                      "conflict"),
    }
    seen = {}
    for name, (action, sql, want) in cases.items():
        res = _call(c, action, {"sql": sql})
        seen[name] = res.get("error")
        if res.get("error") not in ERROR_CLASSES or res.get("error") != want:
            return False, seen
    return True, seen


def no_secret_echo(c: httpx.Client) -> tuple[bool, Any]:
    dsn = common.TARGET_DSN.replace("spike-only-local", SECRET_PROBE)
    text = c.post("/v1/connections:check", json={"connection": {"dsn": dsn}}).text
    text += json.dumps(_call(c, "query", {"sql": f"SELECT '{SECRET_PROBE}'::int"}))
    return SECRET_PROBE not in text, {"probe_in_answer": SECRET_PROBE in text}


def _poll(c: httpx.Client, position: str | None, max_events: int) -> dict[str, Any]:
    return dict(c.post("/v1/triggers/new_rows:poll", json={
        "config": {"table": "conf_items"}, "position": position, "max_events": max_events}).json())


def pull_stable_ids(c: httpx.Client) -> tuple[bool, Any]:
    a = _poll(c, None, 50)
    b = _poll(c, None, 50)
    ids_a = [e["id"] for e in a["events"]]
    ids_b = [e["id"] for e in b["events"]]
    nxt = _poll(c, a["position"], 50)
    overlap = set(ids_a) & {e["id"] for e in nxt["events"]}
    return ids_a == ids_b and not overlap and len(ids_a) == 50, {  # noqa: PLR2004
        "same_ids": ids_a == ids_b, "overlap_next_page": len(overlap)}


def pull_limits(c: httpx.Client) -> tuple[bool, Any]:
    page = _poll(c, None, common.POLL_PAGE)
    small = _poll(c, None, 10)
    size = len(page["events"])
    pos = len(page["position"] or "")
    ok = size <= common.POLL_PAGE and len(small["events"]) <= 10 and pos <= common.POSITION_MAX  # noqa: PLR2004
    return ok, {"page": size, "page_for_10": len(small["events"]), "position_bytes": pos,
                "more": page["more"]}


CHECKS: dict[str, tuple[str, Callable[[httpx.Client], tuple[bool, Any]]]] = {
    "manifest_license": ("core", manifest_license),
    "manifest_retry_classes": ("core", manifest_retry_classes),
    "connections_check": ("core", connections_check),
    "idempotent_same_answer": ("core", idempotent_same_answer),
    "deadline_respected": ("core", deadline_respected),
    "cancel": ("core", cancel),
    "error_classes": ("core", error_classes),
    "no_secret_echo": ("core", no_secret_echo),
    "pull_stable_ids": ("pull", pull_stable_ids),
    "pull_limits": ("pull", pull_limits),
}


def run_suite(url: str, levels: tuple[str, ...] = ("core", "pull")) -> dict[str, Any]:
    asyncio.run(_fixture())
    report: dict[str, Any] = {}
    with httpx.Client(base_url=url, timeout=30) as c:
        for name, (level, fn) in CHECKS.items():
            if level not in levels:
                continue
            try:
                ok, detail = fn(c)
            except Exception as exc:  # noqa: BLE001 - a crash is a failed check
                ok, detail = False, repr(exc)
            report[name] = {"level": level, "pass": ok, "detail": detail}
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default=common.SQL_PROVIDER)
    parser.add_argument("--levels", default="core,pull")
    args = parser.parse_args()
    report = run_suite(args.url, tuple(args.levels.split(",")))
    print(json.dumps(report, indent=2, default=str))
    raise SystemExit(0 if all(r["pass"] for r in report.values()) else 1)


if __name__ == "__main__":
    main()
