"""Signed bundles of the installation: its key, the trust store, the export
and the origin of imported drafts (ADR 0114).

* :class:`Exporter` runs in flow-control, which holds the export key: it
  builds the bundle of a versioned deployment from the database and signs
  its manifest (Ed25519, with a prefix of its own, so the signature can
  stand for nothing else the key signs). The same deployment always gives
  the same bytes.
* :class:`Publishers` is the trust store: public keys of other publishers,
  proposed by one person and accepted by another. flow-control writes it.
* :func:`signer_of` is the check of flow-api before an import: the own keys
  of the installation and the accepted publishers are trusted, nothing else.
* :class:`Origins` records with a draft where it came from, for good.

The format itself is :mod:`papaia_flow_release.bundle`.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import asyncpg
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from papaia_flow_contract.signing import public_key_text
from papaia_flow_definition.strict_yaml import load
from papaia_flow_release import bundle
from papaia_flow_services import governance
from papaia_flow_services.api_store import Deployments
from papaia_flow_services.federation import b64, unb64
from papaia_flow_services.four_eyes import person_rule
from papaia_flow_services.versions import Versions

OWN = "own"
PUBLISHER = "publisher"
UNTRUSTED = "none"
SUBFLOW_DEPTH = 8


class PublisherError(Exception):
    """A refused change of the trust store; ``reason`` is machine-readable."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def public_key(text: Any) -> Ed25519PublicKey:
    """An Ed25519 public key from its 32 raw bytes in base64."""
    try:
        return Ed25519PublicKey.from_public_bytes(base64.b64decode(str(text), validate=True))
    except (binascii.Error, ValueError) as exc:
        raise ValueError("public_key is an Ed25519 public key, 32 bytes in base64") from exc


def sign(document: dict[str, Any], key: Ed25519PrivateKey) -> dict[str, Any]:
    """``document`` with the signature of ``key`` over its manifest."""
    value = key.sign(bundle.signed_message(document["manifest"]))
    signature = {
        "algorithm": "ed25519",
        "key_id": governance.key_id(key.public_key()),
        "value": b64(value),
    }
    return {**document, "signature": signature}


async def register_key(pool: asyncpg.Pool, key: Ed25519PrivateKey) -> str:
    """Publish the public half of the export key (flow-control, at start and
    before it signs); earlier keys stay listed."""
    key_id = governance.key_id(key.public_key())
    await pool.execute(
        "INSERT INTO flow_api.export_keys (key_id, public_key) VALUES ($1, $2)"
        " ON CONFLICT (key_id) DO NOTHING",
        key_id,
        public_key_text(key),
    )
    return key_id


async def export_key(pool: asyncpg.Pool) -> dict[str, Any] | None:
    """The key this installation signs with now, public half only."""
    row = await pool.fetchrow(
        "SELECT key_id, public_key FROM flow_api.export_keys ORDER BY created_at DESC LIMIT 1"
    )
    if row is None:
        return None
    installation = await pool.fetchval("SELECT id FROM flow_api.installation")
    return {
        "algorithm": "ed25519",
        "key_id": row["key_id"],
        "public_key": row["public_key"],
        "installation": None if installation is None else str(installation),
    }


@dataclass(frozen=True)
class Signer:
    key_id: str | None
    name: str | None
    trust: str  # own | publisher | none

    def to_dict(self) -> dict[str, Any]:
        return {"key_id": self.key_id, "name": self.name, "trust": self.trust}


