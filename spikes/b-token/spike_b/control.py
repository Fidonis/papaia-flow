"""`flow-control` stand-in for spike (b): token custody and per-step exchange.

What it shows (SE-39, AR-43, SE-02):

* The person's subject token is accepted from the `flow-api` stand-in only,
  verified, and stored AES-256-GCM encrypted (key per run derived from an
  in-memory master key, the `KeyProvider`) in an UNLOGGED table that only the
  control role can read. It is never renewed and never leaves this process.
* A worker gets, per leased step, exactly one token with one audience: for a
  `caller` step a Standard Token Exchange V2 of the subject token by client
  `flow` (`private_key_jwt`), for a `service` step a client-credentials token
  of the service identity `flow-svc-r5`.
* If the subject token cannot be exchanged any more, or a step reports that
  its token was rejected, the run goes to `needs_reauth`. There is no switch
  to `service` and no extension.
* Worker pools are trust boundaries: a pool secret stands in for the pool's
  mTLS identity; asking for a step of another pool is refused and recorded as a
  security event (T-29).

Throw-away code; not product code.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

import asyncpg
import httpx
import jwt
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from spike_b.common import (
    ACCESS_TOKEN_TYPE,
    CERTS_URL,
    ISSUER,
    OUT,
    TOKEN_EXCHANGE,
    TOKEN_URL,
    audiences,
    claims,
    client_auth,
    env,
    pool_secrets,
)

P05_MAX_SECTION = 600  # seconds; P-05 upper bound of a caller section
# "strict": a caller step is started only if its time limit ends before the
# section deadline (P-05: the section ends within the remaining lifetime).
# "lenient": a caller step is started while the subject token is still valid;
# the exchanged token then lives its own 300 s (measured), so the section may
# outlast the subject token by up to one step. Measured for comparison only.
SECTION_RULE = os.environ.get("SPIKE_B_SECTION_RULE", "strict")
# Safety margin for protocol overhead around the declared step time limit
# (first strict run without it overshot the deadline by 6.5 ms once).
SECTION_MARGIN = float(os.environ.get("SPIKE_B_SECTION_MARGIN", "5"))
LEASE_GRACE = 30  # seconds added to the declared step duration

OUT.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    filename=OUT / "control.log",
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("control")
logging.getLogger("httpx").setLevel(logging.WARNING)
log.info("section rule %s margin %s", SECTION_RULE, SECTION_MARGIN)

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id uuid PRIMARY KEY,
    cut text NOT NULL,
    person text NOT NULL,
    state text NOT NULL,
    reason text,
    received_at double precision NOT NULL,
    subject_exp double precision,
    section_deadline double precision,
    ended_at double precision
);
CREATE TABLE IF NOT EXISTS steps (
    run_id uuid NOT NULL,
    idx int NOT NULL,
    mode text NOT NULL,
    pool text NOT NULL,
    audience text NOT NULL,
    duration double precision NOT NULL,
    state text NOT NULL DEFAULT 'pending',
    worker text,
    lease_id uuid,
    lease_until double precision,
    leased_at double precision,
    ended_at double precision,
    token_lifetime int,
    token_ttl_at_issue double precision,
    token_aud text,
    token_exp_equals_subject_exp boolean,
    outcome text,
    PRIMARY KEY (run_id, idx)
);
CREATE INDEX IF NOT EXISTS steps_pending ON steps (pool) WHERE state = 'pending';
-- SE-39 b: subject tokens only here, encrypted, excluded from backups.
CREATE UNLOGGED TABLE IF NOT EXISTS section_tokens (
    run_id uuid PRIMARY KEY,
    nonce bytea NOT NULL,
    ciphertext bytea NOT NULL
);
CREATE TABLE IF NOT EXISTS security_events (
    id bigserial PRIMARY KEY,
    at double precision NOT NULL,
    kind text NOT NULL,
    detail jsonb NOT NULL
);
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'flow_api') THEN
        CREATE ROLE flow_api LOGIN PASSWORD 'flow_api_spike_only';
    END IF;
END $$;
GRANT SELECT ON runs, steps TO flow_api;
REVOKE ALL ON section_tokens, security_events FROM flow_api;
"""


