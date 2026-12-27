"""Rig of the API tests: database, interpreter, contract and the API over ASGI.

Needs ``FLOW_TEST_DSN`` (``make test-db``). Tokens are signed with the test
key of :mod:`test_oidc`.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import asyncpg
import httpx
from contract_support import KEY, manifest, reset_contract
from cryptography.hazmat.primitives.asymmetric import rsa
from engine_support import Env, engine
from test_oidc import ISSUER, token
from test_oidc import KEY as SIGNING_KEY

from papaia_flow_access.model import (
    FolderError,
    FolderRole,
    SubjectKind,
    definition_folder,
    in_check_folder,
)
from papaia_flow_contract.admin import Catalog
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.registry import Binding, Registry
from papaia_flow_engine import pool as engine_pool
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import Interpreter
from papaia_flow_release.environment import Environment
from papaia_flow_services import four_eyes, inventory, names, workflows
from papaia_flow_services.access_store import AccessStore, migrate_access
from papaia_flow_services.api import FlowApi
from papaia_flow_services.api_store import Deployments, Idempotency, migrate_api
from papaia_flow_services.approvals import Approvals
from papaia_flow_services.broker import SubjectVault, migrate_broker
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.connections import ConnectionStore
from papaia_flow_services.four_eyes import Setting
from papaia_flow_services.governance import migrate_governance
from papaia_flow_services.oidc import OidcVerifier
from papaia_flow_services.provider_host import SHIPPED
from papaia_flow_services.secret_store import BuiltinSecrets, Keyring, migrate_secrets
from papaia_flow_services.service_accounts import ServiceAccountRights

HELLO = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: hello
  folder: demo
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - id: start
      type: manual@1
  steps:
    - id: pause
      type: wait@1
      duration: 1h
    - id: done
      type: end@1
      outcome: succeeded
"""

# Complete compliance statements per data class (ADR 0073), for tests that
# release a workflow with personal data.
COMPLIANCE = {
    "personal": "{purpose: Test, legal_basis: contract, data_subjects: [customers],"
    " retention: {class: default}}",
    "employee": "{purpose: Test, legal_basis: contract, data_subjects: [employees],"
    " retention: {class: default}, purpose_category: shift_coverage_aggregated}",
    "special": "{purpose: Test, legal_basis: contract, data_subjects: [customers],"
    " retention: {class: default}, special_condition: legal_claims,"
    " dpia: {status: done, reference: DSFA-1}}",
}


def classed(text: str, data_class: str, compliance: str | None = None) -> str:
    """``text`` with ``data_class`` and its compliance statements."""
    block = compliance if compliance is not None else COMPLIANCE.get(data_class)
    line = f"  data_class: {data_class}\n" + (f"  compliance: {block}\n" if block else "")
    assert "  data_class: internal\n" in text
    return text.replace("  data_class: internal\n", line, 1)


async def reset_api(dsn: str) -> None:
    con = await engine_pool.connect(dsn)
    try:
        await con.execute(
            "DROP SCHEMA IF EXISTS flow_api CASCADE;"
            " DROP TABLE IF EXISTS public.flow_api_migrations"
        )
        await migrate_api(con)
    finally:
        await con.close()


async def reset_governance(dsn: str) -> None:
    con = await engine_pool.connect(dsn)
    try:
        await con.execute(
            "DROP SCHEMA IF EXISTS flow_gov CASCADE;"
            " DROP TABLE IF EXISTS public.flow_gov_migrations"
        )
        await migrate_governance(con)
    finally:
        await con.close()


async def reset_secrets(dsn: str) -> None:
    con = await engine_pool.connect(dsn)
    try:
        await con.execute(
            "DROP SCHEMA IF EXISTS flow_secrets CASCADE;"
            " DROP TABLE IF EXISTS public.flow_secrets_migrations"
        )
        await migrate_secrets(con)
    finally:
        await con.close()


async def reset_broker(dsn: str) -> None:
    con = await engine_pool.connect(dsn)
    try:
        await con.execute(
            "DROP SCHEMA IF EXISTS flow_broker CASCADE;"
            " DROP TABLE IF EXISTS public.flow_broker_migrations"
        )
        await migrate_broker(con)
    finally:
        await con.close()


