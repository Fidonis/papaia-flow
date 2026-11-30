"""Shared settings of spike (f)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time

DB_DSN = os.environ.get("SPIKE_F_DSN", "postgresql://spike:spike-only-local@127.0.0.1:56501/flow")
TARGET_DSN = os.environ.get(
    "SPIKE_F_TARGET_DSN", "postgresql://spike:spike-only-local@127.0.0.1:56501/target"
)
MQTT_HOST = "127.0.0.1"
MQTT_PORT = 56502

INGRESS_PORT = 56510
CONTROL_PORT = 56511
EDGE_PORT = 56512
SQL_PROVIDER_PORT = 56513
BAD_PROVIDER_PORT = 56514

INGRESS = f"http://127.0.0.1:{INGRESS_PORT}"
CONTROL = f"http://127.0.0.1:{CONTROL_PORT}"
EDGE = f"http://127.0.0.1:{EDGE_PORT}"
SQL_PROVIDER = f"http://127.0.0.1:{SQL_PROVIDER_PORT}"
BAD_PROVIDER = f"http://127.0.0.1:{BAD_PROVIDER_PORT}"

# Contract parameters (part 2 limits).
HEARTBEAT_SECONDS = 15  # GW-58
DISTURBED_AFTER_MISSES = 3  # GW-58
LEASE_SECONDS = 20  # must exceed the heartbeat and keep takeover within GW-29 (30 s)
MAX_BATCH = 100  # GW-52
RATE_PER_SECOND = 2.0  # GW-53 sustained
RATE_BURST = 200.0  # GW-53 peak: 200 in 10 s
BACKLOG_LIMIT = 10_000  # GW-54 per subscription
POLL_INTERVAL_SECONDS = 60  # GW-57 default; tests use the allowed minimum of 5 s
POLL_PAGE = 500  # GW-57
POSITION_MAX = 4096  # GW-57
PROVIDER_BUFFER_EVENTS = 1000  # GW-56
PROVIDER_BUFFER_SECONDS = 600  # GW-56
WORKER_JOB_LEASE_SECONDS = 10
BACKCHANNEL_LEASE_SECONDS = 10

# Artifact fetch tokens: issued by flow-control, verified by flow-ingress.
_TOKEN_KEY = os.environ.get("SPIKE_F_TOKEN_KEY", "spike-local-artifact-key").encode()


def issue_artifact_token(ref: str, execution: str, ttl: float) -> str:
    claims = {"ref": ref, "exe": execution, "exp": time.time() + ttl}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode()
    sig = hmac.new(_TOKEN_KEY, body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def verify_artifact_token(token: str, ref: str) -> tuple[int, str]:
    """Return (http_status, reason); 200 when valid for this ref."""
    try:
        body, sig = token.rsplit(".", 1)
    except ValueError:
        return 401, "malformed"
    expected = hmac.new(_TOKEN_KEY, body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return 401, "bad_signature"
    claims = json.loads(base64.urlsafe_b64decode(body))
    if claims["exp"] < time.time():
        return 401, "expired"
    if claims["ref"] != ref:
        return 403, "foreign_token"
    return 200, "ok"
