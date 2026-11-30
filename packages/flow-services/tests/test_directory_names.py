"""Display names of the person directory (ADR 0061, ADR 0124).

The settings area shows a person by a name a colleague recognises: the
display name of the source, else given and family name. A change that does
not report a name keeps the stored one.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
from api_support import api_rig
from engine_support import dsn, run  # noqa: F401 - fixture
from test_directory import KEY, bearer, key_file, scim_client

from papaia_flow_services.directory import SCIM_PREFIX, Directory, KeycloakDirectory, Person


async def stored(pool: object, person_id: str) -> str | None:
    value: str | None = await pool.fetchval(  # type: ignore[attr-defined]
        "SELECT display_name FROM flow_directory.persons WHERE person_id = $1", person_id
    )
    return value


def test_keycloak_listing_takes_given_and_family_name() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/users"):
            users = [
                {"id": "kc-1", "username": "ann", "enabled": True,
                 "firstName": "Ann", "lastName": "Lang", "email": "ann@example.org"},
                {"id": "kc-2", "username": "bo", "enabled": True, "lastName": "Berg"},
                {"id": "kc-3", "username": "cy", "enabled": True},
            ]  # fmt: skip
            first = int(request.url.params["first"])
            return httpx.Response(200, json=users if first == 0 else [])
        return httpx.Response(200, json=[])

    async def token() -> str:
        return "t"

    async def body() -> list[Person]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await KeycloakDirectory(http, "http://kc/admin/realms/r", token).listing()

    listed = asyncio.run(body())
    assert [p.display for p in listed] == ["Ann Lang", "Berg", ""]


def test_scim_takes_the_display_name_else_given_and_family_name(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            directory = Directory(r.env.pool, "scim")
            async with scim_client(directory, key_file(tmp_path, ("k1", KEY))) as scim:
                made = await scim.post(
                    SCIM_PREFIX + "/Users",
                    json={"externalId": "P-ida", "userName": "ida", "displayName": "Ida Imhof"},
                    headers=bearer(KEY),
                )
                assert made.status_code == 201, made.text  # noqa: PLR2004
                assert await stored(r.env.pool, "P-ida") == "Ida Imhof"
                named = await scim.post(
                    SCIM_PREFIX + "/Users",
                    json={
                        "externalId": "P-jo",
                        "userName": "jo",
                        "name": {"givenName": "Jo", "familyName": "Jansen"},
                    },
                    headers=bearer(KEY),
                )
                assert named.status_code == 201, named.text  # noqa: PLR2004
                assert await stored(r.env.pool, "P-jo") == "Jo Jansen"
                # A replacement without a name keeps the stored one.
                uid = named.json()["id"]
                replaced = await scim.put(
                    SCIM_PREFIX + f"/Users/{uid}",
                    json={"externalId": "P-jo", "userName": "jo", "active": True},
                    headers=bearer(KEY),
                )
                assert replaced.status_code == 200, replaced.text  # noqa: PLR2004
                assert await stored(r.env.pool, "P-jo") == "Jo Jansen"
            # The reconciliation with the IdP writes the name it reports.
            idp = Directory(r.env.pool, "idp")
            await idp.put_person(
                Person("P-kai", "P-kai", "kai", True, display="Kai Kern"), origin="idp", actor="t"
            )
            assert await stored(r.env.pool, "P-kai") == "Kai Kern"

    run(body())
