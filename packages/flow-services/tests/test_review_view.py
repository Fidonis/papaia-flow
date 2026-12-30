"""What the review of a version shows (FL-06, FLO-07-A1; ADR 0163)."""

from __future__ import annotations

from papaia_flow_definition.strict_yaml import load
from papaia_flow_services import review_view

V1 = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: ra1, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - {id: read, title: Rechnung lesen, type: set@1, values: {a: 1}}
    - {id: tell, type: set@1, values: {b: 2}}
    - {id: done, type: end@1, outcome: succeeded}
"""
V2 = (
    V1.replace("values: {b: 2}", "values: {b: 3}")
    .replace(
        "    - {id: read, title: Rechnung lesen, type: set@1, values: {a: 1}}\n"
        "    - {id: tell, type: set@1, values: {b: 3}}\n",
        "    - {id: tell, type: set@1, values: {b: 3}}\n"
        "    - {id: read, title: Rechnung lesen, type: set@1, values: {a: 1}}\n"
        "    - {id: file, title: Ablegen, type: set@1, values: {c: 1}}\n",
    )
    .replace("data_class: internal", "data_class: confidential")
)


def test_changes_are_named_by_kind_and_plain_name() -> None:
    found = review_view.changes(load(V1).data, load(V2).data)
    assert {"kind": "step_added", "name": "Ablegen"} in found
    assert {"kind": "step_changed", "name": "tell"} in found
    assert {"kind": "step_moved", "name": "Rechnung lesen", "from": 1, "to": 2} in found
    assert {"kind": "data_class_changed", "from": "internal", "to": "confidential"} in found
    assert not [c for c in found if c["kind"].startswith("trigger")]
    removed = review_view.changes(load(V2).data, load(V1).data)
    assert {"kind": "step_removed", "name": "Ablegen"} in removed
    assert review_view.changes(None, load(V1).data) == [{"kind": "first_version"}]


def test_the_text_compare_marks_lines_of_both_versions() -> None:
    result = review_view.compare(V1, V2)
    ops = {(line["op"], line["text"].strip()) for line in result["lines"]}
    assert ("-", "data_class: internal") in ops
    assert ("+", "data_class: confidential") in ops
    assert ("=", "kind: Workflow") in ops
    assert result["cut"] is False
    first = review_view.compare(None, V1)
    assert {line["op"] for line in first["lines"]} == {"+"}


def test_the_own_version_is_kept_from_its_author_only_while_a_second_person_is_needed() -> None:
    release = {"authors": ["p-anna"], "submitter": "p-anna"}
    assert review_view.self_review(release, "p-anna", ["four_eyes"]) is True
    assert review_view.self_review(release, "p-anna", []) is False
    assert review_view.self_review(release, "p-ben", ["four_eyes"]) is False
    assert review_view.self_review(release, "", ["four_eyes"]) is False


MODEL = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: ra1, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: read
      title: Rechnung lesen
      type: llm@1
      timeout: 30s
      model: papaia-chat
      system: Summarise the invoice in one sentence.
      input: {invoice: "${trigger.data}"}
    - id: decide
      type: switch@1
      cases:
        - when: "${steps.read.output.text == 'ok'}"
          steps:
            - id: keep
              title: Mitteilen
              type: notify@1
              to: {persons: [p-anna]}
              subject: Rechnung gelesen
              text: "${steps.read.output.text}"
    - {id: fixed, type: set@1, values: {a: 1}}
"""


def test_the_review_names_the_steps_that_use_a_model_answer() -> None:
    """FLO-45-A9: a branch or value from a model answer is shown as
    model-dependent, by its plain name and the model step it reads."""
    found = review_view.model_dependent(MODEL)
    assert found == [
        {"step": "decide", "models": ["Rechnung lesen"]},
        {"step": "Mitteilen", "models": ["Rechnung lesen"]},
    ]
    assert review_view.model_dependent(V1) == []
    # A text that is no definition shows nothing rather than failing the review.
    assert review_view.model_dependent("kind: [") == []


