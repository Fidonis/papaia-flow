"""A form field marked "geheim" (FLO-53-A6).

A property of the form's ``input_schema`` with ``writeOnly: true`` is a
secret field: the console masks it while it is filled in, and its value is
redacted wherever a run is shown afterwards - the run view (input, output,
the outputs and errors of the steps), the journal and the audit trail of the
run. The run itself works with the value.

The format tests run everywhere; the API test needs ``FLOW_TEST_DSN``
(``make test-db``).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from api_support import api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_services import forms, redaction
from papaia_flow_services.api import PREFIX

PIN = "pin-of-the-test-8812"  # noqa: S105 - test value
SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["subject", "pin"],
    "additionalProperties": False,
    "properties": {
        "subject": {"type": "string", "title": "Betreff", "maxLength": 80},
        "pin": {"type": "string", "title": "PIN", "maxLength": 40, "writeOnly": True},
    },
}


def test_a_field_with_write_only_is_secret() -> None:
    fields = forms.fields(SCHEMA)
    assert [(f["name"], f.get("secret", False)) for f in fields] == [
        ("subject", False),
        ("pin", True),
    ]
    assert forms.secret_names(SCHEMA) == {"pin"}
    # Only `true` marks a field; anything else is no mark.
    other = {"properties": {"a": {"type": "string", "writeOnly": "yes"}}}
    assert forms.secret_names(other) == set()
    assert "secret" not in forms.fields(other)[0]


def test_the_values_of_secret_fields_are_taken_from_the_trigger_data() -> None:
    start = {"type": "form", "data": {"subject": "Zugang", "pin": PIN, "n": 3}}
    assert redaction.secret_values(start, {"pin"}) == {PIN}
    assert redaction.secret_values(start, {"n"}) == {"3"}
    assert redaction.secret_values(start, set()) == set()
    assert redaction.secret_values({"data": "not a mapping"}, {"pin"}) == set()
    assert redaction.secret_values(None, {"pin"}) == set()
    assert redaction.secret_values({"data": {"pin": True}}, {"pin"}) == set()


def test_redaction_replaces_every_occurrence_and_keeps_the_shape() -> None:
    view: dict[str, Any] = {
        "input": {"data": {"subject": "Zugang", "pin": PIN}},
        "steps": [
            {"output": {"echo": PIN, "line": f"code {PIN} sent"}, "error": None},
            {"output": [PIN, 1, None, True], "error": {"message": f"refused {PIN}"}},
        ],
        PIN: "a key is no value",
    }
    out = redaction.redact(view, {PIN})
    text = json.dumps(out)
    assert PIN not in json.dumps(out["steps"])
    assert out["input"]["data"] == {"subject": "Zugang", "pin": redaction.MARK}
    assert out["steps"][0]["output"] == {
        "echo": redaction.MARK,
        "line": f"code {redaction.MARK} sent",
    }
    assert out["steps"][1]["output"] == [redaction.MARK, 1, None, True]
    assert out["steps"][1]["error"] == {"message": f"refused {redaction.MARK}"}
    assert text.count(PIN) == 1  # the key stays: it is no value of the run
    assert view["input"]["data"]["pin"] == PIN  # the input is not changed


def test_a_short_value_is_redacted_where_it_is_the_whole_text_only() -> None:
    out = redaction.redact({"a": "42", "b": "1423", "c": ["42"]}, {"42"})
    assert out == {"a": redaction.MARK, "b": "1423", "c": [redaction.MARK]}


def test_nothing_to_redact_returns_the_value_unchanged() -> None:
    value = {"a": [1, "x"]}
    assert redaction.redact(value, set()) is value


SECRET_FORM = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: access-request
  folder: demo
  title: "Access request"
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - id: request
      type: form@1
      title: "Request access"
      input_schema:
        type: object
        required: [subject, pin]
        additionalProperties: false
        properties:
          subject: {type: string, title: Betreff, maxLength: 80}
          pin: {type: string, title: PIN, maxLength: 40, writeOnly: true}
  steps:
    - id: echo
      type: set@1
      values: {copy: "${trigger.data.pin}"}
    - id: pause
      type: wait@1
      duration: 1h
"""


def test_a_secret_field_is_redacted_in_run_view_journal_and_audit_trail(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(SECRET_FORM)
            cem: dict[str, Any] = {"sub": "cem"}
            listed = await r.http.get(PREFIX + "/forms", headers=auth("flow-user", **cem))
            (form,) = listed.json()["forms"]
            assert [f.get("secret", False) for f in form["fields"]] == [False, True]
            sent = await r.http.post(
                PREFIX + "/forms/access-request/submissions",
                json={"input": {"subject": "Zugang", "pin": PIN}},
                headers=auth("flow-user", key=str(uuid.uuid4()), **cem),
            )
            assert sent.status_code == 201, sent.text  # noqa: PLR2004
            run_id = sent.json()["run_id"]
            # The run works with the value.
            stored = await r.env.layer.run(run_id)
            assert stored.input["data"]["pin"] == PIN
            # The person who started the run sees its payload in full: the
            # secret field is redacted, the other field is shown.
            starter = auth("flow-user", **cem)
            view = await r.http.get(f"{PREFIX}/runs/{run_id}", headers=starter)
            assert view.status_code == 200, view.text  # noqa: PLR2004
            assert view.json()["payload_view"] == "full"
            assert PIN not in view.text
            assert view.json()["input"]["data"] == {"subject": "Zugang", "pin": redaction.MARK}
            # The value reaches the audit trail, here through the reason of a
            # cancellation; the run's logs and the audit page redact it.
            admin = auth("flow-admin", sub="adm", key=str(uuid.uuid4()))
            cancelled = await r.http.post(
                f"{PREFIX}/runs/{run_id}/cancel", json={"reason": f"PIN {PIN} gesperrt"},
                headers=admin,
            )  # fmt: skip
            assert cancelled.status_code == 200, cancelled.text  # noqa: PLR2004
            raw = json.dumps([row.__dict__ for row in await r.env.layer.audit(run_id)], default=str)
            assert PIN in raw  # stored as the run's record, shown nowhere
            logs = await r.http.get(f"{PREFIX}/runs/{run_id}/logs", headers=starter)
            assert logs.status_code == 200, logs.text  # noqa: PLR2004
            assert PIN not in logs.text
            assert f"PIN {redaction.MARK} gesperrt" in logs.text
            page = await r.http.get(f"{PREFIX}/audit?run={run_id}", headers=admin)
            assert page.status_code == 200, page.text  # noqa: PLR2004
            assert PIN not in page.text
            assert f"PIN {redaction.MARK} gesperrt" in page.text
            everything = await r.http.get(f"{PREFIX}/audit", headers=admin)
            assert PIN not in everything.text

    run(body())