async def reset_access(dsn: str) -> None:
    con = await engine_pool.connect(dsn)
    try:
        await con.execute(
            "DROP SCHEMA IF EXISTS flow_access CASCADE;"
            " DROP SCHEMA IF EXISTS flow_directory CASCADE;"
            " DROP TABLE IF EXISTS public.flow_access_migrations"
        )
        await migrate_access(con)
    finally:
        await con.close()


async def open_root(access: AccessStore, environment: str = "dev") -> None:
    """Two owners of the root, then group :data:`ALL` as owner and reviewer
    of the root in the environment of the API (``dev`` by default)."""
    await access.bootstrap("P-adm", actor="rig")
    await access.bind(SubjectKind.PERSON, "P-adm2", "/", FolderRole.OWNER, environment, "rig")
    for role in (FolderRole.OWNER, FolderRole.REVIEWER):
        await access.bind(SubjectKind.GROUP, ALL, "/", role, environment, "rig")


async def add_folders(pool: asyncpg.Pool, folders: tuple[str, ...]) -> None:
    """Rows for ``folders``, parents first, without an entry of the
    governance chain, so the chains the tests read start as before."""
    for path in folders:
        await pool.execute(
            "INSERT INTO flow_access.folders (path, parent, created_by) VALUES ($1, $2, 'rig')"
            " ON CONFLICT (path) DO NOTHING",
            path,
            path.rsplit("/", 1)[0] or "/",
        )


def folders_on_demand(api: FlowApi, pool: asyncpg.Pool) -> None:
    """Most tests save their workflows into folders their setup never
    created. The rig creates such a folder with its parents just before
    flow-api checks that it exists (ADR 0210); the tests of that check
    switch this off (``api_rig(..., folders=False)``)."""
    check = api.require_folder

    async def require(call: Any, folder: str, history: list[dict[str, Any]]) -> None:
        try:
            path = definition_folder(folder)
        except FolderError:
            path = "/"
        if path != "/" and not in_check_folder(folder):
            parts = path.strip("/").split("/")
            chain = tuple("/" + "/".join(parts[: i + 1]) for i in range(len(parts)))
            await add_folders(pool, chain)
        await check(call, folder, history)

    api.require_folder = require  # type: ignore[method-assign]


def verifier() -> OidcVerifier:
    async def lookup(kid: str) -> rsa.RSAPublicKey | None:
        return SIGNING_KEY.public_key() if kid == "k1" else None

    # As flow-api in the stack (wiring.verifier): the audiences of flow.use and
    # flow.me pass too, each on its own surface (ADR 0183).
    return OidcVerifier(ISSUER, "flow", lookup, surfaces=names.SURFACE_AUDIENCES)


# Deputy of the workflows the rig releases that write (ADR 0167).
RIG_DEPUTY = "P-rig-deputy"

# Approvers of the slots of a release (sub; person is P-<sub>). The rig
# designates P-dob as data owner and P-dpo as data protection officer of /.
APPROVERS = {"reviewer": "rev", "data_owner": "dob", "dpo": "dpo", "service_account": "sao"}

# Service accounts the test workflows and templates name (ADR 0152): group
# ALL may use each, P-sao may assign each.
RIG_ACCOUNTS = tuple(
    f"svc-flow-{p}"
    for p in [
        "a",
        "b",
        "c",
        "d1",
        "x",
        "other",
        "demo",
        "events",
        "accounting",
        "forms",
        "hr",
        "legal",
        "logistics",
        "maintenance",
        "onboarding",
        "operations",
        "ops",
        "order-intake",
        "pricing",
        "production",
        "purchasing",
        "reporting",
        "sales",
        "sales-inbox",
        "support",
    ]
)

# Every test person is in this group; the rig binds it as owner and reviewer
# of the root, so the realm roles decide as in M1 and the reach is everywhere.
ALL = "/flow/all"