async def signer_of(pool: asyncpg.Pool, document: dict[str, Any]) -> Signer:
    """Who signed ``document`` and whether this installation trusts the key.
    A signature of a trusted key that does not hold is tampering
    (:class:`~papaia_flow_release.bundle.BundleError`); a signature of an
    unknown key cannot be checked and counts as none."""
    signature = document.get("signature")
    if signature is None:
        return Signer(None, None, UNTRUSTED)
    key_id = str(signature["key_id"])
    own = await pool.fetchval(
        "SELECT public_key FROM flow_api.export_keys WHERE key_id = $1", key_id
    )
    listed = await pool.fetchrow(
        "SELECT public_key, name FROM flow_api.bundle_publishers"
        " WHERE key_id = $1 AND state = 'accepted'",
        key_id,
    )
    if own is None and listed is None:
        return Signer(key_id, None, UNTRUSTED)
    text = own if own is not None else listed["public_key"]
    try:
        public_key(text).verify(
            unb64(str(signature["value"])), bundle.signed_message(document["manifest"])
        )
    except (InvalidSignature, ValueError) as exc:
        raise bundle.BundleError("tampered", "the signature does not fit the manifest") from exc
    if own is not None:
        return Signer(key_id, None, OWN)
    return Signer(key_id, listed["name"], PUBLISHER)


# -- trust store ---------------------------------------------------------------------


def _publisher(row: asyncpg.Record) -> dict[str, Any]:
    out = dict(row)
    for name in ("proposed_at", "decided_at"):
        out[name] = out[name].isoformat() if out[name] is not None else None
    return out


@dataclass
class Publishers:
    pool: asyncpg.Pool

    async def listing(self) -> list[dict[str, Any]]:
        rows = await self.pool.fetch("SELECT * FROM flow_api.bundle_publishers ORDER BY name")
        return [_publisher(r) for r in rows]

    async def get(self, key_id: str) -> dict[str, Any] | None:
        row = await self.pool.fetchrow(
            "SELECT * FROM flow_api.bundle_publishers WHERE key_id = $1", key_id
        )
        return None if row is None else _publisher(row)

    async def propose(self, *, name: str, key: str, actor: str) -> dict[str, Any]:
        """Propose a publisher key; a rejected one may be proposed again."""
        name = name.strip()
        if not 1 <= len(name) <= 120:  # noqa: PLR2004 - column bound
            raise ValueError("name has 1 to 120 characters")
        key_id = governance.key_id(public_key(key))
        row = await self.pool.fetchrow(
            "INSERT INTO flow_api.bundle_publishers (key_id, public_key, name, state,"
            " proposed_by) VALUES ($1, $2, $3, 'proposed', $4)"
            " ON CONFLICT (key_id) DO UPDATE SET name = EXCLUDED.name, state = 'proposed',"
            " proposed_by = EXCLUDED.proposed_by, proposed_at = clock_timestamp(),"
            " approved_by = NULL, decided_at = NULL, reason = ''"
            " WHERE flow_api.bundle_publishers.state = 'rejected' RETURNING key_id, state",
            key_id,
            key,
            name,
            actor,
        )
        if row is None:
            raise PublisherError("known")
        return dict(row)

    async def decide(
        self, key_id: str, *, approve: bool, actor: str, reason: str, four_eyes: bool = True
    ) -> dict[str, Any]:
        """Accept a proposed key (by the person who proposed it only while
        ``four_eyes`` is off, flagged ``selbstfreigabe``; ADR 0186), or
        reject a proposed or accepted one."""
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT state, proposed_by FROM flow_api.bundle_publishers"
                " WHERE key_id = $1 FOR UPDATE",
                key_id,
            )
            if row is None:
                raise LookupError(key_id)
            if row["state"] == "rejected" or (approve and row["state"] != "proposed"):
                raise PublisherError("not_proposed")
            rule = person_rule(four_eyes, earlier=[row["proposed_by"]], approver=actor)
            if approve and not rule.allowed:
                raise PublisherError("same_person")
            state = "accepted" if approve else "rejected"
            await con.execute(
                "UPDATE flow_api.bundle_publishers SET state = $2, approved_by = $3,"
                " decided_at = clock_timestamp(), reason = $4 WHERE key_id = $1",
                key_id,
                state,
                actor if approve else None,
                reason[:500],
            )
        return {"key_id": key_id, "state": state, **(rule.detail() if approve else {})}


# -- export (flow-control) -----------------------------------------------------------


class NotCheckedError(Exception):
    """The bundle would carry a definition whose sight flow-api did not
    check (the deployments changed between its check and the export)."""


