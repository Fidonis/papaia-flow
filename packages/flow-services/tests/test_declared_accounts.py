"""Service accounts only from ``exposes[].service_accounts`` of Flow's
manifest (PLT-15, FLO-28-A5; ADR 0169).

In the stack Flow reads its own manifest (``FLOW_MANIFEST``). An account
it does not declare is never offered, never saved in a draft and never
handed a token; the account of the notifications is the platform's and no
workflow acts as it. The first part needs no database; the API part needs
``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from api_support import api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_services import declared_accounts
from papaia_flow_services.api import PREFIX
from papaia_flow_services.declared_accounts import UNDECLARED, DeclaredAccounts
from papaia_flow_services.problems import STATUS
from papaia_flow_services.service_accounts import ServiceAccountError

ADDON = Path(__file__).resolve().parents[3] / "deploy" / "papaia-addon" / "papaia-app.yaml"
MANIFEST = """\
name: papaia-flow
exposes:
  - id: flow.console
    kind: ui
  - id: flow.runs
    kind: rest
    service_accounts:
      - {id: svc-flow-notify, owner_sub: "${PAPAIA_FLOW_NOTIFY_OWNER}"}
      - {id: svc-flow-events, owner_sub: P-dora, deputy_sub: P-anna}
      - {id: svc-flow-d1, owner_sub: P-dora, deputy_sub: P-anna}
  - id: flow.me
    kind: me
    service_accounts:
      - {id: not-an-account}
"""


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "papaia-app.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_declared_accounts_are_read_from_every_entry(tmp_path: Path) -> None:
    declared = DeclaredAccounts.read(_write(tmp_path, MANIFEST))
    # The account of the notifications reads preferences only (ADR 0153).
    assert declared.accounts == frozenset({"svc-flow-events", "svc-flow-d1"})
    declared.check("svc-flow-d1")
    declared.check(None)
    with pytest.raises(ServiceAccountError) as refused:
        declared.check("svc-flow-notify")
    assert refused.value.code == UNDECLARED == "FLOW-SERVICE-ACCOUNT-UNDECLARED"
    assert STATUS[UNDECLARED] == 403  # noqa: PLR2004
    with pytest.raises(ServiceAccountError):
        declared.check("svc-flow-other")
    assert declared.usable(frozenset({"svc-flow-d1", "svc-flow-x"})) == frozenset({"svc-flow-d1"})


def test_the_shipped_manifest_offers_no_account_of_the_platform() -> None:
    assert "svc-flow-notify" not in DeclaredAccounts.read(ADDON).accounts


@pytest.mark.parametrize(
    "text",
    ["exposes: {}\n", "- a\n", "exposes:\n  - service_accounts: {id: svc-flow-a}\n", ": :\n"],
)
def test_a_manifest_of_another_form_is_refused(tmp_path: Path, text: str) -> None:
    with pytest.raises(ValueError, match="manifest"):
        DeclaredAccounts.read(_write(tmp_path, text))


def test_the_stack_reads_the_manifest_and_the_standalone_edition_has_none(tmp_path: Path) -> None:
    path = _write(tmp_path, MANIFEST)
    found = declared_accounts.from_env({"FLOW_MANIFEST": str(path), "PAPAIA_MODE": "suite"})
    assert found is not None and found.accounts == {"svc-flow-events", "svc-flow-d1"}
    # Outside the platform there is no manifest: the edition's own set-up of
    # the identity provider declares the accounts.
    assert declared_accounts.from_env({}) is None
    with pytest.raises(ValueError, match="FLOW_MANIFEST"):
        declared_accounts.from_env({"PAPAIA_MODE": "suite"})


SERVICE = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: filing, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: ACCOUNT}
  triggers: [{id: start, type: manual@1}]
  steps: [{id: done, type: end@1, outcome: succeeded}]
"""


def test_the_api_offers_and_saves_only_declared_accounts(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            r.api.declared_accounts = DeclaredAccounts.read(_write(tmp_path, MANIFEST))
            listed = await r.http.get(f"{PREFIX}/service-accounts", headers=auth("flow-user"))
            assert listed.status_code == 200, listed.text  # noqa: PLR2004
            # The rig grants the use of svc-flow-d1, -events and many more.
            assert listed.json()["service_accounts"] == ["svc-flow-d1", "svc-flow-events"]
            for account, status in (("svc-flow-demo", 403), ("svc-flow-d1", 201)):
                saved = await r.http.post(
                    f"{PREFIX}/workflows",
                    json={"definition": SERVICE.replace("ACCOUNT", account), "state": "draft"},
                    headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
                )
                assert saved.status_code == status, saved.text
                if status == 403:  # noqa: PLR2004
                    assert saved.json()["code"] == UNDECLARED
            submitted = await r.http.post(
                f"{PREFIX}/releases",
                json={"definition": SERVICE.replace("ACCOUNT", "svc-flow-demo")},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert submitted.status_code == 403, submitted.text  # noqa: PLR2004
            assert submitted.json()["code"] == UNDECLARED

    run(body())
