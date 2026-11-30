"""R5-like runs in two cuts (part 5.3 b, step 4), canary search (step 7).

Stand-in for LibreChat + `flow-api`: signs a synthetic person in at the
`librechat` client, waits until the token has the sampled remaining lifetime
left, then hands the token to `flow-control` with a three-step run.

Remaining lifetime at hand-over (SYNTHETIC, not recorded from LibreChat):
uniform on [0, access token lifespan) — the hand-over happens at a random
point of the token's life, as for a client that renews only on expiry.
Step durations: uniform on [5, 60] s. Seeded for reproducibility.

Run: python -m spike_b.harness --runs 500 --seed 20261115
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import os
import random
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from spike_b.common import CONTROL_URL, KEYS, OUT, ROOT, TOKEN_URL, claims, env

CUTS = {
    "caller3": ["caller", "caller", "caller"],
    "caller1_service2": ["caller", "service", "service"],
}
AUDIENCES = ["target-a", "target-b", "target-a"]
PERSONS = [f"person{i:02d}" for i in range(1, 11)]
JWT_RE = re.compile(rb"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")


class Harness:
    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self.password = (KEYS / "user-password").read_text()
        self.api = {"Authorization": f"Bearer {env()['SPIKE_B_API_SECRET']}"}
        self.signin = asyncio.Semaphore(20)
        self.subject_tokens: list[str] = []
        self.http = httpx.AsyncClient(timeout=30, limits=httpx.Limits(max_connections=200))

    async def subject(self, person: str) -> str:
        async with self.signin:
            r = await self.http.post(
                TOKEN_URL,
                data={
                    "grant_type": "password",
                    "client_id": "librechat",
                    "username": person,
                    "password": self.password,
                    "scope": "openid target-a target-b",
                },
            )
            r.raise_for_status()
            token = str(r.json()["access_token"])
            self.subject_tokens.append(token)
            return token

    async def one(
        self, cut: str, idx: int, remaining: float, durations: list[float]
    ) -> dict[str, Any]:
        person = PERSONS[idx % len(PERSONS)]
        token = await self.subject(person)
        exp = claims(token)["exp"]
        await asyncio.sleep(max(0.0, exp - remaining - time.time()))
        run_id = uuid.uuid4()
        handed = time.time()
        steps = [
            {"mode": m, "audience": a, "duration": d}
            for m, a, d in zip(CUTS[cut], AUDIENCES, durations, strict=True)
        ]
        r = await self.http.post(
            f"{CONTROL_URL}/runs",
            headers=self.api,
            json={
                "run_id": str(run_id),
                "cut": cut,
                "person": person,
                "subject_token": token,
                "steps": steps,
            },
        )
        r.raise_for_status()
        del token
        state = "running"
        while state == "running" and time.time() - handed < 1200:
            await asyncio.sleep(2)
            state = (await self.http.get(f"{CONTROL_URL}/runs/{run_id}")).json()["state"]
        return {
            "run_id": str(run_id),
            "cut": cut,
            "remaining_planned": round(remaining, 3),
            "remaining_at_handover": round(exp - handed, 3),
            "durations": durations,
            "state": state,
        }


def pg_dump() -> bytes:
    return subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            "flow-spike-b",
            "exec",
            "-T",
            "db",
            "pg_dump",
            "-U",
            "flow_owner",
            "-d",
            "flow",
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
    ).stdout


def export_tables(dest: Path) -> None:
    for table in ("runs", "steps", "security_events"):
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
                "-c",
                f"\\copy (SELECT * FROM {table} ORDER BY 1) TO STDOUT WITH CSV HEADER",
            ],
            cwd=ROOT,
            check=True,
            capture_output=True,
        ).stdout
        (dest / f"{table}.csv").write_bytes(out)


def canary(tokens: list[str], dest: Path) -> dict[str, Any]:
    """Search logs, run data (full database dump) and worker records for subject tokens."""
    subject_hashes = {hashlib.sha256(t.encode()).hexdigest() for t in tokens}
    signatures = [t.rsplit(".", 1)[1].encode() for t in tokens]
    findings: dict[str, Any] = {"subject_tokens_searched": len(tokens), "places": {}}
    places: dict[str, bytes] = {p.name: p.read_bytes() for p in OUT.glob("*.log")}
    places["pg_dump(flow, including section_tokens)"] = pg_dump()
    for name, blob in places.items():
        findings["places"][name] = {
            "bytes": len(blob),
            "subject_token_signature_hits": sum(1 for s in signatures if s in blob),
            "any_jwt_hits": len(JWT_RE.findall(blob)),
        }
    received: set[str] = set()
    for f in OUT.glob("worker-*-received.sha256"):
        received |= set(f.read_text().split())
    findings["worker_received_tokens"] = len(received)
    findings["worker_received_subject_tokens"] = len(received & subject_hashes)
    (dest / "canary.json").write_text(json.dumps(findings, indent=2) + "\n")
    return findings


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--runs", type=int, default=500)
    p.add_argument("--seed", type=int, default=20261115)
    p.add_argument("--dest", type=Path, default=ROOT.parent.parent / "docs" / "m0" / "raw" / "b")
    p.add_argument("--lifespan", type=float, default=300.0)
    args = p.parse_args()
    args.dest.mkdir(parents=True, exist_ok=True)
    h = Harness(args.seed)
    plan = []
    for cut in CUTS:
        for i in range(args.runs):
            remaining = h.rng.uniform(0.0, args.lifespan)
            durations = [round(h.rng.uniform(5.0, 60.0), 2) for _ in range(3)]
            plan.append((cut, i, remaining, durations))
    t0 = time.time()
    results = await asyncio.gather(*(h.one(*x) for x in plan))
    with (args.dest / "harness-runs.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(results[0]))
        w.writeheader()
        for row in results:
            w.writerow({**row, "durations": json.dumps(row["durations"])})
    summary: dict[str, Any] = {
        "seed": args.seed,
        "runs_per_cut": args.runs,
        "section_rule": os.environ.get("SPIKE_B_SECTION_RULE", "strict"),
        "section_margin_s": os.environ.get("SPIKE_B_SECTION_MARGIN", "5"),
        "wall_clock_s": round(time.time() - t0, 1),
    }
    for cut in CUTS:
        rows = [r for r in results if r["cut"] == cut]
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["state"]] = counts.get(r["state"], 0) + 1
        summary[cut] = {
            "states": counts,
            "needs_reauth_share": counts.get("needs_reauth", 0) / len(rows),
        }
    export_tables(args.dest)
    summary["canary"] = canary(h.subject_tokens, args.dest)
    (args.dest / "summary-runs.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    await h.http.aclose()


if __name__ == "__main__":
    asyncio.run(main())
