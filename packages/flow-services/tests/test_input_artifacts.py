"""Artifacts of a run handed to a provider step (AR-62, ADR 0096)."""

from __future__ import annotations

import datetime as dt
import hashlib
from typing import Any

import pytest
from contract_support import contract
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_contract import ingress as ing
from papaia_flow_contract.actions import PgActions
from papaia_flow_services.input_artifacts import REFUSED, hand_over, references


def _sum(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _ref(art: ing.Artifact) -> dict[str, Any]:
    return {"ref": art.ref, "sha256": art.sha256, "size": art.size, "media_type": art.media_type}


def test_references_are_found_in_nested_input() -> None:
    a = {"ref": "art_" + "1" * 32, "sha256": "sha256:x"}
    assert references({"x": [{"y": a}], "ref": "art_nope"}) == [a]
    assert references({"ref": "art_" + "1" * 32}) == []  # no checksum: no reference


def test_only_artifacts_of_the_run_are_handed_over(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            inst, _ = await c.leased()
            until = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=60)
            for execution in ("5:fetch:1", "6:fetch:1"):
                await PgActions(c.env.pool).grant_execution(inst.provider, execution, until)
            own = await c.ingress.put_artifact(
                inst, b"%PDF-1", _sum(b"%PDF-1"), "application/pdf", execution="5:fetch:1"
            )
            other = await c.ingress.put_artifact(
                inst, b"other", _sum(b"other"), "text/plain", execution="6:fetch:1"
            )
            hook = await c.ingress.put_artifact(
                inst, b"{}", _sum(b"{}"), "application/json", subscription="s1"
            )

            async def give(config: Any, trigger: Any = None) -> tuple[Any, str]:
                return await hand_over(
                    c.env.pool,
                    c.ingress,
                    run_id=5,
                    execution="5:text:1",
                    trigger=trigger or {},
                    config=config,
                )

            config: dict[str, Any] = {"input": {"artifact": _ref(own), "max_pages": 2}}
            handed, refused = await give(config)
            assert refused == ""
            assert "token" not in config["input"]["artifact"]  # the stored call stays clean
            token = handed["input"]["artifact"]["token"]
            assert handed["input"]["max_pages"] == 2  # noqa: PLR2004
            assert await c.ingress.get_artifact(own.ref, token) == (b"%PDF-1", "application/pdf")
            with pytest.raises(ing.ForbiddenError):
                await c.ingress.get_artifact(other.ref, token)
            # Another run's artifact, a changed checksum, an unknown reference.
            assert (await give({"input": {"artifact": _ref(other)}}))[1] == REFUSED
            changed = {**_ref(own), "sha256": _sum(b"x")}
            assert (await give({"input": {"artifact": changed}}))[1] == REFUSED
            unknown = {**_ref(own), "ref": "art_" + "0" * 32}
            assert (await give({"input": {"a": [unknown]}}))[1] == REFUSED
            # The body of the trigger's subscription belongs to the run.
            body_ref = {"input": {"artifact": _ref(hook)}}
            assert (await give(body_ref))[1] == REFUSED
            assert (await give(body_ref, {"flowsubscription": "s1"}))[1] == ""
            # Without references nothing changes.
            plain = {"input": {"text": "a"}}
            assert await give(plain) == (plain, "")

    run(body())