async def exported_deployment(
    pool: asyncpg.Pool, deployments: Deployments, workflow: str, version: str | None
) -> dict[str, Any] | None:
    """The deployment an export of ``workflow`` starts from: the active
    one, or the one that was active last as ``version``."""
    if version is None:
        return await deployments.active(workflow)
    digest = await Versions(pool).deployment_digest(workflow, version)
    return None if digest is None else await deployments.by_digest(digest)


async def closure(deployments: Deployments, root: dict[str, Any]) -> list[dict[str, Any]]:
    """``root`` and the deployments its ``subflow`` steps pin, once each:
    every definition a bundle of ``root`` carries. flow-api checks the
    caller's sight of each (it decides who may have a bundle); flow-control
    builds the bundle from the same list."""
    found = {root["workflow"]: root}
    level = [root]
    for _ in range(SUBFLOW_DEPTH):
        digests = sorted(
            {d for dep in level for d in ((dep.get("lock") or {}).get("subflows") or {}).values()}
        )
        level = []
        for digest in digests:
            child = await deployments.by_digest(str(digest))
            if child is not None and child["workflow"] not in found:
                found[child["workflow"]] = child
                level.append(child)
    return [root, *sorted((d for d in found.values() if d is not root), key=_by_name)]


class PersonsError(Exception):
    """The definitions state person identifiers themselves and the exporter
    did not say that they may leave; ``places`` names where, never who."""

    def __init__(self, places: list[str]) -> None:
        super().__init__(", ".join(places))
        self.places = places


@dataclass
class Exporter:
    pool: asyncpg.Pool
    deployments: Deployments
    environment: str
    key: Ed25519PrivateKey

    async def _deployment(self, workflow: str, version: str | None) -> dict[str, Any] | None:
        return await exported_deployment(self.pool, self.deployments, workflow, version)

    async def _authors(self, dep: dict[str, Any]) -> int:
        row = await self.pool.fetchrow(
            "SELECT authors, submitter FROM flow_api.releases WHERE workflow = $1"
            " AND definition_digest = $2 ORDER BY id DESC LIMIT 1",
            dep["workflow"],
            dep["definition_digest"],
        )
        if row is None:
            return 0
        return len({*row["authors"], row["submitter"]} - {""})

    async def export(
        self,
        workflow: str,
        version: str | None = None,
        checked: frozenset[str] | None = None,
        *,
        include_persons: bool = False,
    ) -> dict[str, Any] | None:
        """The signed bundle of ``workflow`` (its active deployment, or the
        deployment that was active last as ``version``); None when there is
        no such deployment or it never got a version. ``checked`` names the
        workflows whose sight flow-api checked for the caller: a bundle that
        would carry another definition is not built
        (:class:`NotCheckedError`).

        A definition that states person identifiers itself is refused with
        :class:`PersonsError`; with ``include_persons`` it is exported and
        the bundle names the places (``content.persons``)."""
        versions = Versions(self.pool)
        root = await self._deployment(workflow, version)
        if root is None or root["workflow"] != workflow:
            return None
        number = await versions.known(workflow, root["definition_digest"])
        if number is None:
            return None
        deployments = await closure(self.deployments, root)
        if checked is not None and not {d["workflow"] for d in deployments} <= checked:
            raise NotCheckedError
        if len(deployments) > bundle.MAX_DEFINITIONS:
            raise bundle.BundleError("size", f"more than {bundle.MAX_DEFINITIONS} definitions")
        contracts = {
            str(name): str(entry.get("contract", ""))
            for dep in deployments
            for name, entry in ((dep.get("lock") or {}).get("connections") or {}).items()
        }
        documents = [load(dep["definition"]).data for dep in deployments]
        places = [
            f"{dep['workflow']}: {place}"
            for dep, data in zip(deployments, documents, strict=True)
            for place in sorted(bundle.literal_persons(data))
        ]
        if places and not include_persons:
            raise PersonsError(places)
        installation = await self.pool.fetchval("SELECT id FROM flow_api.installation")
        content: dict[str, Any] = {
            "workflow": workflow,
            "version": number,
            "environment": self.environment,
            "origin": {"installation": None if installation is None else str(installation)},
            "data_class": str(load(root["definition"]).data["spec"].get("data_class", "")),
            "capabilities": sorted({str(c) for dep in deployments for c in dep["capabilities"]}),
            "authors": await self._authors(root),
            "changelog": [
                {k: v[k] for k in ("version", "bump", "reasons", "change_note", "changes")}
                for v in reversed(await versions.listing(workflow, upto=number))
            ],
            "definitions": [
                {
                    "workflow": dep["workflow"],
                    "role": "root" if dep is root else "subflow",
                    "version": await versions.known(dep["workflow"], dep["definition_digest"]),
                    "definition": dep["definition"],
                    "definition_digest": dep["definition_digest"],
                }
                for dep in deployments
            ],
            "requires": bundle.requirements(documents, contracts, await link_providers(self.pool)),
        }
        if places:
            content["persons"] = places
        await register_key(self.pool, self.key)
        document = sign(bundle.build(content), self.key)
        text = bundle.text_of(document)
        if len(text.encode("utf-8")) > bundle.MAX_BYTES:
            raise bundle.BundleError("size", f"larger than {bundle.MAX_BYTES} bytes")
        return {
            "bundle": text,
            "bundle_digest": bundle.digest_of(document["manifest"]),
            "persons": places,
            "source": {
                "workflow": workflow,
                "version": number,
                "definition_digest": root["definition_digest"],
                "deployment_digest": root["deployment_digest"],
            },
        }


