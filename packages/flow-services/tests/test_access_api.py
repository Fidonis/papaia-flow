"""Folders, bindings, simulation and kill switches over the API (M2 WP4; SE-36, AR-22).

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_services.api import PREFIX

ADMIN = ("flow-admin",)


def _w(*roles: str) -> dict[str, str]:
    return auth(*roles, key=str(uuid.uuid4()))


async def _post(r: ApiRig, path: str, body: Any, headers: dict[str, str]) -> tuple[int, Any]:
    resp = await r.http.post(PREFIX + path, json=body, headers=headers)
    return resp.status_code, json.loads(resp.text)


def _binding(subject: str, role: str, kind: str = "person", **kw: str) -> dict[str, str]:
    return {
        "kind": kind,
        "subject": subject,
        "folder": "/team",
        "role": role,
        "environment": "dev",
    } | kw


def test_folders_and_bindings(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            status, out = await _post(r, "/access/folders", {"path": "/team"}, _w(*ADMIN))
            assert (status, out) == (201, {"path": "/team"})
            status, out = await _post(r, "/access/folders", {"path": "/team"}, _w(*ADMIN))
            assert (status, out["code"], out["detail"]) == (
                409,
                "FLOW-API-ACCESS-CHANGE-REFUSED",
                "folder_exists",
            )
            # A shared folder needs two person owners first (3.3).
            group = _binding("/g", "viewer", kind="group")
            status, out = await _post(r, "/access/bindings", group, _w(*ADMIN))
            assert out["detail"] == "folder_without_owner"
            ids = []
            for person in ("P-a", "P-b"):
                status, out = await _post(
                    r, "/access/bindings", _binding(person, "owner"), _w(*ADMIN)
                )
                assert status == 201, out  # noqa: PLR2004
                ids.append(out["id"])
            status, out = await _post(r, "/access/bindings", group, _w(*ADMIN))
            assert status == 201, out  # noqa: PLR2004
            listed = await r.http.get(
                f"{PREFIX}/access/bindings?folder=/team&environment=dev", headers=auth(*ADMIN)
            )
            assert [b["subject"] for b in listed.json()["bindings"]] == ["P-a", "P-b", "/g"]
            assert [b["id"] for b in listed.json()["bindings"]][:2] == ids
            # Revoking an owner would leave the shared folder with one owner.
            status, out = await _post(r, f"/access/bindings/{ids[0]}/revoke", {}, _w(*ADMIN))
            assert out["detail"] == "shared_folder_needs_two_owners"
            status, out = await _post(r, "/access/bindings/999999/revoke", {}, _w(*ADMIN))
            assert out["code"] == "FLOW-API-NOT-FOUND"
            status, out = await _post(r, "/access/bindings", group, _w(*ADMIN))
            assert out["detail"] == "binding_exists"
            for bad in (
                _binding("/g", "viewer", kind="group", environment="nowhere"),
                _binding("/g", "boss", kind="group"),
                _binding("/g", "viewer", kind="group", folder="team"),
            ):
                status, out = await _post(r, "/access/bindings", bad, _w(*ADMIN))
                assert out["code"] == "FLOW-API-INVALID-REQUEST", bad
            status, out = await _post(r, "/access/folders", {"path": "/x/y"}, _w(*ADMIN))
            assert out["detail"] == "parent_missing"
            status, out = await _post(r, "/access/folders", {"path": "/a/b/c/d/e"}, _w(*ADMIN))
            assert status in {400, 409}

    run(body())


def test_simulation_answers_per_action(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            ask: dict[str, Any] = {
                "subject": {"person_id": "P-x", "roles": ["flow-user"], "groups": []},
                "target": {"folder": "/", "environment": "dev"},
            }
            path = f"{PREFIX}/access/simulate"
            resp = await r.http.post(path, json=ask, headers=auth("flow-auditor"))
            decisions = {d["action"]: d for d in resp.json()["decisions"]}
            assert decisions["view_workflow"]["allowed"] is False
            assert decisions["view_workflow"]["reason"] == "no_binding"
            assert decisions["audit"]["reason"] == "no_role"
            ask["subject"]["groups"] = ["/flow/all"]  # owner and reviewer of the root in the rig
            resp = await r.http.post(path, json=ask, headers=auth("flow-auditor"))
            decisions = {d["action"]: d for d in resp.json()["decisions"]}
            assert decisions["start_workflow"]["allowed"] is True
            denied = await r.http.post(path, json=ask, headers=auth("flow-user"))
            assert denied.status_code == 403  # noqa: PLR2004
            bad = await r.http.post(
                path, json={"subject": [], "target": {}}, headers=auth("flow-auditor")
            )
            assert bad.json()["code"] == "FLOW-API-INVALID-REQUEST"

    run(body())


def test_kill_switch_pauses_and_releases(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            run_id = await r.start()
            await r.env.layer.claim("w", 1)
            on = {"scope": "folder:/demo", "on": True, "reason": "incident"}
            status, out = await _post(r, "/switches", on, _w("flow-operator"))
            assert status == 200, out  # noqa: PLR2004
            assert out["scope"] == "folder:demo"
            assert (await r.env.layer.run(run_id)).state == "paused"
            status, out = await _post(r, "/switches", {**on, "on": False}, _w("flow-operator"))
            assert out["on"] is False
            for bad, code in (
                # Installation-wide only under break-glass (SE-27, ADR 0060).
                ({"scope": "global", "on": True, "reason": "x"}, "FLOW-ACCESS-BREAKGLASS-INACTIVE"),
                ({"scope": "other:x", "on": True, "reason": "x"}, "FLOW-API-INVALID-REQUEST"),
                ({"scope": "folder:/demo", "on": "yes", "reason": "x"}, "FLOW-API-INVALID-REQUEST"),
                ({"scope": "workflow:nope", "on": True, "reason": "x"}, "FLOW-API-NOT-FOUND"),
                ({"scope": "folder:/demo", "on": True}, "FLOW-API-INVALID-REQUEST"),
            ):
                status, out = await _post(r, "/switches", bad, _w("flow-operator"))
                assert out["code"] == code, bad
            status, out = await _post(
                r,
                "/switches",
                {"scope": "workflow:hello", "on": True, "reason": "x"},
                _w("flow-operator"),
            )
            assert out.get("on") is True, out
            status, out = await _post(r, "/switches", on, _w("flow-user"))
            assert status == 403  # noqa: PLR2004

    run(body())
