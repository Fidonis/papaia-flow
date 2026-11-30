"""Lease proofs of the worker protocol and per-step audience tokens (ADR 0036).

Lease proof: ``flow-control`` hands every claim to the worker with a proof,
an HMAC over the fields of the claim and the worker identity. The worker
returns it with mark, heartbeat, report and the back-channel calls; nothing
of the claim is stored outside the execution layer, and a proof of one
worker is useless to another (the identity of the client certificate must
match). The execution layer still checks fence and lease (ADR 0027).

The audience-token stub of M1 is replaced by the per-step tokens of the IdP
and the context assertion (:mod:`papaia_flow_services.exchange`, ADR 0056).
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any

from papaia_flow_engine.interface import Claim, CompensationClaim, StepPlan

KEY_MIN_BYTES = 32
TOKEN_MAX_S = 300  # P-01


class ProofError(ValueError):
    """A lease proof that is forged, of another worker or malformed."""


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _ts(value: dt.datetime) -> str:
    return value.astimezone(dt.UTC).isoformat()


@dataclass(frozen=True)
class LeaseProofs:
    key: bytes

    def __post_init__(self) -> None:
        if len(self.key) < KEY_MIN_BYTES:
            raise ValueError(f"the proof key has at least {KEY_MIN_BYTES} bytes")

    def _seal(self, payload: dict[str, Any]) -> str:
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        mac = hmac.new(self.key, raw, hashlib.sha256).digest()
        return f"{_b64(raw)}.{_b64(mac)}"

    def _open(self, proof: str, worker: str, kind: str) -> dict[str, Any]:
        try:
            body, _, mac = proof.partition(".")
            raw = _unb64(body)
            expected = hmac.new(self.key, raw, hashlib.sha256).digest()
            if not hmac.compare_digest(expected, _unb64(mac)):
                raise ProofError("invalid lease proof")
            payload: dict[str, Any] = json.loads(raw)
        except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
            raise ProofError("invalid lease proof") from exc
        if payload.get("kind") != kind or payload.get("worker") != worker:
            raise ProofError("lease proof of another worker or kind")
        return payload

    def step(self, claim: Claim) -> str:
        return self._seal(
            {
                "kind": "step",
                "run_id": claim.run_id,
                "idx": claim.idx,
                "step_id": claim.step_id,
                "fence": claim.fence,
                "attempt": claim.attempt,
                "repeatability": claim.repeatability,
                "worker": claim.worker,
                "lease_until": _ts(claim.lease_until),
                "deadline": _ts(claim.deadline),
                "plan": claim.plan.to_json() if claim.plan else None,
            }
        )

    def open_step(self, proof: str, worker: str) -> Claim:
        p = self._open(proof, worker, "step")
        return Claim(
            run_id=p["run_id"],
            idx=p["idx"],
            step_id=p["step_id"],
            fence=p["fence"],
            attempt=p["attempt"],
            repeatability=p["repeatability"],
            worker=p["worker"],
            lease_until=dt.datetime.fromisoformat(p["lease_until"]),
            deadline=dt.datetime.fromisoformat(p["deadline"]),
            plan=StepPlan.from_json(p["plan"]) if p["plan"] else None,
        )

    def compensation(self, claim: CompensationClaim) -> str:
        return self._seal(
            {
                "kind": "compensation",
                "run_id": claim.run_id,
                "path": claim.path,
                "fence": claim.fence,
                "attempt": claim.attempt,
                "unfinished": claim.unfinished,
                "worker": claim.worker,
                "lease_until": _ts(claim.lease_until),
                "plan": claim.plan.to_json() if claim.plan else None,
            }
        )

    def open_compensation(self, proof: str, worker: str) -> CompensationClaim:
        p = self._open(proof, worker, "compensation")
        return CompensationClaim(
            run_id=p["run_id"],
            path=p["path"],
            fence=p["fence"],
            attempt=p["attempt"],
            unfinished=p["unfinished"],
            worker=p["worker"],
            lease_until=dt.datetime.fromisoformat(p["lease_until"]),
            plan=StepPlan.from_json(p["plan"]) if p["plan"] else None,
        )