class KeyProvider:
    """Per-run AES-256 key derived from a master key that lives in memory only."""

    def __init__(self) -> None:
        self._master = secrets.token_bytes(32)

    def key(self, run_id: uuid.UUID) -> bytes:
        return HKDF(
            algorithm=hashes.SHA256(), length=32, salt=None, info=b"section:" + run_id.bytes
        ).derive(self._master)


class Control:
    def __init__(self) -> None:
        self.keys = KeyProvider()
        self.pool: asyncpg.Pool | None = None
        self.http = httpx.AsyncClient(timeout=20, limits=httpx.Limits(max_connections=200))
        self.jwks = jwt.PyJWKClient(CERTS_URL, cache_keys=True)
        self.pools = pool_secrets()
        self.api_secret = env()["SPIKE_B_API_SECRET"]
        self.lock = asyncio.Lock()

    @property
    def db(self) -> asyncpg.Pool:
        assert self.pool is not None
        return self.pool

    async def start(self) -> None:
        pw = env()["SPIKE_B_DB_PASSWORD"]
        self.pool = await asyncpg.create_pool(
            f"postgresql://flow_owner:{pw}@127.0.0.1:56232/flow", min_size=4, max_size=30
        )
        async with self.db.acquire() as c:
            await c.execute(SCHEMA)

    # -- custody ---------------------------------------------------------------

    async def store_subject(self, run_id: uuid.UUID, token: str) -> None:
        nonce = os.urandom(12)
        ct = AESGCM(self.keys.key(run_id)).encrypt(nonce, token.encode(), run_id.bytes)
        await self.db.execute(
            "INSERT INTO section_tokens (run_id, nonce, ciphertext) VALUES ($1, $2, $3)",
            run_id,
            nonce,
            ct,
        )

    async def load_subject(self, run_id: uuid.UUID) -> str | None:
        row = await self.db.fetchrow(
            "SELECT nonce, ciphertext FROM section_tokens WHERE run_id = $1", run_id
        )
        if row is None:
            return None
        plain: bytes = AESGCM(self.keys.key(run_id)).decrypt(
            row["nonce"], row["ciphertext"], run_id.bytes
        )
        return plain.decode()

    async def drop_subject(self, run_id: uuid.UUID) -> None:
        await self.db.execute("DELETE FROM section_tokens WHERE run_id = $1", run_id)

    async def needs_reauth(self, run_id: uuid.UUID, reason: str) -> None:
        await self.drop_subject(run_id)
        await self.db.execute(
            "UPDATE runs SET state = 'needs_reauth', reason = $2, ended_at = $3 "
            "WHERE run_id = $1 AND state = 'running'",
            run_id,
            reason,
            time.time(),
        )
        await self.db.execute(
            "UPDATE steps SET state = 'cancelled' "
            "WHERE run_id = $1 AND state IN ('pending', 'leased')",
            run_id,
        )
        log.info("run %s needs_reauth reason=%s", run_id, reason)

    # -- token acquisition -----------------------------------------------------

    async def exchange(self, subject: str, audience: str) -> tuple[int, dict[str, Any]]:
        data = {
            "grant_type": TOKEN_EXCHANGE,
            "subject_token": subject,
            "subject_token_type": ACCESS_TOKEN_TYPE,
            "requested_token_type": ACCESS_TOKEN_TYPE,
            "audience": audience,
            "scope": audience,
            **client_auth("flow"),
        }
        r = await self.http.post(TOKEN_URL, data=data)
        return r.status_code, r.json()

    async def service_token(self, audience: str) -> tuple[int, dict[str, Any]]:
        data = {"grant_type": "client_credentials", "scope": audience, **client_auth("flow-svc-r5")}
        r = await self.http.post(TOKEN_URL, data=data)
        return r.status_code, r.json()


ctl = Control()


