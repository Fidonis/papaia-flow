"""HTTP binding of the Flow side against the contract document (WP7)."""

from __future__ import annotations

import datetime as dt
import hashlib
from typing import Any

import httpx
from contract_support import contract, event
from engine_support import dsn, run  # noqa: F401 - fixture
from starlette.routing import Route

from papaia_flow_contract import spec
from papaia_flow_contract.actions import PgActions
from papaia_flow_contract.app import PREFIX, create_app
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.metrics import Registry


def test_routes_are_exactly_the_documented_endpoints() -> None:
    app = create_app(PgIngress(None, b"k" * 32))
    routes = {
        (m.lower(), r.path.removeprefix(PREFIX))
        for r in app.routes
        if isinstance(r, Route)
        for m in (r.methods or ())
        if m != "HEAD"
    }
    documented = {
        (m, p)
        for p, item in spec.flow_side()["paths"].items()
        for m in item
        if m in {"get", "post"}
    }
    assert routes == documented


def _client(ingress: PgIngress, registry: Registry | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(ingress, registry=registry)),
        base_url="http://flow",
    )


def test_session_heartbeat_delivery_and_artifact_over_http(dsn: str) -> None:  # noqa: F811, PLR0915
    registry = Registry()

    async def body() -> None:  # noqa: PLR0915 - one walk through the routes
        async with contract(dsn) as c, _client(c.ingress, registry) as http:
            await c.bind(rate_per_s=1.0, rate_burst=2)
            bad = await http.post(PREFIX + "/sessions", json={"provider": "demo"})
            assert bad.status_code == 400
            assert (await http.post(PREFIX + "/sessions", content=b"{")).status_code == 400
            assert (await http.post(PREFIX + "/sessions", json=[1])).status_code == 400
            hello = {
                "provider": "demo",
                "instance": "i1",
                "manifest_digest": c.digest,
                "contract": ["v1alpha"],
            }
            opened = await http.post(PREFIX + "/sessions", json=hello)
            assert opened.status_code == 201
            auth = {"Authorization": "Bearer " + opened.json()["token"]}
            assert (await http.get(PREFIX + "/subscriptions")).status_code == 401
            assert (
                await http.get(PREFIX + "/subscriptions", params={"wait": "x"}, headers=auth)
            ).status_code == 400
            await http.get(PREFIX + "/subscriptions", headers=auth)
            await c.registry.assign_leases()
            listing = (await http.get(PREFIX + "/subscriptions", headers=auth)).json()
            sub = listing["subscriptions"][0]
            delivery: dict[str, Any] = {
                "subscription": sub["id"],
                "epoch": sub["epoch"],
                "events": [event(1), event(1)],
                "position": "p1",
            }
            answer = await http.post(PREFIX + "/events", json=delivery, headers=auth)
            assert answer.status_code == 200
            got = answer.json()
            assert [r["status"] for r in got["results"]] == ["accepted", "duplicate"]
            assert got["position_stored"] is True
            delivery["events"] = [event(2), event(3), event(4)]
            limited = await http.post(PREFIX + "/events", json=delivery, headers=auth)
            assert limited.status_code == 429
            assert 1 <= int(limited.headers["retry-after"]) <= 60
            # OP-27: delivered, duplicate and throttled events per provider.
            counted = registry.metrics["flow_ingress_events_total"].lines()
            assert 'flow_ingress_events_total{outcome="accepted",provider="demo"} 1' in counted
            assert 'flow_ingress_events_total{outcome="duplicate",provider="demo"} 1' in counted
            assert 'flow_ingress_events_total{outcome="throttled",provider="demo"} 3' in counted
            broken: Any
            for broken in (
                {"events": []},
                {"subscription": "s1", "epoch": 1, "events": [], "position": 3},
                [],
            ):
                r = await http.post(PREFIX + "/events", json=broken, headers=auth)
                assert r.status_code == 400
            huge = await http.post(
                PREFIX + "/events", content=b"x" * (2 * 1024 * 1024), headers=auth
            )
            assert huge.status_code == 413
            data = b"payload"
            # flow-control handed execution e1 to this provider (ADR 0080).
            await PgActions(c.env.pool).grant_execution(
                "demo", "e1", dt.datetime.now(dt.UTC) + dt.timedelta(minutes=1)
            )
            up = await http.post(
                PREFIX + "/artifacts",
                params={"execution": "e1"},
                content=data,
                headers={
                    **auth,
                    "Content-Type": "text/plain",
                    "X-Flow-Checksum": "sha256:" + hashlib.sha256(data).hexdigest(),
                },
            )
            assert up.status_code == 201
            ref = up.json()["ref"]
            token = c.ingress.artifact_token(ref, "e1")
            got_art = await http.get(
                PREFIX + "/artifacts/" + ref, headers={"Authorization": "Bearer " + token}
            )
            assert (got_art.status_code, got_art.content) == (200, data)
            assert (await http.get(PREFIX + "/artifacts/" + ref, headers=auth)).status_code == 401
            jobs = await http.get(PREFIX + "/actions", params={"max": 5}, headers=auth)
            assert (jobs.status_code, jobs.json()) == (200, {"jobs": []})
            bad = await http.get(PREFIX + "/actions", params={"max": "x"}, headers=auth)
            assert bad.status_code == 400
            r = await http.post(PREFIX + "/actions/1/result", json={"status": "x"}, headers=auth)
            assert (r.status_code, r.json()["reason"]) == (400, "invalid_answer")
            r = await http.post(
                PREFIX + "/actions/1/result", json={"status": "succeeded"}, headers=auth
            )
            assert r.status_code == 404
            # Callbacks need the provider certificate (create_secured_app).
            r = await http.post(PREFIX + "/callbacks/1", json={"status": "succeeded"}, headers=auth)
            assert (r.status_code, r.json()["reason"]) == (403, "mtls_required")

    run(body())
