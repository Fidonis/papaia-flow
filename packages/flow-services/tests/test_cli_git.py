"""``flow git export|import`` against a stand-in of the API (ADR 0190)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import httpx

from papaia_flow_services import cli

DEFINITION = (
    "apiVersion: flow.papaia/v1beta1\nkind: Workflow\nmetadata: {name: offer, folder: sales}\n"
)
BUNDLE = json.dumps(
    {"format": 2, "content": {"definitions": [{"role": "root", "definition": DEFINITION}]}}
)


class Api:
    """Answers the calls of the command and keeps the imports it got."""

    def __init__(self) -> None:
        self.imports: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/workflows":
            return httpx.Response(
                200,
                json={
                    "workflows": [
                        {"workflow": "offer", "folder": "/sales", "state": "active"},
                        {"workflow": "named", "folder": "/hr", "state": "active"},
                        {"workflow": "idea", "folder": "/sales", "state": "draft"},
                    ]
                },
            )
        if path == "/api/v1/workflows/offer/bundle":
            return httpx.Response(200, content=BUNDLE.encode())
        if path == "/api/v1/workflows/named/bundle":
            return httpx.Response(422, json={"code": "FLOW-BUNDLE-PERSONS"})
        if path == "/api/v1/imports":
            body = json.loads(request.content)
            self.imports.append(body | {"key": request.headers["Idempotency-Key"]})
            return httpx.Response(201, json={"version": "1.0", "ready": True})
        return httpx.Response(404, json={"code": "FLOW-API-NOT-FOUND"})


def flow(api: Api, *argv: str) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()

    def http(_args: Any) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(api), base_url="http://flow")

    status = cli.main(list(argv), out=out, err=err, http=http)
    return status, out.getvalue()


def test_export_writes_bundle_and_definition_of_active_workflows(tmp_path: Path) -> None:
    api = Api()
    status, out = flow(api, "git", "export", str(tmp_path))
    # A workflow that names persons stays home and is reported.
    assert status == cli.FINDINGS
    assert out.splitlines() == ["refused   named FLOW-BUNDLE-PERSONS", "written sales/offer"]
    assert (tmp_path / "sales/offer.bundle.json").read_text() == BUNDLE
    assert (tmp_path / "sales/offer.yaml").read_text() == DEFINITION
    assert not (tmp_path / "sales/idea.yaml").exists()
    status, out = flow(api, "git", "export", str(tmp_path), "--workflow", "offer")
    assert (status, out) == (cli.OK, "unchanged sales/offer\n")


def test_import_sends_bundles_and_refuses_an_edited_definition(tmp_path: Path) -> None:
    api = Api()
    flow(api, "git", "export", str(tmp_path), "--workflow", "offer")
    status, out = flow(api, "git", "import", str(tmp_path))
    assert (status, out) == (cli.OK, "imported  sales/offer.bundle.json 1.0 ready\n")
    (first,) = api.imports
    assert (first["bundle"], first["accept_untrusted"]) == (BUNDLE, False)
    assert first["key"].startswith("import-")
    (tmp_path / "sales/offer.yaml").write_text(DEFINITION + "# edited\n")
    status, out = flow(api, "git", "import", str(tmp_path))
    assert (status, out) == (cli.FINDINGS, "differs   sales/offer.bundle.json\n")
    assert len(api.imports) == 1


def test_a_folder_never_leads_outside_the_directory(tmp_path: Path) -> None:
    class Odd(Api):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/v1/workflows":
                rows = [{"workflow": "offer", "folder": "/../../etc", "state": "active"}]
                return httpx.Response(200, json={"workflows": rows})
            return super().__call__(request)

    status, _ = flow(Odd(), "git", "export", str(tmp_path / "out"))
    assert status == cli.FINDINGS
    assert not (tmp_path / "etc").exists()
