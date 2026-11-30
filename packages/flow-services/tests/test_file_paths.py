"""Overlay and add-on files create only drafts and proposals (SE-12 c,
OP-24, OP-26, T-25, B-22; ADR 0068). Needs ``FLOW_TEST_DSN``."""

from __future__ import annotations

import copy
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import yaml
from api_support import HELLO, reset_api, reset_governance
from contract_support import reset_contract
from engine_support import Env, dsn, engine, run  # noqa: F401 - fixture

from papaia_flow_contract.registry import Registry as ProviderRegistry
from papaia_flow_providers import files
from papaia_flow_release.environment import Environment
from papaia_flow_services import file_paths, governance, workflows
from papaia_flow_services.api_store import Deployments


@dataclass
class Rig:
    env: Env
    paths: file_paths.FilePaths
    providers: ProviderRegistry
    overlay: Path
    addon: Path

    async def deployments(self, workflow: str) -> list[tuple[str, str]]:
        rows = await self.env.pool.fetch(
            "SELECT state, created_by FROM flow_api.deployments WHERE workflow = $1 ORDER BY id",
            workflow,
        )
        return [(r["state"], r["created_by"]) for r in rows]

    async def actions(self) -> list[tuple[str, str]]:
        entries, _ = await governance.load(self.env.pool)
        bodies = [json.loads(e.body) for e in entries]
        return [(b["action"], b["object"]) for b in bodies if b["action"].startswith("file.")]


@asynccontextmanager
async def rig(dsn: str, tmp_path: Path) -> AsyncIterator[Rig]:  # noqa: F811
    async with engine(dsn) as env:
        await reset_api(dsn)
        await reset_contract(dsn)
        await reset_governance(dsn)
        providers = ProviderRegistry(env.pool)
        overlay, addon = tmp_path / "overlay", tmp_path / "addon"
        overlay.mkdir()
        addon.mkdir()

        async def registry() -> object:
            return workflows.shipped_registry()

        async def environment() -> Environment:
            return Environment("dev")

        paths = file_paths.FilePaths(
            env.pool,
            Deployments(env.pool),
            providers,
            registry,  # type: ignore[arg-type]
            environment,
            (("overlay", overlay), ("addon", addon)),
        )
        yield Rig(env, paths, providers, overlay, addon)


def test_definition_files_create_drafts_only(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    """T-25: an overlay file and an add-on workflow become drafts, never active."""

    async def body() -> None:
        async with rig(dsn, tmp_path) as r:
            (r.overlay / "hello.yaml").write_text(HELLO)
            (r.addon / "addon.yml").write_text(HELLO.replace("name: hello", "name: addon-hello"))
            assert await r.paths.scan() == {"draft": 2}
            assert await r.deployments("hello") == [("draft", "file:overlay/hello.yaml")]
            assert await r.deployments("addon-hello") == [("draft", "file:addon/addon.yml")]
            # The same content again, also after a restart: nothing new.
            assert await r.paths.scan() == {}
            r.paths._seen.clear()  # noqa: SLF001 - a restart forgets what it saw
            assert await r.paths.scan() == {"unchanged": 2}
            # A changed file is another draft; still nothing active.
            (r.overlay / "hello.yaml").write_text(HELLO.replace("duration: 1h", "duration: 2h"))
            assert await r.paths.scan() == {"draft": 1}
            assert [s for s, _ in await r.deployments("hello")] == ["draft", "draft"]
            assert await r.actions() == [
                ("file.draft", "overlay/hello.yaml"),
                ("file.draft", "addon/addon.yml"),
                ("file.draft", "overlay/hello.yaml"),
            ]

    run(body())


def test_provider_file_is_only_proposed(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    """B-22: a provider file is a proposal; an approved registration stays in force."""

    async def body() -> None:
        async with rig(dsn, tmp_path) as r:
            await r.providers.register(files.MANIFEST, endpoint="https://files:8443")
            changed = copy.deepcopy(files.MANIFEST)
            changed["spec"]["actions"][0]["title"] = {"en": "Write file and more"}
            (r.overlay / "files.yaml").write_text(yaml.safe_dump(changed))
            other = copy.deepcopy(files.MANIFEST)
            other["metadata"]["name"] = "files_two"
            (r.addon / "two.yaml").write_text(yaml.safe_dump(other))
            assert await r.paths.scan() == {"proposed": 2}
            known = await r.providers.target("files")
            assert (known.state, known.endpoint, known.usable) == (
                "proposed",
                "https://files:8443",
                True,
            )
            assert known.approved_manifest == files.MANIFEST
            new = await r.providers.target("files_two")
            assert (new.state, new.usable) == ("proposed", False)
            row = await r.env.pool.fetchrow(
                "SELECT registered_by FROM flow_providers.providers WHERE name = 'files'"
            )
            assert row["registered_by"] == "file:overlay/files.yaml"

    run(body())


def test_other_files_have_no_effect(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    """OP-26 parameters are not read; invalid, large and linked files are skipped."""

    async def body() -> None:
        async with rig(dsn, tmp_path) as r:
            (r.overlay / "limits.yaml").write_text(
                "kind: OperationalParameters\nlimits: {workflow: 2}\n"
            )
            (r.overlay / "broken.yaml").write_text("a: [\n")
            (r.overlay / "invalid.yaml").write_text(HELLO.replace("wait@1", "nope@1"))
            (r.overlay / "big.yaml").write_bytes(b"a: " + b"x" * file_paths.FILE_MAX_BYTES)
            (r.overlay / "notes.txt").write_text(HELLO)
            (tmp_path / "outside.yaml").write_text(HELLO)
            (r.overlay / "link.yaml").symlink_to(tmp_path / "outside.yaml")
            assert await r.paths.scan() == {"not_effective": 1, "invalid": 3}
            assert await r.deployments("hello") == []
            assert sorted(await r.actions()) == [
                ("file.invalid", "overlay/big.yaml"),
                ("file.invalid", "overlay/broken.yaml"),
                ("file.invalid", "overlay/invalid.yaml"),
                ("file.not_effective", "overlay/limits.yaml"),
            ]
            # Without directories the file paths are off.
            assert file_paths.directories({}) == ()
            assert file_paths.directories({"FLOW_ADDON_DIR": " /a "}) == (("addon", Path("/a")),)

    run(body())
