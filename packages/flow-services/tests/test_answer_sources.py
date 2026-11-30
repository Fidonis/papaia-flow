"""The sources of a workflow that answers its webhook caller, as flow-api
plans it (ADR 0121, amendments): a subflow counts with the sources of the
released child, read from the deployments of the installation. Needs
``FLOW_TEST_DSN``."""

from __future__ import annotations

from typing import Any

from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_definition.validator import validate_text
from papaia_flow_services.api import PREFIX


def _child(name: str, scope: str) -> str:
    return f"""\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {{name: {name}, folder: forms}}
spec:
  data_class: internal
  run_as: {{mode: service, identity: svc-flow-forms}}
  triggers: [{{id: go, type: manual@1}}]
  steps:
    - {{id: last, type: state.get@1, scope: {scope}, key: last}}
"""


def _parent(digest: str) -> str:
    return f"""\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {{name: contact, folder: forms}}
spec:
  data_class: internal
  run_as: {{mode: service, identity: svc-flow-forms}}
  triggers:
    - id: form
      type: webhook/receive@1
      config: {{path: contact-form-0001}}
      answer: {{mode: step, data_class: internal}}
  steps:
    - {{id: sub, type: subflow@1, digest: "{digest}"}}
    - {{id: reply, type: answer@1, status: 200, body: {{ok: true}}}}
"""


async def _plan(r: ApiRig, text: str) -> dict[str, Any]:
    answer = await r.http.post(
        PREFIX + "/workflows/plan", json={"definition": text}, headers=auth("flow-admin")
    )
    assert answer.status_code == 200, answer.text  # noqa: PLR2004
    planned: dict[str, Any] = answer.json()
    return planned


def test_a_subflow_counts_with_the_sources_of_the_released_child(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, shipped=("webhook",)) as r:
            own, shared = _child("own-state", "workflow"), _child("shared-state", "folder")
            for text in (own, shared):
                await r.apply(text)
            fine = await _plan(r, _parent(validate_text(own).definition_digest))
            assert fine["ok"], fine["issues"]
            held = await _plan(r, _parent(validate_text(shared).definition_digest))
            assert [(i["code"], i["path"]) for i in held["issues"]] == [
                ("FLOW-REL-ANSWER-SOURCE-CLASS", "/spec/steps/0")
            ]
            # A child that was never released is not known: refused.
            unknown = await _plan(r, _parent("sha256:" + "e" * 64))
            assert [i["code"] for i in unknown["issues"]] == ["FLOW-REL-ANSWER-SOURCE-CLASS"]

    run(body())
