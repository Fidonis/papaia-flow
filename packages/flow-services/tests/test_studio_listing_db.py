"""The workflows a person may start from Studio (FL-22, FLO-36-A6, FLO-37-A1).

``GET /workflows?startable=true&channel=studio`` lists, for the person of
the token only, the active workflows she may see and start, by the same rule
as a start by name over ``POST /runs``: Flow keeps no Studio-specific
declaration. Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from test_conversation_db import STARTABLE, WORKFLOW
from test_oidc import token

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_services.api import PREFIX
from papaia_flow_services.relay_routes import MESSENGER, STUDIO

LISTING = f"{PREFIX}/workflows?startable=true&channel=studio"


def _anna(azp: str = STUDIO) -> dict[str, str]:
    """Anna's token as the gateway ``azp`` presents it through the relay."""
    return {
        "Authorization": "Bearer "
        + token(
            sub="anna",
            person_id="P-anna",
            azp=azp,
            realm_access={"roles": ["flow-user"]},
            kc_groups=[],
        )
    }


async def _setup(r: ApiRig) -> None:
    for folder in ("/sales", "/hr"):
        await r.api.access.create_folder(folder, actor="rig")
        await r.api.access.bind(SubjectKind.PERSON, "P-own", folder, FolderRole.OWNER, "dev", "rig")
        await r.api.access.bind(
            SubjectKind.PERSON, "P-own2", folder, FolderRole.OWNER, "dev", "rig"
        )
    await r.api.access.bind(SubjectKind.PERSON, "P-anna", "/sales", FolderRole.RUNNER, "dev", "rig")
    # Both workflows of /sales are shared with Anna, whether or not they are
    # open for a conversation; the one of /hr is not shared with her.
    await r.apply(WORKFLOW.format(name="x-order", folder="sales", block=STARTABLE))
    await r.apply(WORKFLOW.format(name="z-report", folder="sales", block=""))
    await r.apply(WORKFLOW.format(name="y-salary", folder="hr", block=STARTABLE))


def test_studio_lists_only_the_workflows_anna_may_start(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            listed = await r.http.get(LISTING, headers=_anna())
            assert listed.status_code == 200, listed.text  # noqa: PLR2004
            answer = listed.json()
            assert answer["channel"] == "studio"
            assert sorted(w["workflow"] for w in answer["workflows"]) == ["x-order", "z-report"]
            entry = next(w for w in answer["workflows"] if w["workflow"] == "x-order")
            assert set(entry) == {
                "workflow",
                "title",
                "description",
                "input_schema",
                "digest",
                "version",
            }
            assert entry["input_schema"] == {"type": "object"}
            # Each listed workflow starts by name for Anna (FLO-37-A1).
            started = await r.http.post(
                f"{PREFIX}/runs",
                json={"workflow": "z-report", "input": {}},
                headers=_anna() | {"Idempotency-Key": "k-studio-1"},
            )
            assert started.status_code == 201, started.text  # noqa: PLR2004

    run(body())


def test_the_messenger_starts_only_what_the_person_may_start(dsn: str) -> None:  # noqa: F811
    """ADR 0232: her rights decide as for every start; the run keeps the
    client as the module that started it for her."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            headers = _anna(MESSENGER)
            started = await r.http.post(
                f"{PREFIX}/runs",
                json={"workflow": "z-report", "input": {}},
                headers=headers | {"Idempotency-Key": "k-messenger-1"},
            )
            assert started.status_code == 201, started.text  # noqa: PLR2004
            shown = await r.http.get(f"{PREFIX}/runs/{started.json()['run_id']}", headers=headers)
            assert shown.json()["origin"] == {"trigger": "module", "module": MESSENGER}
            refused = await r.http.post(
                f"{PREFIX}/runs",
                json={"workflow": "y-salary", "input": {}},
                headers=headers | {"Idempotency-Key": "k-messenger-2"},
            )
            assert refused.status_code == 404, refused.text  # noqa: PLR2004

    run(body())


def test_the_studio_listing_is_for_persons_only(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            service = await r.http.get(LISTING, headers=auth("flow-admin", sub="svc-x", person=""))
            assert service.status_code == 403, service.text  # noqa: PLR2004
            assert service.json()["code"] == "FLOW-STUDIO-PERSON-ONLY"
            nobody = await r.http.get(LISTING)
            assert nobody.status_code == 401  # noqa: PLR2004

    run(body())
