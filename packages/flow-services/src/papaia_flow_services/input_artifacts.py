"""Artifacts of a run handed to a provider step (AR-62, ADR 0096).

When flow-control hands a provider step to a worker, it looks through the
step input for artifact references: objects with ``ref`` (``art_`` and 32
hex digits) and ``sha256``. Each must belong to the run, by the rule
``batch@1`` reads with: uploaded for an execution of this run, or for the
subscription of its trigger; and its checksum must be the one referenced.
Then the reference gets a short-lived fetch token bound to the artifact and
this execution. Otherwise the step is refused with ``artifact_not_of_run``
before anything is sent.

The token goes only into the call handed out: not into the stored plan, the
argument hash of the access log, or a log line. The artifact is not marked
referenced, so it keeps its upload expiry.
"""

from __future__ import annotations

import re
from typing import Any

import asyncpg

from papaia_flow_contract.ingress import PgIngress

REF = re.compile(r"^art_[0-9a-f]{32}$")
REFUSED = "artifact_not_of_run"
# At most this many artifacts per step; a step that names more is refused.
MAX_PER_STEP = 32


def references(value: Any) -> list[dict[str, Any]]:
    """The artifact references in ``value``, outermost first."""
    found: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if REF.match(str(node.get("ref", ""))) and isinstance(node.get("sha256"), str):
                found.append(node)
                return
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(value)
    return found


def _with_tokens(value: Any, tokens: dict[str, str]) -> Any:
    if isinstance(value, dict):
        ref = str(value.get("ref", ""))
        if ref in tokens and isinstance(value.get("sha256"), str):
            return {**value, "token": tokens[ref]}
        return {k: _with_tokens(v, tokens) for k, v in value.items()}
    if isinstance(value, list):
        return [_with_tokens(v, tokens) for v in value]
    return value


async def hand_over(
    pool: asyncpg.Pool,
    ingress: PgIngress,
    *,
    run_id: int,
    execution: str,
    trigger: Any,
    config: Any,
) -> tuple[Any, str]:
    """The config to hand out (with fetch tokens) and a refusal reason or ''."""
    if not isinstance(config, dict):
        return config, ""
    refs = references(config.get("input"))
    if not refs:
        return config, ""
    if len(refs) > MAX_PER_STEP:
        return config, REFUSED
    rows = {
        r["ref"]: r
        for r in await pool.fetch(
            "SELECT ref, sha256, execution, subscription FROM flow_providers.artifacts"
            " WHERE ref = ANY($1::text[]) AND (referenced OR expires_at > clock_timestamp())",
            sorted({str(r["ref"]) for r in refs}),
        )
    }
    subscription = trigger.get("flowsubscription") if isinstance(trigger, dict) else None
    for ref in refs:
        row = rows.get(str(ref["ref"]))
        if row is None or row["sha256"] != ref["sha256"]:
            return config, REFUSED
        own = str(row["execution"] or "").startswith(f"{run_id}:") or (
            row["subscription"] is not None and row["subscription"] == subscription
        )
        if not own:
            return config, REFUSED
    tokens = {ref: ingress.artifact_token(ref, execution, input_of_run=True) for ref in rows}
    return {**config, "input": _with_tokens(config.get("input"), tokens)}, ""