def test_the_model_dependent_list_is_bounded() -> None:
    steps = "".join(
        f"    - {{id: s{i}, type: notify@1, to: {{persons: [p-anna]}}, subject: S,"
        f' text: "${{steps.read.output.text}}"}}\n'
        for i in range(review_view.MAX_CHANGES + 5)
    )
    text = MODEL.split("    - id: decide\n", maxsplit=1)[0] + steps
    found = review_view.model_dependent(text)
    assert len(found) == review_view.MAX_CHANGES
    assert all(item["models"] == ["Rechnung lesen"] for item in found)


def test_the_review_shows_that_a_model_step_uses_the_company_memory() -> None:
    before = MODEL
    after = before.replace("type: llm@1", "type: llm@1\n      company_memory: true")
    assert {"kind": "step_changed", "name": "Rechnung lesen"} in review_view.changes(
        load(before).data, load(after).data
    )
    lines = {(x["op"], x["text"].strip()) for x in review_view.compare(before, after)["lines"]}
    assert ("+", "company_memory: true") in lines


def _folder(trigger_id: str, kind: str = "files/new_file@1", **config: object) -> dict[str, object]:
    return {"spec": {"triggers": [{"id": trigger_id, "type": kind, "config": config}]}}


def test_a_folder_trigger_new_to_the_workflow_picks_up_the_files_already_there() -> None:
    # Round 2, no. 8: activation started runs for files already in the folder
    # without a word; the review names it before.
    after = _folder("new-file", directory="/eingang/", subfolders=True)
    assert review_view.existing_files(None, after) == [{"directory": "eingang", "subfolders": True}]
    # The same trigger in the version before keeps its position: nothing again.
    assert review_view.existing_files(_folder("new-file", directory="alt"), after) == []
    # Another id or another type begins anew.
    assert review_view.existing_files(_folder("other"), after) != []
    assert review_view.existing_files(_folder("new-file", "mail/received@1"), after) != []
    # Other triggers pick up nothing.
    assert review_view.existing_files(None, _folder("m", "mail/received@1")) == []
    assert review_view.existing_files(None, {"spec": {}}) == []


def test_the_outline_names_triggers_and_steps_in_order_with_their_block() -> None:
    # Round 2, no. 9: the review showed a text compare only.
    data = load(
        "apiVersion: flow.papaia/v1beta1\nkind: Workflow\nmetadata: {name: o, folder: f}\n"
        "spec:\n  triggers:\n    - {id: hand, type: manual@1}\n"
        "  steps:\n    - {id: ask, type: approval@1, title: Chef fragen}\n"
        "    - id: guard\n      type: try@1\n      steps:\n        - {id: tell, type: notify@1}\n"
        "      catch:\n        - {id: stop, type: end@1}\n"
    ).data
    rows = review_view.outline(data)
    assert [(r["kind"], r["depth"], r["name"], r["block"]["de"]) for r in rows] == [
        ("trigger", 0, "hand", "Von Hand starten"),
        ("step", 0, "Chef fragen", "Freigabe"),
        ("step", 0, "guard", "Versuch mit Fehlerpfad"),
        ("step", 1, "tell", "Benachrichtigen"),
        ("step", 1, "stop", "Ende"),
    ]
    assert [r["titled"] for r in rows] == [False, True, False, False, False]
    # A value in a title reads as a placeholder (feedback 2026-12-29).
    titled = {
        "spec": {
            "steps": [{"id": "d", "type": "approval@1", "title": "Antrag: ${trigger.data.subject}"}]
        }
    }
    assert review_view.outline(titled)[0]["name"] == "Antrag: ‹subject›"
    assert review_view.outline({"spec": {"steps": [{"id": "x", "type": "files/write_file@1"}]}})[0][
        "block"
    ] == {
        "de": "files/write_file",
        "en": "files/write_file",
    }