def _auth_pool(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    for pool, secret in ctl.pools.items():
        if secrets.compare_digest(header, f"Bearer {secret}"):
            return pool
    return None


async def create_run(request: Request) -> JSONResponse:
    if not secrets.compare_digest(
        request.headers.get("authorization", ""), f"Bearer {ctl.api_secret}"
    ):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    body = await request.json()
    run_id = uuid.UUID(body["run_id"])
    subject = body["subject_token"]
    now = time.time()
    try:
        key = ctl.jwks.get_signing_key_from_jwt(subject)
        c = jwt.decode(
            subject,
            key.key,
            algorithms=["RS256"],
            audience="flow",
            issuer=ISSUER,
            options={"verify_exp": False},
        )
    except jwt.PyJWTError as exc:
        return JSONResponse({"error": f"invalid subject token: {type(exc).__name__}"}, 400)
    deadline = min(float(c["exp"]), now + P05_MAX_SECTION)
    async with ctl.db.acquire() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO runs (run_id, cut, person, state, received_at, subject_exp, "
            "section_deadline) VALUES ($1, $2, $3, 'running', $4, $5, $6)",
            run_id,
            body["cut"],
            body["person"],
            now,
            float(c["exp"]),
            deadline,
        )
        await conn.executemany(
            "INSERT INTO steps (run_id, idx, mode, pool, audience, duration) "
            "VALUES ($1, $2, $3, $4, $5, $6)",
            [
                (run_id, i, s["mode"], s.get("pool", "exec"), s["audience"], float(s["duration"]))
                for i, s in enumerate(body["steps"])
            ],
        )
    await ctl.store_subject(run_id, subject)
    if c["exp"] <= now:
        await ctl.needs_reauth(run_id, "subject_expired_on_receipt")
    return JSONResponse({"run_id": str(run_id)})


async def get_run(request: Request) -> JSONResponse:
    run_id = uuid.UUID(request.path_params["run_id"])
    row = await ctl.db.fetchrow("SELECT state, reason FROM runs WHERE run_id = $1", run_id)
    if row is None:
        return JSONResponse({"error": "not found"}, 404)
    return JSONResponse(dict(row))


async def _pick(worker: str, pool: str, limit: int) -> list[asyncpg.Record]:
    # The next step of a running run whose previous step is done and was run
    # by another worker (worker switch, R5).
    sql = """
    SELECT s.run_id, s.idx, s.mode, s.audience, s.duration
    FROM steps s JOIN runs r USING (run_id)
    WHERE s.state = 'pending' AND s.pool = $1 AND r.state = 'running'
      AND (s.idx = 0 OR EXISTS (
            SELECT 1 FROM steps p WHERE p.run_id = s.run_id AND p.idx = s.idx - 1
              AND p.state = 'done' AND p.worker <> $2))
    ORDER BY r.received_at
    LIMIT $3
    FOR UPDATE OF s SKIP LOCKED
    """
    async with ctl.db.acquire() as conn, conn.transaction():
        rows = await conn.fetch(sql, pool, worker, limit)
        now = time.time()
        for row in rows:
            await conn.execute(
                "UPDATE steps SET state = 'leased', worker = $3, lease_id = $4, "
                "leased_at = $5, lease_until = $5 + duration + $6 "
                "WHERE run_id = $1 AND idx = $2",
                row["run_id"],
                row["idx"],
                worker,
                uuid.uuid4(),
                now,
                LEASE_GRACE,
            )
    return list(rows)


async def _token_for(row: asyncpg.Record) -> dict[str, Any] | None:
    run_id: uuid.UUID = row["run_id"]
    now = time.time()
    run = await ctl.db.fetchrow(
        "SELECT subject_exp, section_deadline FROM runs WHERE run_id = $1", run_id
    )
    assert run is not None
    if row["mode"] == "caller":
        end = now + (row["duration"] + SECTION_MARGIN if SECTION_RULE == "strict" else 0.0)
        if end >= run["section_deadline"]:
            await ctl.needs_reauth(run_id, "section_deadline_passed")
            return None
        subject = await ctl.load_subject(run_id)
        if subject is None:
            await ctl.needs_reauth(run_id, "no_subject_token")
            return None
        status, body = await ctl.exchange(subject, row["audience"])
        del subject
        if status != 200:
            await ctl.needs_reauth(run_id, f"exchange_{status}_{body.get('error')}")
            return None
    else:
        # Leaving the caller section: the subject token is no longer needed.
        await ctl.drop_subject(run_id)
        status, body = await ctl.service_token(row["audience"])
        if status != 200:
            await ctl.db.execute(
                "UPDATE runs SET state = 'failed', reason = $2 WHERE run_id = $1",
                run_id,
                f"service_token_{status}",
            )
            return None
    token = body["access_token"]
    c = claims(token)
    await ctl.db.execute(
        "UPDATE steps SET token_lifetime = $3, token_ttl_at_issue = $4, token_aud = $5, "
        "token_exp_equals_subject_exp = $6 WHERE run_id = $1 AND idx = $2",
        run_id,
        row["idx"],
        int(c["exp"] - c["iat"]),
        float(c["exp"]) - now,
        json.dumps(audiences(c)),
        row["mode"] == "caller" and int(c["exp"]) == int(run["subject_exp"]),
    )
    return {"access_token": token}


async def lease(request: Request) -> JSONResponse:
    pool = _auth_pool(request)
    if pool is None:
        return JSONResponse({"error": "unknown pool"}, 401)
    body = await request.json()
    if body.get("pool") != pool or "run_id" in body:
        # A worker asks for another pool's work or for a specific step: refuse.
        await ctl.db.execute(
            "INSERT INTO security_events (at, kind, detail) VALUES ($1, $2, $3)",
            time.time(),
            "foreign_pool_request",
            json.dumps({"authenticated_pool": pool, "requested": body}),
        )
        log.warning("security event foreign_pool_request pool=%s", pool)
        return JSONResponse({"error": "forbidden"}, 403)
    rows = await _pick(body["worker"], pool, int(body.get("max", 10)))
    leases = []
    for row in rows:
        tok = await _token_for(row)
        lease_row = await ctl.db.fetchrow(
            "SELECT lease_id FROM steps WHERE run_id = $1 AND idx = $2", row["run_id"], row["idx"]
        )
        assert lease_row is not None
        if tok is None:
            continue
        leases.append(
            {
                "lease_id": str(lease_row["lease_id"]),
                "audience": row["audience"],
                "duration": row["duration"],
                **tok,
            }
        )
    return JSONResponse({"leases": leases})


async def complete(request: Request) -> JSONResponse:
    pool = _auth_pool(request)
    if pool is None:
        return JSONResponse({"error": "unknown pool"}, 401)
    body = await request.json()
    lease_id = uuid.UUID(body["lease_id"])
    row = await ctl.db.fetchrow(
        "SELECT s.run_id, s.idx, s.mode, s.pool FROM steps s WHERE lease_id = $1 "
        "AND state = 'leased'",
        lease_id,
    )
    if row is None or row["pool"] != pool:
        await ctl.db.execute(
            "INSERT INTO security_events (at, kind, detail) VALUES ($1, $2, $3)",
            time.time(),
            "foreign_lease",
            json.dumps({"authenticated_pool": pool, "lease_id": str(lease_id)}),
        )
        return JSONResponse({"error": "forbidden"}, 403)
    run_id = row["run_id"]
    now = time.time()
    ok = body["outcome"] == "ok"
    await ctl.db.execute(
        "UPDATE steps SET state = $3, ended_at = $4, outcome = $5 WHERE run_id = $1 AND idx = $2",
        run_id,
        row["idx"],
        "done" if ok else "rejected",
        now,
        body["outcome"],
    )
    if not ok:
        if row["mode"] == "caller":
            await ctl.needs_reauth(run_id, f"token_rejected_at_target_{body['outcome']}")
        else:
            await ctl.db.execute(
                "UPDATE runs SET state='failed', reason=$2, ended_at=$3 WHERE run_id=$1",
                run_id,
                body["outcome"],
                now,
            )
        return JSONResponse({})
    remaining = await ctl.db.fetchval(
        "SELECT count(*) FROM steps WHERE run_id = $1 AND state <> 'done'", run_id
    )
    if remaining == 0:
        await ctl.drop_subject(run_id)
        await ctl.db.execute(
            "UPDATE runs SET state = 'done', ended_at = $2 WHERE run_id = $1", run_id, now
        )
    return JSONResponse({})


@asynccontextmanager
async def lifespan(app: Starlette):  # type: ignore[no-untyped-def]
    await ctl.start()
    yield
    await ctl.http.aclose()
    await ctl.db.close()


app = Starlette(
    routes=[
        Route("/runs", create_run, methods=["POST"]),
        Route("/runs/{run_id}", get_run),
        Route("/lease", lease, methods=["POST"]),
        Route("/complete", complete, methods=["POST"]),
    ],
    lifespan=lifespan,
)
