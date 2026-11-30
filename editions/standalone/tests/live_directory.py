"""Live helper of ``test_directory_live.py`` in flow-control (FLO-18, FLO-17).

Not collected by pytest: it needs a running installation. It runs in
flow-control, which holds the key of the directory client and the database
role of the directory::

    docker compose -p <project> exec -T flow-control python3 - < live_directory.py

and reads one JSON object on standard input with ``action``:

* ``directory``: waits up to ``wait_s`` seconds until ``admin`` is an
  active person of ``flow_directory.persons``; prints the user names of the
  active persons that are not check persons and their person ids;
* ``rights``: gets a token of the directory client as the reconciliation
  does and prints what it carries (``azp``, ``aud``, the realm-management
  roles, realm roles, scope) and the status of a read and of a write of the
  administration API with it; the token itself is never printed;
* ``check-users``: with the token of the directory client (it reads
  users), the user names of the realm that are check persons of the smoke
  test (``flow-check-<n>``), to show that none is left after a run;
* ``use-right``: the fixture of the right of use of ``connection`` for the
  person ``person`` (id), or with ``kind`` ``service`` for the service
  identity ``person`` names, in the environment of the installation;
* ``designation``: the fixture of a designation ``kind`` (for example
  ``data_owner``) of the person ``person`` (id) for the folder ``path``;
* ``folder``: the fixture of the deputy test, a folder ``path`` with the
  persons ``owners`` (ids) as owners, through the access store of Flow with
  its audit entries;
* ``step-evidence``: for the run ``run`` (id), per step its status, error
  class, error code and reason code, and how many secret references were
  issued and redeemed for the run; a provider's message only when it is a
  plain phrase of letters (never a value, a token or a secret);
* ``runs``: id and state of the runs of the workflow ``workflow``, oldest
  first.

It prints one JSON object.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import sys
import time
from typing import Any

# The core of the image, in flow-control; not installed next to the edition.
from papaia_flow_engine import pool as engine_pool  # type: ignore[import-not-found]
from papaia_flow_engine.pg import PgExecutionLayer  # type: ignore[import-not-found]
from papaia_flow_services import secret_files, wiring  # type: ignore[import-not-found]

ACTIVE = (
    "SELECT user_name, person_id FROM flow_directory.persons p WHERE p.active AND NOT EXISTS"
    " (SELECT 1 FROM flow_directory.check_persons c WHERE c.person_id = p.person_id)"
)


def _claims(token: str) -> dict[str, Any]:
    part = token.split(".")[1]
    found: dict[str, Any] = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    return found


async def _pool(env: dict[str, str]) -> Any:
    return await engine_pool.create_pool(
        env["FLOW_DSN"], min_size=1, max_size=2, application_name="flow-live-check"
    )


async def directory(env: dict[str, str], given: dict[str, Any]) -> dict[str, Any]:
    pool = await _pool(env)
    try:
        ends = time.monotonic() + float(given.get("wait_s", 120))
        while True:
            rows = await pool.fetch(ACTIVE)
            active = {r["user_name"]: r["person_id"] for r in rows}
            if given["admin"] in active or time.monotonic() >= ends:
                return {"active": sorted(active), "ids": active}
            await asyncio.sleep(5)
    finally:
        await pool.close()


async def rights(env: dict[str, str]) -> dict[str, Any]:
    reader = wiring.keycloak_directory_reader(env)
    token = await reader.token()
    claims = _claims(token)
    headers = {"Authorization": f"Bearer {token}"}
    read = await reader.http.get(f"{reader.admin_base}/users", params={"max": 1}, headers=headers)
    write = await reader.http.post(
        f"{reader.admin_base}/users", json={"username": "live-check-refused"}, headers=headers
    )
    roles = await reader.http.get(f"{reader.admin_base}/roles", headers=headers)
    return {
        "azp": claims.get("azp"),
        "aud": claims.get("aud"),
        "iss": claims.get("iss"),
        "management_roles": sorted(
            (claims.get("resource_access") or {}).get("realm-management", {}).get("roles", [])
        ),
        "other_clients": sorted(set(claims.get("resource_access") or {}) - {"realm-management"}),
        "realm_roles": sorted((claims.get("realm_access") or {}).get("roles", [])),
        "scope": claims.get("scope"),
        "admin_base": reader.admin_base,
        "read_users": read.status_code,
        "write_user": write.status_code,
        "read_roles": roles.status_code,
    }


async def check_users(env: dict[str, str]) -> dict[str, Any]:
    reader = wiring.keycloak_directory_reader(env)
    token = await reader.token()
    answer = await reader.http.get(
        f"{reader.admin_base}/users",
        params={"search": "flow-check-", "max": 100},
        headers={"Authorization": f"Bearer {token}"},
    )
    users = answer.json() if answer.status_code == 200 else []  # noqa: PLR2004
    names = sorted(
        str(u.get("username")) for u in users
        if re.fullmatch(r"flow-check-[0-9]+", str(u.get("username", "")))
    )  # fmt: skip
    return {"status": answer.status_code, "check_users": names}


async def folder(env: dict[str, str], given: dict[str, Any]) -> dict[str, Any]:
    from papaia_flow_access.model import (  # type: ignore[import-not-found]  # noqa: PLC0415
        FolderRole,
        SubjectKind,
    )
    from papaia_flow_services.access_store import (  # type: ignore[import-not-found]  # noqa: PLC0415
        AccessStore,
    )

    pool = await _pool(env)
    try:
        store = AccessStore(pool)
        await store.create_folder(given["path"], actor="host:live-check")
        for owner in given["owners"]:
            await store.bind(
                SubjectKind.PERSON, owner, given["path"], FolderRole.OWNER, "prod",
                "host:live-check",
            )  # fmt: skip
        return {"folders": await store.folders()}
    finally:
        await pool.close()


async def use_right(env: dict[str, str], given: dict[str, Any]) -> dict[str, Any]:
    """Fixture: the right of use of ``connection`` for the person ``person``,
    as an administrator gives it in the console."""
    from papaia_flow_services.connections import (  # type: ignore[import-not-found]  # noqa: PLC0415
        UseRights,
    )

    pool = await _pool(env)
    try:
        kind = "service" if given.get("kind") == "service" else "person"
        right = await UseRights(pool).grant(
            given["connection"], kind, given["person"], "prod", actor="host:live-check"
        )
        return {"right": right}
    finally:
        await pool.close()


async def designation(env: dict[str, str], given: dict[str, Any]) -> dict[str, Any]:
    """Fixture: the person ``person`` designated ``kind`` of the folder ``path``,
    as an owner of the folder names it in the console."""
    from papaia_flow_services.access_store import (  # noqa: PLC0415
        AccessStore,
    )

    pool = await _pool(env)
    try:
        found = await AccessStore(pool).designate(
            given["kind"], given["person"], given["path"], actor="host:live-check"
        )
        return {"designation": found}
    finally:
        await pool.close()


_PHRASE = re.compile(r"^[A-Za-z][A-Za-z _-]{0,79}$")


async def step_evidence(env: dict[str, str], given: dict[str, Any]) -> dict[str, Any]:
    pool = await _pool(env)
    run = int(given["run"])
    try:
        # The run as the execution layer shows it (its tables are its own);
        # epoch 0 reads only, as flow-api does.
        view = await PgExecutionLayer(pool, 0).run(run)
        steps = []
        for idx, step in enumerate(view.steps):
            error = json.loads(step.error) if isinstance(step.error, str) else step.error
            error = error if isinstance(error, dict) else {}
            # The engine keeps the worker's answer as the detail of the error.
            found = error.get("detail")
            detail: dict[str, Any] = found if isinstance(found, dict) else {}
            message = detail.get("message")
            steps.append({
                "idx": idx, "status": step.status, "attempts": step.attempts,
                "class": error.get("class"), "code": error.get("code") or detail.get("code"),
                "reason": detail.get("reason"),
                "message": message if isinstance(message, str) and _PHRASE.match(message) else None,
            })  # fmt: skip
        refs = await pool.fetchrow(
            "SELECT count(*) AS issued, count(redeemed_at) AS redeemed"
            " FROM flow_secrets.references WHERE run_id = $1",
            run,
        )
        return {"steps": steps, "issued": refs["issued"], "redeemed": refs["redeemed"]}
    finally:
        await pool.close()


async def runs(env: dict[str, str], given: dict[str, Any]) -> dict[str, Any]:
    pool = await _pool(env)
    try:
        found = await PgExecutionLayer(pool, 0).runs(workflow=str(given["workflow"]))
        return {"runs": [{"run": r.run_id, "state": r.state} for r in reversed(found)]}
    finally:
        await pool.close()


def main() -> int:
    given = json.loads(sys.stdin.read(1 << 16))
    env = dict(os.environ)
    secret_files.apply(env)
    action = given["action"]
    if action == "directory":
        out = asyncio.run(directory(env, given))
    elif action == "rights":
        out = asyncio.run(rights(env))
    elif action == "check-users":
        out = asyncio.run(check_users(env))
    elif action == "folder":
        out = asyncio.run(folder(env, given))
    elif action == "use-right":
        out = asyncio.run(use_right(env, given))
    elif action == "designation":
        out = asyncio.run(designation(env, given))
    elif action == "step-evidence":
        out = asyncio.run(step_evidence(env, given))
    elif action == "runs":
        out = asyncio.run(runs(env, given))
    else:
        out = {"error": "unknown action"}
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
