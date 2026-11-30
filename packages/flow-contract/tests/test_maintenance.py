"""SE-96 a, T-70 (database): a new image of an accepted provider.

* unchanged capabilities with a valid signature of the approved publisher:
  one administrator suffices, the registration stays accepted;
* an invalid signature: refused, nothing changes;
* changed egress targets: a capability change, proposed for a second person
  while the approved registration stays in force (ADR 0100).
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from contract_support import manifest, reset_contract
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from engine_support import dsn, engine, run  # noqa: F401 - fixture
from publisher_support import DIGEST, IMAGE, OTHER_DIGEST, payload, pem, sign

from papaia_flow_contract.publisher import Publisher, SignatureRefusedError
from papaia_flow_contract.registry import MaintenanceError, Registry, build_free
from papaia_flow_contract.signing import public_key_text

KEY = ec.generate_private_key(ec.SECP256R1())
PUBLISHER = Publisher(IMAGE, (pem(KEY),))


def meter(version: str = "1.0.0", **spec: Any) -> dict[str, Any]:
    m = manifest("meter")
    m["metadata"]["version"] = version
    m["spec"].update(spec)
    return m


def test_build_fields_are_the_only_difference_of_a_maintenance_change() -> None:
    base = meter(conformance={"suite": "x", "levels": ["core"]})
    later = meter("1.0.1", conformance={"suite": "x", "levels": ["core", "pull"]})
    assert build_free(base) == build_free(later)
    assert build_free(base) != build_free(meter(egress=[{"host": "api.example"}]))
    changed = copy.deepcopy(base)
    changed["spec"]["triggers"][0]["title"] = {"en": "Other"}
    assert build_free(base) != build_free(changed)


async def _accepted(registry: Registry, **kw: Any) -> None:
    await registry.register(
        meter(),
        state="proposed",
        trust=kw.pop("trust", "operator"),
        signing_keys=kw.pop("signing_keys", ()),
        registered_by="P-adm1",
        publisher=kw.pop("publisher", PUBLISHER),
        image_digest=OTHER_DIGEST,
    )
    assert await registry.decide("meter", approve=True, actor="P-rev", reason="ok") == "accepted"


def test_maintenance_change_with_the_publishers_signature(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            await reset_contract(dsn)
            registry = Registry(env.pool)
            await _accepted(registry)
            row = await env.pool.fetchrow(
                "SELECT approved_publisher, approved_image_digest FROM flow_providers.providers"
            )
            assert row["approved_publisher"] == PUBLISHER.to_json()
            assert row["approved_image_digest"] == OTHER_DIGEST

            # An invalid signature is refused and changes nothing.
            stranger = ec.generate_private_key(ec.SECP256R1())
            pl, sig = sign(stranger, payload())
            with pytest.raises(SignatureRefusedError):
                await registry.maintain(
                    meter("1.0.1"), image_digest=DIGEST, payload=pl, signature=sig, actor="P-adm2"
                )
            # A valid signature of the publisher for another image is refused.
            pl, sig = sign(KEY, payload(digest=OTHER_DIGEST))
            with pytest.raises(SignatureRefusedError, match="wrong_digest"):
                await registry.maintain(
                    meter("1.0.1"), image_digest=DIGEST, payload=pl, signature=sig, actor="P-adm2"
                )
            target = await registry.target("meter")
            assert target.approved_manifest is not None
            assert target.approved_manifest["metadata"]["version"] == "1.0.0"

            # Unchanged capabilities, signed: one administrator suffices.
            pl, sig = sign(KEY, payload())
            state, digest = await registry.maintain(
                meter("1.0.1"), image_digest=DIGEST, payload=pl, signature=sig, actor="P-adm2"
            )
            assert state == "accepted"
            row = await env.pool.fetchrow(
                "SELECT state, manifest_digest, image_digest, approved_image_digest,"
                " approved_manifest, decided_by, decision_reason FROM flow_providers.providers"
            )
            assert (row["state"], row["manifest_digest"]) == ("accepted", digest)
            assert row["image_digest"] == row["approved_image_digest"] == DIGEST
            assert row["approved_manifest"]["metadata"]["version"] == "1.0.1"
            assert row["decided_by"] == "P-adm2"
            assert IMAGE in row["decision_reason"]

            # Changed egress targets: a capability change for a second person;
            # the approved registration stays in force (T-40).
            pl, sig = sign(KEY, payload(digest=OTHER_DIGEST))
            state, _ = await registry.maintain(
                meter("1.1.0", egress=[{"host": "api.example"}]),
                image_digest=OTHER_DIGEST,
                payload=pl,
                signature=sig,
                actor="P-adm2",
            )
            assert state == "proposed"
            target = await registry.target("meter")
            assert target.usable
            assert target.approved_manifest is not None
            assert "egress" not in target.approved_manifest["spec"]
            assert (
                await env.pool.fetchval(
                    "SELECT approved_image_digest FROM flow_providers.providers"
                )
                == DIGEST
            )
            # While a proposal is pending, no maintenance change is taken.
            pl, sig = sign(KEY, payload())
            with pytest.raises(MaintenanceError, match="not_accepted"):
                await registry.maintain(
                    meter("1.0.2"), image_digest=DIGEST, payload=pl, signature=sig, actor="P-adm2"
                )
            # The second person approves: publisher and image come with it.
            assert await registry.decide("meter", approve=True, actor="P-rev", reason="ok") == (
                "accepted"
            )
            assert (
                await env.pool.fetchval(
                    "SELECT approved_image_digest FROM flow_providers.providers"
                )
                == OTHER_DIGEST
            )

    run(body())


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"trust": "platform"}, "not_signed_image"),
        ({"trust": "external", "signing_keys": ("x",)}, "not_signed_image"),
        ({"publisher": None}, "no_publisher"),
    ],
)
def test_maintenance_needs_an_operator_image_with_a_publisher(
    dsn: str,  # noqa: F811
    kw: dict[str, Any],
    reason: str,
) -> None:
    async def body() -> None:
        async with engine(dsn) as env:
            await reset_contract(dsn)
            registry = Registry(env.pool)
            if kw.get("trust") == "external":
                kw["signing_keys"] = (_ed25519_key(),)
            await _accepted(registry, **kw)
            pl, sig = sign(KEY, payload())
            with pytest.raises(MaintenanceError, match=reason):
                await registry.maintain(
                    meter("1.0.1"), image_digest=DIGEST, payload=pl, signature=sig, actor="P-a"
                )
            with pytest.raises(LookupError):
                await registry.maintain(
                    manifest("nobody"), image_digest=DIGEST, payload=pl, signature=sig, actor="P-a"
                )

    run(body())


def _ed25519_key() -> str:
    return public_key_text(Ed25519PrivateKey.generate())