def auth(
    *roles: str,
    sub: str = "u-1",
    key: str | None = None,
    person: str | None = None,
    groups: tuple[str, ...] = (ALL,),
    scope: str | None = None,
    auth_time: float | None = None,
    azp: str | None = None,
    aud: str | list[str] | None = None,
) -> dict[str, str]:
    """Headers with a bearer token. ``person`` defaults to ``P-<sub>``; an
    empty ``person`` makes a service account token (``client_id``);
    ``auth_time`` is the time of the sign-in (step-up, ADR 0124); ``azp`` the
    client the token was issued to (a module's gateway, FL-22); ``aud`` replaces
    the audience ``flow`` (ADR 0183)."""
    pid = f"P-{sub}" if person is None else person
    claims: dict[str, Any] = {
        "sub": sub,
        "realm_access": {"roles": list(roles)},
        "kc_groups": list(groups),
    }
    claims |= {"person_id": pid} if pid else {"client_id": sub}
    if scope is not None:
        claims["scope"] = scope
    if auth_time is not None:
        claims["auth_time"] = int(auth_time)
    if azp is not None:
        claims["azp"] = azp
    if aud is not None:
        claims["aud"] = aud
    headers = {"Authorization": "Bearer " + token(**claims)}
    if key is not None:
        headers["Idempotency-Key"] = key
    return headers


def approvals_of(r: ApiRig) -> Approvals:
    """The approval service of the rig's flow-control (ADR 0077)."""
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
    return control.approvals


# The three cases of the four-eyes setting every approval follows (ADR 0205).
FOUR_EYES_MODES = ("off", "on", "kritis")


async def follow_four_eyes(r: ApiRig, mode: str) -> None:
    """flow-control follows ``mode`` and records it for flow-api, as its
    loop does: ``off`` and ``on`` from the platform catalog in the profile
    ``standard``, ``kritis`` with the catalog off."""
    control = r.api.control
    assert isinstance(control, LocalControl)  # noqa: S101 - the rig builds it
    setting = Setting(kritis=mode == "kritis", catalog=lambda: mode == "on")
    control.releases.four_eyes = setting
    await four_eyes.record(r.env.pool, on=setting.on())


@dataclass
class ApiRig:
    env: Env
    api: FlowApi
    http: httpx.AsyncClient
    registry: Registry

    async def approve(self, text: str = HELLO) -> dict[str, Any] | None:
        """Submit ``text`` as the administrator and approve every slot with a
        distinct person (reviewer, data owner, data protection officer).
        None when the change needs no approval (level G or cosmetic). A
        workflow that writes, sends or deletes gets the rig's deputy, an
        active person of the directory (GV-18, ADR 0167)."""
        answer = await self.http.post(
            "/api/v1/releases",
            json={"definition": text} | await self._deputy(text),
            headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
        )
        if answer.status_code == 409 and answer.json()["code"] == "FLOW-RELEASE-NOT-NEEDED":  # noqa: PLR2004
            return None
        assert answer.status_code == 201, answer.text  # noqa: PLR2004
        release: dict[str, Any] = answer.json()
        for slot in release["slots"]:
            decided = await self.http.post(
                f"/api/v1/releases/{release['id']}/decision",
                json={"slot": slot, "decision": "approve"},
                headers=auth("flow-reviewer", sub=APPROVERS[slot], key=str(uuid.uuid4())),
            )
            assert decided.status_code == 200, decided.text  # noqa: PLR2004
            release = decided.json()
        assert release["state"] == "approved", release
        return release

    async def _deputy(self, text: str) -> dict[str, str]:
        planned = workflows.plan(text, await self.api._registry(), await self.api._plan_env(text))
        if not inventory.writes(planned.get("capabilities") or ()):
            return {}
        return {"deputy": await self.deputy()}

    async def deputy(self) -> str:
        """The rig's deputy, an active person of the directory (ADR 0167)."""
        await self.env.pool.execute(
            "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active,"
            " source) VALUES ($1, $1, $1, true, 'idp') ON CONFLICT DO NOTHING",
            RIG_DEPUTY,
        )
        return RIG_DEPUTY

    async def apply(self, text: str = HELLO, state: str = "active") -> dict[str, Any]:
        if state == "active":
            await self.approve(text)
            # The shortcut to an active workflow is no submission anybody
            # waits on: its notice to the deciders (issue 189) would stand in
            # every list of notices a test reads.
            await self.env.sql("DELETE FROM flow_api.notifications WHERE kind = 'release'")
        answer = await self.http.post(
            "/api/v1/workflows",
            json={"definition": text, "state": state},
            headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
        )
        assert answer.status_code == 201, answer.text  # noqa: PLR2004
        result: dict[str, Any] = answer.json()
        return result

    async def start(self, workflow: str = "hello", data: dict[str, Any] | None = None) -> int:
        answer = await self.http.post(
            "/api/v1/runs",
            json={"workflow": workflow, "input": data or {}},
            headers=auth("flow-user", key=str(uuid.uuid4())),
        )
        assert answer.status_code == 201, answer.text  # noqa: PLR2004
        run_id: int = answer.json()["run_id"]
        return run_id

    async def event(self, digest: str) -> int:
        """Bind subscription ``s1`` of provider ``demo`` to ``hello``; accept one event."""
        await self.registry.bind(
            Binding(
                id="s1",
                provider="demo",
                trigger="tick",
                workflow="hello",
                folder="demo",
                deployment_digest=digest,
                config={},
                source="urn:demo:s1",
            )
        )
        ingress = PgIngress(self.env.pool, KEY)
        mdigest = (await Catalog(self.env.pool).provider("demo"))["manifest_digest"]
        session = await ingress.open_session("demo", "i1", mdigest, ["v1alpha"])
        inst = await ingress.authenticate(session.token)
        await ingress.subscriptions(inst)
        await self.registry.assign_leases()
        (sub,) = (await ingress.subscriptions(inst)).subscriptions
        event = {
            "specversion": "1.0",
            "id": "e1",
            "source": "urn:demo:s1",
            "type": "x.demo.tick.v1",
            "data": {"n": 1},
        }
        await ingress.deliver(inst, "s1", sub.epoch, [event], "p1")
        seq: int = await self.env.pool.fetchval("SELECT max(seq) FROM flow_providers.events")
        return seq