async def link_providers(pool: asyncpg.Pool) -> dict[str, str]:
    """Provider name to add-on of every link that was approved here once."""
    rows = await pool.fetch(
        "SELECT provider, addon FROM flow_api.links WHERE approved_declaration IS NOT NULL"
    )
    return {r["provider"]: r["addon"] for r in rows}


def _by_name(dep: dict[str, Any]) -> str:
    return str(dep["workflow"])


# -- origin of drafts ----------------------------------------------------------------


@dataclass(frozen=True)
class Origin:
    kind: str  # import | clone
    bundle_digest: str
    signer: Signer
    imported_by: str
    derived_from: dict[str, Any] | None = None

    @property
    def untrusted(self) -> bool:
        return self.signer.trust == UNTRUSTED


@dataclass
class Origins:
    pool: asyncpg.Pool

    @staticmethod
    async def record(con: asyncpg.Connection, deployment: dict[str, Any], origin: Origin) -> None:
        await con.execute(
            "INSERT INTO flow_api.deployment_origins (deployment_id, workflow,"
            " definition_digest, kind, bundle_digest, signer, untrusted, imported_by,"
            " derived_from) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)",
            deployment["id"],
            deployment["workflow"],
            deployment["definition_digest"],
            origin.kind,
            origin.bundle_digest,
            origin.signer.key_id,
            origin.untrusted,
            origin.imported_by,
            origin.derived_from,
        )

    async def known(self, workflow: str, definition_digest: str) -> bool:
        """Whether this definition of ``workflow`` came in as a bundle or a clone."""
        found: bool = await self.pool.fetchval(
            "SELECT EXISTS (SELECT 1 FROM flow_api.deployment_origins"
            " WHERE workflow = $1 AND definition_digest = $2)",
            workflow,
            definition_digest,
        )
        return found

    async def annotate(self, deployments: Iterable[dict[str, Any]]) -> None:
        """Set ``origin`` on the deployment views that have one."""
        items = {d["id"]: d for d in deployments}
        rows = await self.pool.fetch(
            "SELECT * FROM flow_api.deployment_origins WHERE deployment_id = ANY($1::bigint[])",
            sorted(items),
        )
        for row in rows:
            items[row["deployment_id"]]["origin"] = {
                "kind": row["kind"],
                "bundle_digest": row["bundle_digest"],
                "signer": row["signer"],
                "untrusted_origin": row["untrusted"],
                "derived_from": row["derived_from"],
            }
