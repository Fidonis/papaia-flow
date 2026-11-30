"""SE-96 a, T-70 over the API (ADR 0100): a flow-admin hands in a new image
with the publisher's signature. Unchanged capabilities are accepted at once,
an invalid signature is refused with nothing changed, changed egress targets
need a second person. Every step is in the governance chain."""

from __future__ import annotations

from typing import Any

from api_support import api_rig, auth
from contract_support import manifest
from cryptography.hazmat.primitives.asymmetric import ec
from engine_support import dsn, run  # noqa: F401 - fixture
from publisher_support import payload, pem, sign

from papaia_flow_services.api import PREFIX

IMAGE = "registry.example/acme/meter-provider"
NEW = "sha256:" + "c" * 64
OLD = "sha256:" + "d" * 64


def _signed(key: ec.EllipticCurvePrivateKey, digest: str) -> dict[str, str]:
    pl, sig = sign(key, payload(image=IMAGE, digest=digest))
    return {"payload": pl, "signature": sig}


def meter(version: str = "1.0.0", **spec: Any) -> dict[str, Any]:
    m = manifest("meter")
    m["metadata"]["version"] = version
    m["spec"].update(spec)
    return m


def test_maintenance_change_over_the_api(dsn: str) -> None:  # noqa: F811
    key = ec.generate_private_key(ec.SECP256R1())

    async def body() -> None:
        async with api_rig(dsn) as r:
            reg = await r.http.post(
                PREFIX + "/providers",
                json={
                    "manifest": meter(),
                    "publisher": {"image": IMAGE, "keys": [pem(key)]},
                    "image_digest": OLD,
                },
                headers=auth("flow-admin", sub="adm1", key="r1"),
            )
            assert (reg.status_code, reg.json()["state"]) == (201, "proposed")
            bad = await r.http.post(
                PREFIX + "/providers",
                json={"manifest": meter(), "publisher": {"image": "x", "keys": ["y"]}},
                headers=auth("flow-admin", sub="adm1", key="r2"),
            )
            assert (bad.status_code, bad.json()["code"]) == (400, "FLOW-API-INVALID-REQUEST")
            ok = await r.http.post(
                PREFIX + "/providers/meter/decision",
                json={"decision": "approve", "reason": "checked"},
                headers=auth("flow-reviewer", sub="rev", key="d1"),
            )
            assert ok.json()["state"] == "accepted"
            got = (await r.http.get(PREFIX + "/providers/meter", headers=auth("flow-user"))).json()
            assert got["publisher"] == {"image": IMAGE, "keys": 1}
            assert got["approved_image_digest"] == OLD

            def maintain(sub: str, k: str, *roles: str, **body: Any) -> Any:
                return r.http.post(
                    PREFIX + "/providers/meter/maintenance",
                    json={"manifest": meter("1.0.1"), "image_digest": NEW, **body},
                    headers=auth(*roles, sub=sub, key=k),
                )

            author = await maintain("aut", "m1", "flow-author", signature=_signed(key, NEW))
            assert author.status_code == 403
            stranger = ec.generate_private_key(ec.SECP256R1())
            refused = await maintain("adm2", "m2", "flow-admin", signature=_signed(stranger, NEW))
            assert (refused.status_code, refused.json()["code"]) == (
                403,
                "FLOW-PROVIDER-SIGNATURE-REFUSED",
            )
            got = (await r.http.get(PREFIX + "/providers/meter", headers=auth("flow-user"))).json()
            assert (got["version"], got["approved_image_digest"]) == ("1.0.0", OLD)

            done = await maintain("adm2", "m3", "flow-admin", signature=_signed(key, NEW))
            assert done.status_code == 200
            assert (done.json()["state"], done.json()["change"]) == ("accepted", "maintenance")
            got = (await r.http.get(PREFIX + "/providers/meter", headers=auth("flow-user"))).json()
            assert (got["version"], got["approved_image_digest"]) == ("1.0.1", NEW)
            assert got["decision"]["by"] == "P-adm2"

            changed = await r.http.post(
                PREFIX + "/providers/meter/maintenance",
                json={
                    "manifest": meter("1.1.0", egress=[{"host": "api.example"}]),
                    "image_digest": OLD,
                    "signature": _signed(key, OLD),
                },
                headers=auth("flow-admin", sub="adm2", key="m4"),
            )
            assert (changed.json()["state"], changed.json()["change"]) == (
                "proposed",
                "capability",
            )
            pending = await maintain("adm2", "m5", "flow-admin", signature=_signed(key, NEW))
            assert (pending.status_code, pending.json()["code"]) == (
                409,
                "FLOW-PROVIDER-NOT-MAINTAINABLE",
            )
            other = await r.http.post(
                PREFIX + "/providers/meter/maintenance",
                json={
                    "manifest": manifest("demo"),
                    "image_digest": NEW,
                    "signature": _signed(key, NEW),
                },
                headers=auth("flow-admin", sub="adm2", key="m6"),
            )
            assert other.status_code == 400

            chain = await r.env.pool.fetch(
                "SELECT body::jsonb->>'action' AS action, body::jsonb->>'object' AS object,"
                " body::jsonb->'detail'->>'phase' AS phase FROM flow_gov.chain ORDER BY seq"
            )
            maintained = [
                (c["object"], c["phase"]) for c in chain if c["action"] == "provider.maintained"
            ]
            assert (f"meter@{NEW}", "done") in maintained
            assert (f"meter@{NEW}", "failed") in maintained

    run(body())