@asynccontextmanager
async def api_rig(
    dsn: str,
    environment: Environment | None = None,
    shipped: tuple[str, ...] = (),
    folders: bool = True,
) -> AsyncIterator[ApiRig]:
    """The API over ASGI on ``dsn`` in ``environment`` (``dev`` without
    connections by default), with provider ``demo`` and the ``shipped``
    providers registered. ``folders``: create the folders of the test
    workflows on demand (:func:`folders_on_demand`)."""
    environment = environment or Environment("dev")
    evaluator = Evaluator()
    # flow-control loads with the rules of the installation (addendum to ADR 0137).
    interp = Interpreter(evaluator, validation=workflows.checks(environment))
    try:
        async with engine(dsn, planner=interp) as env:
            await reset_contract(dsn)
            await reset_governance(dsn)
            await reset_api(dsn)
            await reset_access(dsn)
            await reset_secrets(dsn)
            await reset_broker(dsn)
            registry = Registry(env.pool)
            await registry.register(manifest())
            for name in shipped:
                await registry.register(SHIPPED[name], trust="platform")
            control = LocalControl(
                env.pool,
                env.layer,
                interp,
                Catalog(env.pool),
                registry,
                Deployments(env.pool),
                environment,
                secrets=BuiltinSecrets(env.pool, Keyring({"k1": b"m" * 32}, "k1")),
                vault=SubjectVault(env.pool, Keyring({"k1": b"m" * 32}, "k1"), verifier()),
            )
            # Releases are decided with four eyes on unless a test says
            # otherwise (E-18); flow-api reads on while nothing is recorded.
            control.releases.four_eyes = Setting(catalog=lambda: True)
            api = FlowApi(
                env.layer,
                interp,
                Catalog(env.pool),
                Deployments(env.pool),
                Idempotency(env.pool),
                verifier(),
                AccessStore(env.pool),
                control,
                environment,
                connections=ConnectionStore(env.pool),
            )
            await open_root(api.access, environment.name)
            if folders:
                folders_on_demand(api, env.pool)
            await api.access.designate("data_owner", "P-dob", "/", actor="rig")
            await api.access.designate("dpo", "P-dpo", "/", actor="rig")
            rights = ServiceAccountRights(env.pool)
            for account in RIG_ACCOUNTS:
                await rights.grant(account, "use", "group", ALL, environment.name, actor="rig")
                await rights.grant(
                    account, "assign", "person", "P-sao", environment.name, actor="rig"
                )
            transport = httpx.ASGITransport(app=api.app())
            async with httpx.AsyncClient(transport=transport, base_url="http://flow") as http:
                yield ApiRig(env, api, http, registry)
    finally:
        evaluator.close()
