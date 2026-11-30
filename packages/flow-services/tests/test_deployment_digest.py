"""Runs are addressed by the deployment digest and read env.* from their
lock file (AR-05, AR-42, spec change 32)."""

from __future__ import annotations

from typing import Any

from api_support import HELLO, ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_release.environment import Environment
from papaia_flow_services.api_store import deployment_loader

WITH_ENV = HELLO.replace(
    "  steps:\n",
    '  steps:\n    - {id: region, type: set@1, values: {r: "${env.region}"}}\n',
)


def test_runs_name_the_deployment_digest_and_read_pinned_values(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        environment = Environment("dev", values={"region": "eu"})
        async with api_rig(dsn, environment) as r:
            await r.apply(WITH_ENV)
            dep = await r.api.deployments.active("hello")
            assert dep is not None
            assert dep["lock"]["values"] == {
                "region": {"value": "eu", "used_by": ["/spec/steps/0"]}
            }
            run_id = await r.start()
            view = await r.env.layer.run(run_id)
            assert view.deployment_digest == dep["deployment_digest"]
            assert view.deployment_digest != dep["definition_digest"]
            loaded = r.api.interpreter.workflows[dep["deployment_digest"]]
            assert loaded.env == {"region": "eu"}

            # A run from before spec change 32 names the definition digest:
            # it still starts and reads the values of the process.
            await r.api._ensure_loaded(dep["definition_digest"])  # noqa: SLF001
            legacy = r.api.interpreter.workflows[dep["definition_digest"]]
            assert legacy.env is None

            # A run of a deployment that is no longer loaded (restart) is
            # loaded on demand, also when it is superseded.
            r.api.interpreter.workflows.clear()
            r.api.interpreter.loader = deployment_loader(r.api.deployments, r.api.interpreter)
            again = await r.api.interpreter.workflow(view.deployment_digest)
            assert again.env == {"region": "eu"}

    run(body())


def test_a_plan_shows_pinned_values_only_to_who_may_store_the_draft(dsn: str) -> None:  # noqa: F811
    """Review of ADR 0117: the plan of an unsaved definition returned the
    values of the environment it reads to every author. Who cannot store a
    draft in the folder the definition names gets the names only."""

    async def plan(r: ApiRig, text: str, *roles: str, **who: Any) -> Any:
        answer = await r.http.post(
            "/api/v1/workflows/plan", json={"definition": text}, headers=auth(*roles, **who)
        )
        assert answer.status_code == 200, answer.text  # noqa: PLR2004
        return answer

    async def body() -> None:
        environment = Environment("dev", values={"region": "eu-secret-zone"})
        async with api_rig(dsn, environment) as r:
            await r.api.access.create_folder("/mine", actor="t")
            await r.api.access.bind(
                SubjectKind.PERSON, "P-anna", "/mine", FolderRole.OWNER, "dev", "t"
            )
            anna: dict[str, Any] = {"sub": "anna", "groups": ()}
            foreign = await plan(r, WITH_ENV, "flow-author", **anna)
            assert "eu-secret-zone" not in foreign.text
            out = foreign.json()
            assert out["ok"] is True
            assert out["lock"]["values"] == {"region": {"used_by": ["/spec/steps/0"]}}
            assert out["values_withheld"] is True
            # Her own folder: she could store the draft and read its lock.
            own = (
                await plan(
                    r, WITH_ENV.replace("folder: demo", "folder: mine"), "flow-author", **anna
                )
            ).json()
            assert own["lock"]["values"]["region"]["value"] == "eu-secret-zone"
            assert own["values_withheld"] is False
            full = (await plan(r, WITH_ENV, "flow-admin", sub="adm")).json()
            assert full["lock"]["values"]["region"]["value"] == "eu-secret-zone"
            # The digests are those of the full lock for everyone.
            assert out["deployment_digest"] == full["deployment_digest"]

    run(body())
