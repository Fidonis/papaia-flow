"""The calls of the smoke test against the API, as the check persons make them (FLO-20-A1).

The smoke of the standalone delivery acts as three check persons in the
check folder with the workflows of ``fixtures/smoke`` (the delivery carries
the same files; its tests compare them). Here, against PostgreSQL:

* the example workflow (webhook: level H) is submitted by A; B takes the
  reviewer slot, C, the designated data owner of the check folder, the
  data owner slot; neither A nor B may take it; it is activated; A's
  webhook starts a run that waits for the approval; while four eyes are on
  A may not decide that approval of A's own run (``FLOW-APPROVAL-SELF``) and
  B decides it, while off A's vote decides it flagged ``selbstfreigabe``
  (ADR 0205); the run ends ``succeeded``;
* a second submission of the same definition is not needed again;
* A approving A's own submission is refused (the data owner slot of the
  level H version, whatever the four-eyes setting says), B rejects it;
* a schedule without a service account is refused at submission
  (``FLOW-SCHEDULE-NO-SA``) and stores nothing;
* the webhook without a token is 401 and starts nothing.

Needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import datetime as dt
import uuid
from pathlib import Path
from typing import Any

import pytest
from api_support import ApiRig, api_rig, approvals_of, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from test_check_data_owner import CHECK_THREE
from test_check_persons import ALICE, CHECK_ONE, CHECK_TWO, _bearer
from test_oidc import token
from test_person_webhooks import _delegation

from papaia_flow_release.environment import Environment
from papaia_flow_services.api import APPROVAL_SCOPE, PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.directory import Directory, Person
from papaia_flow_services.four_eyes import Setting

SMOKE = Path(__file__).resolve().parent / "fixtures" / "smoke"
EXAMPLE = (SMOKE / "example.yaml").read_text()
SELF_APPROVAL = (SMOKE / "self-approval.yaml").read_text()
SCHEDULE = (SMOKE / "schedule.yaml").read_text()
# The standalone delivery sets the delegation key: a person run may wait (ADR 0137).
DELEGATED = Environment("dev", delegated_person_runs=True)


def _deciding(person: Person) -> dict[str, str]:
    """A token with the decision scope, as the console gets it for one decision."""
    claims: dict[str, Any] = {
        "sub": f"s-{person.person_id}",
        "preferred_username": person.user_name,
        "person_id": person.person_id,
        "realm_access": {"roles": []},
        "kc_groups": list(person.groups),
        "scope": f"openid {APPROVAL_SCOPE}",
        "azp": "flow-console",
    }
    return {"Authorization": "Bearer " + token(**claims), "Idempotency-Key": str(uuid.uuid4())}


async def _check_rig(r: ApiRig) -> None:
    """The three check persons known to the directory, as after the smoke's
    create and the reconciliation it asks for: C holds the data owner
    designation of the check folder."""
    await Directory(r.env.pool, "idp").reconcile([ALICE, CHECK_ONE, CHECK_TWO, CHECK_THREE])


async def _submit(r: ApiRig, text: str, person: Person = CHECK_ONE) -> Any:
    return await r.http.post(
        PREFIX + "/releases", json={"definition": text}, headers=_bearer(person, key=True)
    )


def _positive_int(value: Any) -> bool:
    """An id as the smoke helper takes it (FLOW-095): an integer above 0,
    never text or a boolean."""
    return type(value) is int and value > 0


async def _release_example(r: ApiRig) -> None:
    submitted = await _submit(r, EXAMPLE)
    assert submitted.status_code == 201, submitted.text  # noqa: PLR2004
    release = submitted.json()
    assert _positive_int(release["id"]), submitted.text
    assert release["slots"] == ["reviewer", "data_owner"]
    path = f"{PREFIX}/releases/{release['id']}/decision"
    reviewer = {"slot": "reviewer", "decision": "approve"}
    owner = {"slot": "data_owner", "decision": "approve"}
    decided = await r.http.post(path, json=reviewer, headers=_bearer(CHECK_TWO, key=True))
    assert decided.status_code == 200, decided.text  # noqa: PLR2004
    # Separation of duties stays whole: the author and the reviewer may not
    # take the data owner slot; C, the designated one, may.
    for person in (CHECK_ONE, CHECK_TWO):
        refused = await r.http.post(path, json=owner, headers=_bearer(person, key=True))
        assert refused.status_code == 403, refused.text  # noqa: PLR2004
    decided = await r.http.post(path, json=owner, headers=_bearer(CHECK_THREE, key=True))
    assert decided.status_code == 200, decided.text  # noqa: PLR2004
    assert decided.json()["state"] == "approved", decided.text
    activated = await r.http.post(
        f"{PREFIX}/releases/{release['id']}/activate", json={}, headers=_bearer(CHECK_ONE, key=True)
    )
    assert activated.status_code == 201, activated.text  # noqa: PLR2004


async def _runs(r: ApiRig) -> int:
    """Runs the check person sees, through the API (the queue tables are the engine's)."""
    listed = await r.http.get(f"{PREFIX}/runs", headers=_bearer(CHECK_ONE))
    assert listed.status_code == 200, listed.text  # noqa: PLR2004
    return len(listed.json()["runs"])


@pytest.mark.parametrize("on", [True, False])
def test_the_example_runs_webhook_step_approval_by_the_second_person_completion(
    dsn: str,  # noqa: F811
    on: bool,
) -> None:
    """The releases are decided stand-alone (four eyes off); the approval of
    the run with four eyes ``on``: A is refused and B decides, or off: A's
    own vote decides it, flagged ``selbstfreigabe`` (ADR 0205)."""

    async def body() -> None:
        async with api_rig(dsn, DELEGATED) as r:
            await _check_rig(r)
            control = r.api.control
            assert isinstance(control, LocalControl)
            control.releases.four_eyes = Setting()  # stand-alone: four eyes off (E-18)
            await _release_example(r)
            # The same definition again: no second version, no release needed.
            again = await _submit(r, EXAMPLE)
            assert again.status_code == 409, again.text  # noqa: PLR2004
            assert again.json()["code"] == "FLOW-RELEASE-NOT-NEEDED"
            await _delegation(r, CHECK_ONE.person_id)
            started = await r.http.post(
                PREFIX + "/webhooks/smoke-example",
                json={"input": {}},
                headers=_bearer(CHECK_ONE, key=True),
            )
            assert started.status_code == 201, started.text  # noqa: PLR2004
            run_id = started.json()["run_id"]
            assert _positive_int(run_id), started.text
            # The engine runs the local step and opens the approval; nothing goes to a worker.
            assert await r.env.layer.claim("w1", 5) == []
            assert (await r.env.layer.run(run_id)).state == "waiting"
            await approvals_of(r).sync(now=dt.datetime.now(dt.UTC))
            listed = await r.http.get(PREFIX + "/me/tasks", headers=_bearer(CHECK_TWO))
            assert listed.status_code == 200, listed.text  # noqa: PLR2004
            (item,) = [t for t in listed.json()["tasks"] if t["ref"].get("run_id") == run_id]
            task = item["ref"]["task"]
            assert _positive_int(item["ref"]["run_id"]), listed.text
            assert _positive_int(task), listed.text
            shown = await r.http.get(f"{PREFIX}/approvals/{task}", headers=_bearer(CHECK_TWO))
            assert shown.status_code == 200, shown.text  # noqa: PLR2004
            vote = {"outcome": "approved", "parameter_hash": shown.json()["parameter_hash"]}
            path = f"{PREFIX}/approvals/{task}/decision"
            control.releases.four_eyes = Setting(catalog=lambda: on)
            own = await r.http.post(path, json=vote, headers=_deciding(CHECK_ONE))
            if on:
                assert own.status_code == 403, own.text  # noqa: PLR2004
                assert own.json()["code"] == "FLOW-APPROVAL-SELF"
                second = await r.http.post(path, json=vote, headers=_deciding(CHECK_TWO))
                assert second.status_code == 200, second.text  # noqa: PLR2004
                assert second.json()["decided"] is True, second.text
            else:
                assert own.status_code == 200, own.text  # noqa: PLR2004
                assert own.json()["decided"] is True, own.text
                assert own.json()["selbstfreigabe"] is True, own.text
            assert await r.env.layer.claim("w1", 5) == []
            view = await r.http.get(f"{PREFIX}/runs/{run_id}", headers=_bearer(CHECK_ONE))
            assert view.status_code == 200, view.text  # noqa: PLR2004
            assert view.json()["state"] == "succeeded"
            # The person from the start to the end, no service account.
            done = await r.env.layer.run(run_id)
            assert done.run_mode == "caller"
            assert done.identity is not None
            assert done.identity["identity_kind"] == "person"

    run(body())


@pytest.mark.parametrize(
    ("on", "code"),
    [(False, "FLOW-RELEASE-NOT-DESIGNATED"), (True, "FLOW-ACCESS-OWN-WORK")],
)
def test_a_check_person_never_approves_its_own_submission(
    dsn: str,  # noqa: F811
    on: bool,
    code: str,
) -> None:
    """Off (stand-alone, no platform catalog) the check person is no data
    owner of the check folder; on it is the own work (ADR 0205)."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _check_rig(r)
            control = r.api.control
            assert isinstance(control, LocalControl)
            control.releases.four_eyes = Setting(catalog=lambda: on) if on else Setting()
            submitted = await _submit(r, SELF_APPROVAL)
            assert submitted.status_code == 201, submitted.text  # noqa: PLR2004
            release = submitted.json()
            assert _positive_int(release["id"]), submitted.text
            assert release["slots"] == ["reviewer", "data_owner"]
            path = f"{PREFIX}/releases/{release['id']}/decision"
            own = await r.http.post(
                path,
                json={"slot": "data_owner", "decision": "approve"},
                headers=_bearer(CHECK_ONE, key=True),
            )
            assert own.status_code == 403, own.text  # noqa: PLR2004
            assert own.json()["code"] == code
            rejected = await r.http.post(
                path,
                json={"slot": "reviewer", "decision": "reject", "reason": "smoke test"},
                headers=_bearer(CHECK_TWO, key=True),
            )
            assert rejected.status_code == 200, rejected.text  # noqa: PLR2004
            assert rejected.json()["state"] == "rejected"
            # The next smoke submits it again.
            assert (await _submit(r, SELF_APPROVAL)).status_code == 201  # noqa: PLR2004

    run(body())


def test_a_schedule_without_a_service_account_is_refused_at_submission(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn, shipped=("schedule",)) as r:
            await _check_rig(r)
            refused = await _submit(r, SCHEDULE)
            assert refused.status_code == 422, refused.text  # noqa: PLR2004
            answer = refused.json()
            assert answer["code"] == "FLOW-API-DEFINITION-INVALID"
            assert "FLOW-SCHEDULE-NO-SA" in {i["code"] for i in answer["issues"]}
            stored = await r.env.pool.fetchval(
                "SELECT count(*) FROM flow_api.releases WHERE workflow = 'smoke-schedule'"
            )
            assert stored == 0

    run(body())


def test_the_webhook_without_a_token_is_401_and_starts_nothing(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, DELEGATED) as r:
            await _check_rig(r)
            await _release_example(r)
            await _delegation(r, CHECK_ONE.person_id)
            before = await _runs(r)
            for headers in ({"Idempotency-Key": str(uuid.uuid4())}, {}):
                answer = await r.http.post(
                    PREFIX + "/webhooks/smoke-example", json={"input": {}}, headers=headers
                )
                assert answer.status_code == 401, answer.text  # noqa: PLR2004
            # Somebody else's token is no way in either: the folder is the check persons'.
            other = await r.http.post(
                PREFIX + "/webhooks/smoke-example",
                json={"input": {}},
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            assert other.status_code in {403, 404}, other.text
            assert await _runs(r) == before

    run(body())
