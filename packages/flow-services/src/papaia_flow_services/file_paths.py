"""Files placed on the host create only proposals (SE-12 c, OP-24, OP-26,
T-25, B-22; ADR 0068).

flow-control reads two optional directories:

* ``FLOW_OVERLAY_DIR``: the customer overlay (``overlay/flow/``);
* ``FLOW_ADDON_DIR``: workflows and providers an add-on brings along.

Every ``*.yaml`` or ``*.yml`` file there is handled once per content:

* a workflow definition becomes a **draft** deployment of its workflow
  (author ``file:<source>/<name>``); it runs only after the release path of
  the installation approved and activated it (ADR 0048);
* a provider manifest becomes a **proposed** registration (ADR 0050); a
  known provider keeps endpoint, trust level and signing keys, and its
  approved registration stays in force until a second person decides
  (ADR 0066);
* anything else has **no effect** (operational parameters of OP-26 are not
  read yet; the stricter rule holds).

In the stack the capabilities of other add-ons come from the platform
catalog (``FLOW_PLATFORM_CATALOG``, ADR 0136): the same pass hands what it
offers to the registry of links, with or without an add-on directory.

A file never activates, approves or changes anything in force. Symbolic
links, files over 1 MiB and files that are not valid are skipped. Each
outcome other than "unchanged" is one governance entry ``file.<outcome>``.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import asyncpg
import yaml

from papaia_flow_contract import spec as contract_spec
from papaia_flow_contract.registry import Registry as ProviderRegistry
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.schema import API_VERSION
from papaia_flow_release.environment import Environment
from papaia_flow_release.registry import Registry
from papaia_flow_services import governance, workflows
from papaia_flow_services.api_store import Deployments
from papaia_flow_services.links import Links
from papaia_flow_services.platform_catalog import PlatformCatalog

log = logging.getLogger("papaia.flow.files")

FILE_MAX_BYTES = 1024 * 1024
SOURCES = ("overlay", "addon")
SUFFIXES = (".yaml", ".yml")


@dataclass
class FilePaths:
    pool: asyncpg.Pool
    deployments: Deployments
    providers: ProviderRegistry
    # The capabilities and the environment a draft is planned against.
    registry: Callable[[], Awaitable[Registry]]
    environment: Callable[[], Awaitable[Environment]]
    dirs: tuple[tuple[str, Path], ...]
    # Links of add-ons (ADR 0115): ``<add-on>/papaia-app.yaml`` below the
    # add-on directory; None: the sections are not read.
    links: Links | None = None
    # The platform catalog (ADR 0136); None: stand-alone, sections only.
    catalog: PlatformCatalog | None = None
    _seen: dict[Path, str] = field(default_factory=dict)

    async def scan(self) -> dict[str, int]:
        """One pass over the directories; returns the count per outcome."""
        counts: dict[str, int] = {}
        addons = dict(self.dirs).get("addon")
        if self.links is not None and (addons is not None or self.catalog is not None):
            # Proposals, suspensions and retirements only (OP-108).
            # What fails there never keeps the workflow files unread.
            try:
                for outcome, n in (await self._links(self.links, addons)).items():
                    counts[f"link.{outcome}"] = counts.get(f"link.{outcome}", 0) + n
                await self.links.housekeeping()
            except Exception:  # noqa: BLE001 - the links are one reader of several
                log.warning("the links of add-ons could not be read", exc_info=True)
                counts["link.error"] = counts.get("link.error", 0) + 1
        for source, directory in self.dirs:
            if not directory.is_dir():
                continue
            for path in sorted(directory.iterdir()):
                if path.suffix not in SUFFIXES or path.is_symlink() or not path.is_file():
                    continue
                raw = path.read_bytes()[: FILE_MAX_BYTES + 1]
                digest = "sha256:" + hashlib.sha256(raw).hexdigest()
                if self._seen.get(path) == digest:
                    continue
                self._seen[path] = digest
                outcome, kind = await self._handle(source, path.name, raw)
                counts[outcome] = counts.get(outcome, 0) + 1
                if outcome != "unchanged":
                    await governance.append(
                        self.pool,
                        f"file.{outcome}",
                        object_kind="file",
                        object_id=f"{source}/{path.name}",
                        actor="flow-control",
                        detail={"source": source, "kind": kind, "digest": digest},
                    )
        return counts

    async def _links(self, registry: Links, addons: Path | None) -> dict[str, int]:
        """One pass of the registry over the catalog and the add-on
        directory. A catalog nothing is known about (never valid since the
        start) keeps the pass from running: no link is taken for removed."""
        if self.catalog is None:
            return await registry.scan(addons)
        offered = await asyncio.to_thread(self.catalog.offered)
        if offered is None:
            return {"busy": 1}
        return await registry.scan(addons, offered)

    async def _handle(self, source: str, name: str, raw: bytes) -> tuple[str, str]:
        text, data = _read(raw)
        if data is None:
            return "invalid", "too_large" if len(raw) > FILE_MAX_BYTES else "unreadable"
        author = f"file:{source}/{name}"
        if data.get("apiVersion") == API_VERSION and data.get("kind") == "Workflow":
            return await self._workflow(text, author), "workflow"
        if data.get("kind") == "Provider":
            if contract_spec.manifest_errors(data):
                return "invalid", "provider"
            return await self._provider(data, author), "provider"
        return "not_effective", str(data.get("kind") or "unknown")[:64]

    async def _workflow(self, text: str, author: str) -> str:
        try:
            planned = workflows.plan(text, await self.registry(), await self.environment())
            meta = workflows.metadata(text) if planned["ok"] else None
        except DefinitionError:
            return "invalid"
        if meta is None:
            return "invalid"
        known = await self.pool.fetchval(
            "SELECT true FROM flow_api.deployments WHERE workflow = $1"
            " AND definition_digest = $2 LIMIT 1",
            meta["name"],
            planned["definition_digest"],
        )
        if known:
            return "unchanged"
        await self.deployments.add(
            workflow=meta["name"],
            folder=meta["folder"],
            state="draft",
            definition=text,
            definition_digest=planned["definition_digest"],
            deployment_digest=planned["deployment_digest"],
            lock=planned["lock"],
            capabilities=planned["capabilities"],
            actor=author,
        )
        return "draft"

    async def _provider(self, manifest: dict[str, Any], author: str) -> str:
        name = str(manifest["metadata"]["name"])
        row = await self.pool.fetchrow(
            "SELECT manifest_digest, endpoint, trust, signing_keys"
            " FROM flow_providers.providers WHERE name = $1",
            name,
        )
        if row is not None and row["manifest_digest"] == contract_spec.manifest_digest(manifest):
            return "unchanged"
        try:
            await self.providers.register(
                manifest,
                state="proposed",
                endpoint=row["endpoint"] if row else None,
                trust=row["trust"] if row else "operator",
                signing_keys=tuple(row["signing_keys"] or ()) if row else (),
                registered_by=author,
            )
        except ValueError:
            return "invalid"
        return "proposed"


def _read(raw: bytes) -> tuple[str, dict[str, Any] | None]:
    """Text and mapping of a file; None when it is too large or no mapping."""
    if len(raw) > FILE_MAX_BYTES:
        return "", None
    try:
        text = raw.decode()
        data = yaml.safe_load(text)
    except (UnicodeDecodeError, yaml.YAMLError):
        return "", None
    return text, data if isinstance(data, dict) else None


def directories(env: dict[str, str]) -> tuple[tuple[str, Path], ...]:
    """The configured directories (none: the file paths are off)."""
    out = []
    for source, name in zip(SOURCES, ("FLOW_OVERLAY_DIR", "FLOW_ADDON_DIR"), strict=True):
        if env.get(name, "").strip():
            out.append((source, Path(env[name].strip())))
    return tuple(out)
