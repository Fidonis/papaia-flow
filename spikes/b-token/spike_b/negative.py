"""Negative cases and RR2 (part 5.3 b, steps 5 and 6).

T-27 exchange beyond the subject token, T-04 token at the wrong target,
T-29 foreign pool / foreign client / flow-api reading the token table,
T-24 + T-74 caller section longer than the remaining lifetime (needs workers),
RR2 access token from an offline session as subject token.

Run (control, workers and targets running): python -m spike_b.negative
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from spike_b.common import (
    ACCESS_TOKEN_TYPE,
    CONTROL_URL,
    KC,
    KEYS,
    REALM,
    ROOT,
    TARGETS,
    TOKEN_EXCHANGE,
    TOKEN_URL,
    audiences,
    claims,
    client_auth,
    env,
    pool_secrets,
)
from spike_b.setup_realm import admin_token, toggle_policy

DEST = ROOT.parent.parent / "docs" / "m0" / "raw" / "b"
PASSWORD = (KEYS / "user-password").read_text()


def sign_in(c: httpx.Client, person: str, scope: str) -> dict[str, Any]:
    r = c.post(
        TOKEN_URL,
        data={
            "grant_type": "password",
            "client_id": "librechat",
            "username": person,
            "password": PASSWORD,
            "scope": scope,
        },
    )
    r.raise_for_status()
    return dict(r.json())


def exchange(c: httpx.Client, subject: str, client: str = "flow", **kw: str) -> httpx.Response:
    return c.post(
        TOKEN_URL,
        data={
            "grant_type": TOKEN_EXCHANGE,
            "subject_token": subject,
            "subject_token_type": ACCESS_TOKEN_TYPE,
            "requested_token_type": ACCESS_TOKEN_TYPE,
            **client_auth(client),
            **kw,
        },
    )


def summary(r: httpx.Response) -> dict[str, Any]:
    body = r.json()
    if r.status_code == 200 and "access_token" in body:
        cl = claims(body["access_token"])
        return {
            "status": 200,
            "aud": audiences(cl),
            "scope": cl.get("scope"),
            "lifetime_s": cl["exp"] - cl["iat"],
        }
    return {
        "status": r.status_code,
        "error": body.get("error"),
        "description": body.get("error_description"),
    }


def t27(c: httpx.Client) -> dict[str, Any]:
    subject = sign_in(c, "person01", "openid target-a target-b")["access_token"]
    res: dict[str, Any] = {"subject_aud": audiences(claims(subject))}
    res["allowed: audience=target-a scope=target-a"] = summary(
        exchange(c, subject, audience="target-a", scope="target-a")
    )
    res["T-27 scope target-c (not in subject)"] = summary(
        exchange(c, subject, audience="target-a", scope="target-c")
    )
    res["T-27 audience target-c (not in subject)"] = summary(
        exchange(c, subject, audience="target-c", scope="target-c")
    )
    res["T-27 audience target-c, no scope"] = summary(exchange(c, subject, audience="target-c"))
    # Counter-check: the same requests with the downscoping policy disabled
    # show what the executor prevents.
    toggle_policy(False)
    try:
        res["policy OFF: audience target-c scope target-c"] = summary(
            exchange(c, subject, audience="target-c", scope="target-c")
        )
        res["policy OFF: audience target-a scope target-c"] = summary(
            exchange(c, subject, audience="target-a", scope="target-c")
        )
    finally:
        toggle_policy(True)
    res["policy restored: audience target-a scope target-c"] = summary(
        exchange(c, subject, audience="target-a", scope="target-c")
    )
    return res


def t04(c: httpx.Client) -> dict[str, Any]:
    subject = sign_in(c, "person02", "openid target-a target-b")["access_token"]
    tok_a = exchange(c, subject, audience="target-a", scope="target-a").json()["access_token"]

    def call(target: str, token: str) -> dict[str, Any]:
        r = c.get(f"{TARGETS[target]}/resource", headers={"Authorization": f"Bearer {token}"})
        return {"status": r.status_code, "body": r.json().get("error", "ok")}

    return {
        "exchanged(target-a) at target-a": call("target-a", tok_a),
        "T-04 exchanged(target-a) at target-b": call("target-b", tok_a),
        # Finding: the subject token carries every target audience (SE-52), so
        # it is itself accepted by the targets; it must never leave flow-control.
        "subject token at target-a": call("target-a", subject),
    }


def t29(c: httpx.Client) -> dict[str, Any]:
    pools = pool_secrets()
    res: dict[str, Any] = {}
    r = c.post(
        f"{CONTROL_URL}/lease",
        headers={"Authorization": f"Bearer {pools['fetch']}"},
        json={"pool": "exec", "worker": "intruder", "max": 1},
    )
    res["T-29 fetch-pool worker asks for exec steps"] = r.status_code
    r = c.post(
        f"{CONTROL_URL}/lease",
        headers={"Authorization": f"Bearer {pools['fetch']}"},
        json={"pool": "fetch", "worker": "intruder", "run_id": str(uuid.uuid4())},
    )
    res["T-29 worker asks for a specific foreign step"] = r.status_code
    r = c.post(
        f"{CONTROL_URL}/complete",
        headers={"Authorization": f"Bearer {pools['fetch']}"},
        json={"lease_id": str(uuid.uuid4()), "outcome": "ok"},
    )
    res["T-29 completion of a lease the pool does not hold"] = r.status_code
    subject = sign_in(c, "person03", "openid target-a target-b")["access_token"]
    res["T-29 foreign client other-pool exchanges the subject token"] = summary(
        exchange(c, subject, client="other-pool", audience="target-a", scope="target-a")
    )
    pw = env()["SPIKE_B_DB_PASSWORD"]
    del pw
    for table in ("section_tokens", "security_events", "runs"):
        out = subprocess.run(
            [
                "docker",
                "compose",
                "-p",
                "flow-spike-b",
                "exec",
                "-T",
                "-e",
                "PGPASSWORD=flow_api_spike_only",
                "db",
                "psql",
                "-h",
                "127.0.0.1",
                "-U",
                "flow_api",
                "-d",
                "flow",
                "-Atc",
                f"SELECT count(*) FROM {table}",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        res[f"T-29 flow_api role reads {table}"] = (
            out.stdout.strip() if out.returncode == 0 else out.stderr.strip().splitlines()[-1]
        )
    out = subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            "flow-spike-b",
            "exec",
            "-T",
            "db",
            "psql",
            "-U",
            "flow_owner",
            "-d",
            "flow",
            "-Atc",
            "SELECT kind, count(*) FROM security_events GROUP BY kind ORDER BY kind",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    res["security_events"] = out.stdout.strip().splitlines()
    out = subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            "flow-spike-b",
            "exec",
            "-T",
            "db",
            "psql",
            "-U",
            "flow_owner",
            "-d",
            "flow",
            "-Atc",
            "SELECT relpersistence FROM pg_class WHERE relname = 'section_tokens'",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    res["section_tokens relpersistence (u = UNLOGGED)"] = out.stdout.strip()
    return res


async def t74() -> dict[str, Any]:
    """Chat start with about 2 min remaining lifetime, caller section 3 x 60 s."""
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(
            TOKEN_URL,
            data={
                "grant_type": "password",
                "client_id": "librechat",
                "username": "person04",
                "password": PASSWORD,
                "scope": "openid target-a target-b",
            },
        )
        subject = r.json()["access_token"]
        exp = claims(subject)["exp"]
        await asyncio.sleep(max(0.0, exp - 120 - time.time()))
        run_id = uuid.uuid4()
        handed = time.time()
        steps = [
            {"mode": "caller", "audience": a, "duration": 60.0}
            for a in ("target-a", "target-b", "target-a")
        ]
        steps.append({"mode": "service", "audience": "target-b", "duration": 5.0})
        await c.post(
            f"{CONTROL_URL}/runs",
            headers={"Authorization": f"Bearer {env()['SPIKE_B_API_SECRET']}"},
            json={
                "run_id": str(run_id),
                "cut": "t74",
                "person": "person04",
                "subject_token": subject,
                "steps": steps,
            },
        )
        state = "running"
        while state == "running":
            await asyncio.sleep(2)
            body = (await c.get(f"{CONTROL_URL}/runs/{run_id}")).json()
            state = body["state"]
        ended = time.time() - handed
        # Keycloak side: an expired subject token can no longer be exchanged.
        await asyncio.sleep(max(0.0, exp + 5 - time.time()))
        data = {
            "grant_type": TOKEN_EXCHANGE,
            "subject_token": subject,
            "subject_token_type": ACCESS_TOKEN_TYPE,
            "requested_token_type": ACCESS_TOKEN_TYPE,
            "audience": "target-a",
            "scope": "target-a",
            **client_auth("flow"),
        }
        expired = summary(await c.post(TOKEN_URL, data=data))
        del subject
        sql = (
            "SELECT idx, mode, state, coalesce(outcome,'') FROM steps "
            f"WHERE run_id = '{run_id}' ORDER BY idx"
        )
        out = await asyncio.to_thread(
            subprocess.run,
            [
                "docker",
                "compose",
                "-p",
                "flow-spike-b",
                "exec",
                "-T",
                "db",
                "psql",
                "-U",
                "flow_owner",
                "-d",
                "flow",
                "-Atc",
                sql,
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        return {
            "remaining_at_handover_s": round(exp - handed, 1),
            "state": state,
            "reason": body.get("reason"),
            "ended_after_s": round(ended, 1),
            "steps": out.stdout.strip().splitlines(),
            "exchange of the expired subject token (5 s after exp)": expired,
        }


def rr2(c: httpx.Client) -> dict[str, Any]:
    res: dict[str, Any] = {}
    grant = sign_in(c, "person05", "openid offline_access target-a target-b")
    rt = claims(grant["refresh_token"])
    res["refresh token typ"] = rt.get("typ")
    res["exchange of access token issued with the offline grant"] = summary(
        exchange(c, grant["access_token"], audience="target-a", scope="target-a")
    )
    # End the online session; only the offline session remains.
    admin = {"Authorization": f"Bearer {admin_token(c)}"}
    base = f"{KC}/admin/realms/{REALM}"
    uid = c.get(
        f"{base}/users", params={"username": "person05", "exact": "true"}, headers=admin
    ).json()[0]["id"]
    # Log the person out of all online sessions (offline sessions stay).
    res["logout of all online sessions"] = c.post(
        f"{base}/users/{uid}/logout", headers=admin
    ).status_code
    clients = c.get(f"{base}/clients", params={"clientId": "librechat"}, headers=admin).json()
    off = c.get(f"{base}/users/{uid}/offline-sessions/{clients[0]['id']}", headers=admin).json()
    res["offline sessions left"] = len(off)
    online = c.get(f"{base}/users/{uid}/sessions", headers=admin).json()
    res["online sessions left"] = len(online)
    r = c.post(
        TOKEN_URL,
        data={
            "grant_type": "refresh_token",
            "client_id": "librechat",
            "refresh_token": grant["refresh_token"],
        },
    )
    res["refresh with offline token"] = r.status_code
    if r.status_code == 200:
        at = r.json()["access_token"]
        res["access token from offline session: aud"] = audiences(claims(at))
        res["RR2: exchange of access token from offline session"] = summary(
            exchange(c, at, audience="target-a", scope="target-a")
        )
    return res


def main() -> None:
    DEST.mkdir(parents=True, exist_ok=True)
    results: dict[str, Any] = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    if sys.argv[1:] == ["rr2"]:
        with httpx.Client(timeout=30) as c:
            results["RR2"] = rr2(c)
        Path(DEST / "rr2.json").write_text(json.dumps(results, indent=2) + "\n")
        print(json.dumps(results, indent=2))
        return
    with httpx.Client(timeout=30) as c:
        results["T-27"] = t27(c)
        results["T-04"] = t04(c)
        results["T-29"] = t29(c)
        results["RR2"] = rr2(c)
    results["T-24/T-74"] = asyncio.run(t74())
    Path(DEST / "negative.json").write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
