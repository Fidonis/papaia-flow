"""Parameters of the provider contract ``v1alpha``.

Values from part 2 (GW rows) and from the decision record of ADR 0008. A value
the specification leaves open is marked with the spec change that proposes it.
"""

from __future__ import annotations

CONTRACT_VERSION = "v1alpha"

# GW-51, GW-52: envelope and batch.
ENVELOPE_MAX_BYTES = 64 * 1024
BATCH_MAX_EVENTS = 100
BATCH_MAX_BYTES = 1024 * 1024

# GW-53: rate per subscription, sustained / burst (token bucket).
RATE_PER_S = 2.0
RATE_BURST = 200

# GW-54: backlog of unprocessed events per subscription / installation.
BACKLOG_PER_SUBSCRIPTION = 10_000
BACKLOG_PER_INSTALLATION = 500_000
RETRY_AFTER_MIN_S = 1
RETRY_AFTER_MAX_S = 60

# GW-26: deduplication window of (source, id).
DEDUP_WINDOW_S = 24 * 3600

# GW-57: pull interval, page, position marker.
POLL_INTERVAL_S = 60.0
POLL_INTERVAL_MIN_S = 5.0
PAGE_MAX_EVENTS = 500
POSITION_MAX_BYTES = 4096

# GW-58 and ADR 0008: heartbeat = arrival of GET /subscriptions; three missed
# heartbeats mark the instance as disturbed. Lease longer than the heartbeat;
# takeover bound = lease + assignment loop <= GW-29.
HEARTBEAT_INTERVAL_S = 15
HEARTBEAT_MISSES = 3
LEASE_S = 20.0
ASSIGN_LOOP_S = 0.5
TAKEOVER_MAX_S = 30.0  # GW-29

# GW-50: manifest size.
MANIFEST_MAX_BYTES = 256 * 1024

# GW-02 and AR-62: artifact size in PostgreSQL; expiry of unreferenced uploads
# after 24 hours (decision B3, which goes before spec change 21's one hour).
ARTIFACT_MAX_BYTES = 25 * 1024 * 1024
ARTIFACT_UNREFERENCED_TTL_S = 24 * 3600
# GW-34: the payload of an event is kept 30 days, of an undeliverable
# (dropped) event 14 days (ADR 0106).
EVENT_RETENTION_S = 30 * 24 * 3600
EVENT_DROPPED_RETENTION_S = 14 * 24 * 3600
ARTIFACT_TOKEN_TTL_S = 300

# AR-57: error classes of a failed action.
ERROR_CLASSES = (
    "retryable",
    "rate_limited",
    "invalid_input",
    "auth",
    "forbidden",
    "not_found",
    "conflict",
    "permanent",
    "unknown_outcome",
)

# OP-104: overflow rule per subscription.
OVERFLOW_RULES = ("block", "drop_oldest", "drop_newest")
