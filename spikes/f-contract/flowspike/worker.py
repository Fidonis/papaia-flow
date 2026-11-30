"""flow-worker stand-in, pool `fetch` and action execution. No database access
(OP-13): jobs come from flow-control, events go to flow-ingress.

Environment for the harness:
  SPIKE_F_WORKER_KILL_AFTER_POLL=1   SIGKILL itself after a provider page arrived,
                                     before delivering it (spike step 8).
  SPIKE_F_WORKER_KILL_AFTER_CHUNK=1  SIGKILL itself after the first chunk of a page
                                     was delivered, before the position is stored.
"""

from __future__ import annotations

import os
import signal
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta

import httpx

from flowspike import common

WORKER = os.environ.get("SPIKE_F_WORKER", "worker-" + uuid.uuid4().hex[:6])
KILL_AFTER_POLL = os.environ.get("SPIKE_F_WORKER_KILL_AFTER_POLL") == "1"
KILL_AFTER_CHUNK = os.environ.get("SPIKE_F_WORKER_KILL_AFTER_CHUNK") == "1"


def deliver(ingress: httpx.Client, job: dict, events: list, position: str | None) -> bool:  # type: ignore[type-arg]
    """Deliver one chunk; False when fenced by a newer job (stale lease)."""
    while True:
        resp = ingress.post(
            "/provider/v1/events", headers={"flow-provider-instance": "fetch"},
            json={"subscription": job["subscription"], "epoch": job["epoch"],
                  "position": position, "events": events},
        )
        if resp.status_code == 429:  # noqa: PLR2004
            time.sleep(int(resp.headers.get("retry-after", "1")))
            continue
        resp.raise_for_status()
        return not any(r.get("reason") == "stale_lease" for r in resp.json()["results"])


def run_poll(control: httpx.Client, ingress: httpx.Client, job: dict) -> None:  # type: ignore[type-arg]
    position = job["position"]
    cfg = job["config"]
    provider = httpx.Client(base_url=cfg["provider_url"], timeout=30)
    while True:
        page = provider.post(
            f"/v1/triggers/{job['trigger']}:poll",
            json={"config": cfg, "position": position, "max_events": common.POLL_PAGE},
        ).json()
        if KILL_AFTER_POLL:
            os.kill(os.getpid(), signal.SIGKILL)
        if page["events"]:
            # GW-57 allows pages of 500, GW-52 batches of 100: deliver in chunks and
            # store the new position only with the last chunk. A crash in between
            # repeats the page from the old position; deduplication absorbs it.
            chunks = [page["events"][i : i + common.MAX_BATCH]
                      for i in range(0, len(page["events"]), common.MAX_BATCH)]
            for i, chunk in enumerate(chunks):
                last = i == len(chunks) - 1
                if not deliver(ingress, job, chunk, page["position"] if last else None):
                    return
                if KILL_AFTER_CHUNK and not last:
                    os.kill(os.getpid(), signal.SIGKILL)
        position = page["position"]
        if not page["more"]:
            break
    control.post(f"/worker/v1/poll/{job['job']}/complete")


def run_action(control: httpx.Client, job: dict) -> None:  # type: ignore[type-arg]
    provider = httpx.Client(base_url=job["input"].pop("provider_url"), timeout=40)
    deadline = datetime.now(UTC) + timedelta(seconds=job["input"].pop("deadline_s", 30))
    try:
        resp = provider.post(
            f"/v1/actions/{job['action']}",
            json={"execution": job["execution"], "idempotency_key": job["idempotency_key"],
                  "deadline": deadline.isoformat(), "input": job["input"]},
        )
        result = resp.json()
    except (httpx.TransportError, ValueError):
        # No answer: the effect is unknown; flow-control decides by retry class.
        control.post(f"/worker/v1/actions/{job['id']}/report", json={"outcome": "unknown"})
        time.sleep(1)  # simple backoff before the job can be retried
        return
    control.post(f"/worker/v1/actions/{job['id']}/report", json={"result": result})


def main() -> int:
    control = httpx.Client(base_url=common.CONTROL, timeout=10)
    ingress = httpx.Client(base_url=common.INGRESS, timeout=10)
    while True:
        idle = True
        try:
            r = control.post("/worker/v1/poll/claim", json={"worker": WORKER})
            if r.status_code == 200:  # noqa: PLR2004
                idle = False
                run_poll(control, ingress, r.json())
            r = control.post("/worker/v1/actions/claim", json={"worker": WORKER})
            if r.status_code == 200:  # noqa: PLR2004
                idle = False
                run_action(control, r.json())
        except httpx.HTTPError as exc:
            print("worker:", exc, file=sys.stderr, flush=True)
        if idle:
            time.sleep(0.2)


if __name__ == "__main__":
    sys.exit(main())
