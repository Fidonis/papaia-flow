"""``artifact.put`` and ``artifact.get`` bound to the run (ADR 0125).

flow-control executes both steps itself at the claim, like ``state.*``:
workers have no database (B-04), and the artifacts live in the store of
ADR 0096 (``flow_providers.artifacts``) with its expiry and its erasure.

* ``artifact.put`` writes the content as an artifact bound to the execution
  of the step (``<run>:<step>:<attempt>``), unreferenced: it expires like an
  upload of a provider (``ARTIFACT_UNREFERENCED_TTL_S``) and is erased with
  the run data (ADR 0097). A string is kept as text, anything else as JSON.
  The output is a reference (``ref``, ``sha256``, ``size``, ``media_type``)
  that a provider step of the same run may take as input (ADR 0096).
* ``artifact.get`` reads an artifact only for the run it belongs to: one put
  or uploaded for an execution of this run or of a run of its chain (the
  same first run, ADR 0116), or named by the event that started the run
  (``flowartifacts`` of its own subscription). The reference is a random
  name, but it is not trusted as a proof: a foreign, unknown, expired or
  changed artifact is refused alike with ``artifact_not_of_run``, so the
  answer tells nothing about other runs. Text and JSON are read into the
  run up to :data:`INLINE_MAX`; other content goes to a provider step.

What a read gives has the data class of the run itself, which is what lets
an answering workflow use it (ADR 0121, fifth step).
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from typing import Any

import asyncpg

from papaia_flow_contract import limits
from papaia_flow_contract.actions import execution_id
from papaia_flow_engine.interface import ExecutionLayer, RunNotFoundError
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.executors import Call, Result
from papaia_flow_interpreter.planner import base_type

ARTIFACT_TYPES = frozenset({"artifact.put", "artifact.get"})
REFUSED = "artifact_not_of_run"
# GW-02: the bound of the store.
PUT_MAX = limits.ARTIFACT_MAX_BYTES
# What a read puts into the run's record; larger artifacts go to a provider
# step by reference.
INLINE_MAX = 256 * 1024
_MEDIA_TYPE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]{0,63}/[a-z0-9][a-z0-9!#$&^_.+-]{0,63}$")
_JSON = re.compile(r"^application/([a-z0-9.+-]*\+)?json$")
_REF = re.compile(r"^art_[0-9a-f]{32}$")


def is_artifact(call_type: str) -> bool:
    return base_type(call_type) in ARTIFACT_TYPES


def _fail(kind: str, code: str, detail: str) -> Result:
    return Result(Outcome.PERMANENT, {"class": kind, "code": code, "detail": detail})


def _refused(ref: str) -> Result:
    return _fail(REFUSED, "FLOW-ARTIFACT-NOT-OF-RUN", ref)


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _decoded(data: bytes, media_type: str) -> Any:
    """Text or JSON as the run sees it, or the refusal of other content."""
    not_text = _fail("artifact_not_text", "FLOW-ARTIFACT-NOT-TEXT", media_type)
    try:
        if _JSON.match(media_type):
            return json.loads(data)
        if media_type.startswith("text/"):
            return data.decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return not_text
    return not_text


def _chain_of(run_id: int, origin_run: int | None) -> int:
    return origin_run or run_id


@dataclass
class RunArtifacts:
    pool: asyncpg.Pool
    # The first run of the run that put an artifact (ADR 0116); flow-control
    # reads no table of the engine.
    layer: ExecutionLayer

    async def execute(self, call: Call, *, origin_run: int | None, trigger: Any) -> Result:
        """Execute ``call`` for its run; ``origin_run`` and ``trigger`` (the
        start event) come from the run view."""
        config = call.config if isinstance(call.config, dict) else {}
        if base_type(call.type) == "artifact.put":
            return await self._put(call, config)
        return await self._get(call, config, origin_run, trigger)

    async def _put(self, call: Call, config: dict[str, Any]) -> Result:
        content = config.get("content")
        if isinstance(content, str):
            data, media_type = content.encode("utf-8"), "text/plain"
        else:
            data = json.dumps(content, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            media_type = "application/json"
        declared = config.get("media_type")
        if declared is not None:
            if not isinstance(declared, str) or not _MEDIA_TYPE.match(declared):
                return Result(
                    Outcome.INVALID_INPUT, {"class": "invalid_input", "detail": "media_type"}
                )
            media_type = declared
        if len(data) > PUT_MAX:
            return _fail("artifact_too_large", "FLOW-ARTIFACT-TOO-LARGE", f"more than {PUT_MAX}")
        digest = _digest(data)
        execution = execution_id(call.run_id, call.step_id, call.attempt)
        prefix = f"{call.run_id}:{call.step_id}:"
        async with self.pool.acquire() as con, con.transaction():
            # flow-control may stop between the write and the report; a new
            # attempt of the step finds what the last one wrote.
            row = await con.fetchrow(
                "SELECT ref, expires_at FROM flow_providers.artifacts"
                " WHERE provider IS NULL AND left(execution, length($1)) = $1"
                " AND sha256 = $2 AND media_type = $3 AND expires_at > clock_timestamp()"
                " ORDER BY created_at DESC LIMIT 1",
                prefix,
                digest,
                media_type,
            )
            if row is None:
                row = await con.fetchrow(
                    "INSERT INTO flow_providers.artifacts (ref, provider, execution, data, size,"
                    " sha256, media_type, expires_at) VALUES ($1, NULL, $2, $3, $4, $5, $6,"
                    " clock_timestamp() + make_interval(secs => $7)) RETURNING ref, expires_at",
                    "art_" + secrets.token_hex(16),
                    execution,
                    data,
                    len(data),
                    digest,
                    media_type,
                    float(limits.ARTIFACT_UNREFERENCED_TTL_S),
                )
        out: dict[str, Any] = {
            "ref": row["ref"],
            "sha256": digest,
            "size": len(data),
            "media_type": media_type,
            "expires_at": row["expires_at"].isoformat(),
        }
        if isinstance(config.get("name"), str):
            out["name"] = config["name"]
        return Result(Outcome.OK, out)

    async def _get(
        self, call: Call, config: dict[str, Any], origin_run: int | None, trigger: Any
    ) -> Result:
        named = config.get("ref")
        expected = None
        if isinstance(named, dict):
            # The whole output of a put, or a reference handed around.
            expected = named.get("sha256")
            named = named.get("ref")
        ref = str(named) if named is not None else ""
        if not _REF.match(ref):
            return _refused(ref[:64])
        row = await self.pool.fetchrow(
            "SELECT data, sha256, media_type, execution, subscription"
            " FROM flow_providers.artifacts"
            " WHERE ref = $1 AND (referenced OR expires_at > clock_timestamp())",
            ref,
        )
        if row is None or not await self._of_run(row, ref, call.run_id, origin_run, trigger):
            return _refused(ref)
        data = bytes(row["data"])
        if _digest(data) != row["sha256"] or expected not in (None, row["sha256"]):
            # Changed in the store, or not the artifact the reference names (AR-21).
            return _refused(ref)
        media_type = str(row["media_type"])
        content = _decoded(data, media_type)
        if isinstance(content, Result):
            return content
        if len(data) > INLINE_MAX:
            return _fail(
                "artifact_too_large", "FLOW-ARTIFACT-TOO-LARGE", f"more than {INLINE_MAX} inline"
            )
        return Result(
            Outcome.OK,
            {
                "ref": ref,
                "sha256": row["sha256"],
                "size": len(data),
                "media_type": media_type,
                "content": content,
            },
        )

    async def _of_run(
        self, row: Any, ref: str, run_id: int, origin_run: int | None, trigger: Any
    ) -> bool:
        execution = row["execution"]
        if execution is not None:
            owner = str(execution).split(":", 1)[0]
            if not owner.isdigit():
                return False
            if int(owner) == run_id:
                return True
            # A run of the same chain (ADR 0116): the step that put it was
            # replayed from its record and is not executed again.
            try:
                putter = await self.layer.run(int(owner))
            except RunNotFoundError:
                return False
            return _chain_of(putter.run_id, putter.origin_run) == _chain_of(run_id, origin_run)
        if not isinstance(trigger, dict) or row["subscription"] is None:
            return False
        # Uploaded for the subscription: only what the run's own event names.
        names = str(trigger.get("flowartifacts") or "").split()
        return row["subscription"] == trigger.get("flowsubscription") and ref in names
