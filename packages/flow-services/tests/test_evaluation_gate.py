"""The release gate on evaluation cases (ADR 0191 decision 4): with the
gate on, a version in which a case got worse is not released; off, the
comparison is only shown. Needs ``FLOW_TEST_DSN`` for the release path."""

from __future__ import annotations

import uuid

import pytest
from api_support import api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_release.environment import Environment
from papaia_flow_services import wiring

FLOW = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: gated, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  ui:
    evaluations:
      - name: sum
        input: {}
        results: {}
        checks:
          - {kind: exact, target: steps.s, value: {x: 1}}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - {id: s, type: set@1, values: {x: VALUE}}
"""


def test_the_switch_of_the_gate() -> None:
    base = Environment("prod")
    assert wiring.with_evaluation_gate({}, base) is base
    assert wiring.with_evaluation_gate({"FLOW_EVALUATION_GATE": "off"}, base) is base
    assert wiring.with_evaluation_gate({"FLOW_EVALUATION_GATE": "on"}, base).evaluation_gate
    with pytest.raises(ValueError, match="FLOW_EVALUATION_GATE"):
        wiring.with_evaluation_gate({"FLOW_EVALUATION_GATE": "yes"}, base)


@pytest.mark.parametrize("gate", [True, False])
def test_a_version_whose_case_got_worse_is_not_released(dsn: str, gate: bool) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, Environment("dev", evaluation_gate=gate)) as r:
            await r.apply(FLOW.replace("VALUE", "1"))
            answer = await r.http.post(
                "/api/v1/releases",
                json={"definition": FLOW.replace("VALUE", "2")},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            code = answer.json().get("code")
            if gate:
                assert code == "FLOW-REL-EVALUATION-WORSE", answer.text
                assert "sum" in answer.text
            else:
                assert code != "FLOW-REL-EVALUATION-WORSE", answer.text
            # A version that keeps the case passing goes on as before.
            kept = FLOW.replace("VALUE", "1").replace("folder: demo}", "folder: demo, title: Neu}")
            same = await r.http.post(
                "/api/v1/releases",
                json={"definition": kept},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert same.json().get("code") != "FLOW-REL-EVALUATION-WORSE", same.text

    run(body())
