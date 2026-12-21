"""Own templates of the installation (ADR 0189).

The first part needs no database; the API part needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import json

from api_support import auth
from engine_support import dsn, run  # noqa: F401 - fixture
from test_bundles import get, installation, post

from papaia_flow_definition.strict_yaml import load
from papaia_flow_services import own_templates

SOURCE = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: offer, folder: demo, title: Angebot}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers: [{id: start, type: manual@1}]
  steps:
    - id: values
      type: set@1
      values: {sum: 1}
      ui: {test_output: {sum: 41}, x: 1}
    - id: only
      type: set@1
      values: {n: 2}
      ui: {test_output: {n: 3}}
    - {id: done, type: end@1, outcome: succeeded}
"""


def test_a_draft_from_a_template_has_no_test_data_and_its_new_place() -> None:
    text = own_templates.draft_text(
        SOURCE, {"name": "offer-b", "folder": "sales", "title": "Angebot B"}
    )
    data = load(text).data
    assert data["metadata"] == {"name": "offer-b", "folder": "sales", "title": "Angebot B"}
    steps = data["spec"]["steps"]
    assert steps[0]["ui"] == {"x": 1}
    assert "ui" not in steps[1]
    assert steps[0]["values"] == {"sum": 1}
    # The source is not changed.
    assert "test_output" in SOURCE


def test_an_admin_of_the_folder_saves_and_every_author_uses_a_template(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with installation(dsn) as r:
            await r.apply(SOURCE)
            refused = await post(
                r, "/workflows/offer/template", {"title": "Angebot"}, "flow-author", sub="anna"
            )
            assert refused.status_code == 403, refused.text  # noqa: PLR2004
            saved = await post(
                r, "/workflows/offer/template", {"title": "Angebot", "description": "Mit Summe"}
            )
            assert saved.status_code == 201, saved.text  # noqa: PLR2004
            ident = saved.json()["own_template"]
            again = await post(r, "/workflows/offer/template", {"title": "Noch einmal"})
            assert again.json()["code"] == "FLOW-API-CONFLICT"

            listed = await get(r, "/start/templates", "flow-author", sub="anna")
            assert listed.status_code == 200, listed.text  # noqa: PLR2004
            (own,) = listed.json()["own"]
            assert (own["own_template"], own["title"]["de"], own["removable"]) == (
                ident,
                "Angebot",
                False,
            )
            assert "bundle" not in own

            used = await post(
                r,
                "/start/drafts",
                {
                    "own_template": ident,
                    "name": "offer-anna",
                    "folder": "demo",
                    "title": "Mein Angebot",
                },
                "flow-author",
                sub="anna",
            )
            assert used.status_code == 201, used.text  # noqa: PLR2004
            assert (used.json()["state"], used.json()["start"]) == ("draft", "own_template")
            stored = await r.env.pool.fetchval(
                "SELECT definition FROM flow_api.deployments WHERE workflow = 'offer-anna'"
            )
            assert "test_output" not in stored
            missing = await post(
                r,
                "/start/drafts",
                {"own_template": ident + 1, "name": "x-y", "folder": "demo", "title": "X"},
                "flow-author",
                sub="anna",
            )
            assert missing.status_code == 404, missing.text  # noqa: PLR2004

            not_hers = await r.http.delete(
                f"/api/v1/start/templates/{ident}",
                headers=auth("flow-author", sub="anna", key="k-d1"),
            )
            assert not_hers.status_code == 403, not_hers.text  # noqa: PLR2004
            gone = await r.http.delete(
                f"/api/v1/start/templates/{ident}",
                headers=auth("flow-admin", sub="adm", key="k-d2"),
            )
            assert gone.status_code == 200, gone.text  # noqa: PLR2004
            assert (await get(r, "/start/templates", "flow-author", sub="anna")).json()["own"] == []
            rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            actions = [json.loads(row["body"])["action"] for row in rows]
            assert actions.count("template.saved") == actions.count("template.removed") == 1

    run(body())
