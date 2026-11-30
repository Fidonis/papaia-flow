"""``flow`` command line (WP9): offline commands, API commands, FA-14, FA-17, FA-21."""

from __future__ import annotations

import asyncio
import base64
import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from api_support import HELLO, ApiRig, api_rig, auth
from contract_support import manifest
from engine_support import dsn, run  # noqa: F401 - fixture
from link_support import CRM, write_addon

from papaia_flow_definition import strict_yaml
from papaia_flow_definition.schema import API_VERSION
from papaia_flow_definition.templates import templates
from papaia_flow_services import cli, workflows
from papaia_flow_services.commands import LocalControl

WRITER = HELLO.replace(
    """    - id: pause
      type: wait@1
      duration: 1h
""",
    """    - id: keep
      type: files/write_file@1
      idempotency_key: "${trigger.id}"
      input: {path: out.txt, text: hi}
""",
)

# FA-14: a set of broken definitions; API and CLI must agree on codes and positions.
BROKEN = [
    HELLO.replace("duration: 1h", "for: 1h"),
    HELLO.replace("id: done", "id: pause"),
    HELLO.replace("folder: demo", "folder: demo\n  folder: again"),
    HELLO.replace("outcome: succeeded", "outcome: succeeded\n      text: ${steps.nope.output}"),
    HELLO.replace("mode: service, identity: svc-flow-demo", "mode: service"),
    "apiVersion: [",
    "",
]


def flow(*argv: str, http: Callable[[Any], httpx.Client] | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = cli.main(list(argv), out=out, err=err, http=http)
    return status, out.getvalue(), err.getvalue()


def write(tmp: Path, name: str, text: str) -> str:
    path = tmp / name
    path.write_text(text, encoding="utf-8")
    return str(path)


# -- offline ------------------------------------------------------------------------------


def test_provider_init_writes_the_template(tmp_path: Path) -> None:
    """OP-107: ``flow provider init`` (the template's own tests are in the SDK)."""
    target = tmp_path / "meter"
    status, out, _ = flow("provider", "init", "meter", "--vendor", "Example", "--dir", str(target))
    assert status == 0 and "wrote 14 files" in out
    assert (target / "src/meter_provider/provider.py").is_file()
    status, _, err = flow("provider", "init", "meter", "--vendor", "Example", "--dir", str(target))
    assert status == 2 and "not empty" in err


def test_validate_reports_codes_and_positions(tmp_path: Path) -> None:
    good = write(tmp_path, "good.yaml", HELLO)
    bad = write(tmp_path, "bad.yaml", BROKEN[0])
    assert flow("workflow", "validate", good) == (0, "ok\n", "")
    status, out, _ = flow("workflow", "validate", bad)
    assert status == 1
    assert f"{bad}:15:7: FLOW-SCHEMA-UNKNOWN-FIELD unknown field 'for'" in out
    status, out, _ = flow("workflow", "validate", "--json", good, bad)
    assert [r["ok"] for r in json.loads(out)] == [True, False]
    assert flow("workflow", "validate", str(tmp_path / "missing.yaml"))[0] == 2


def test_capability_diff_shows_the_added_write_tool(tmp_path: Path) -> None:
    # FA-17: a second version with an additional writing tool.
    old, new = write(tmp_path, "v1.yaml", HELLO), write(tmp_path, "v2.yaml", WRITER)
    status, out, _ = flow("workflow", "diff", "--capabilities", old, new)
    report = json.loads(out)
    assert status == 0
    assert report["capabilities"]["added"] == ["tool:files/write_file:write"]
    assert "files/write_file@1" in report["lock"]["capabilities"]["added"]
    status, text, _ = flow("workflow", "diff", old, new)
    assert "+      type: files/write_file@1" in text
    assert "+ capability tool:files/write_file:write" in text
    assert "changed: definition, capabilities" in text
    assert json.loads(flow("workflow", "diff", "--json", old, old)[1])["changed_components"] == []


def test_plan_test_migrate_and_version(tmp_path: Path) -> None:
    hello = write(tmp_path, "hello.yaml", HELLO)
    status, out, _ = flow("workflow", "plan", hello)
    assert status == 0
    assert json.loads(out)["deployment_digest"].startswith("sha256:")
    assert flow("workflow", "plan", write(tmp_path, "b.yaml", BROKEN[0]))[0] == 1
    status, out, _ = flow("workflow", "test", hello)
    assert status == 0
    assert [s["id"] for s in json.loads(out)["first_steps"]] == ["pause"]
    assert flow("workflow", "test", write(tmp_path, "b2.yaml", BROKEN[0]))[0] == 1
    # FA-15 (ADR 0093): the cases of a regression file replay on a virtual clock.
    x1 = next(t for t in templates() if t.case == "X1")
    wf = write(tmp_path, "x1.yaml", x1.workflow)
    reg = write(tmp_path, "x1-regression.yaml", yaml.safe_dump(x1.regression))
    status, out, _ = flow("workflow", "test", wf, "--regression", reg)
    assert status == 0, out
    assert all(c["ok"] for c in json.loads(out)["cases"])
    broken = dict(
        x1.regression, cases=[dict(x1.regression["cases"][0], expect={"outcome": "failed"})]
    )
    status, out, _ = flow(
        "workflow", "test", wf, "--regression", write(tmp_path, "bad.yaml", yaml.safe_dump(broken))
    )
    assert status == 1
    assert json.loads(out)["cases"][0]["problems"] == ["outcome: expected failed, got succeeded"]
    assert (
        flow("workflow", "test", wf, "--regression", write(tmp_path, "f.yaml", "format: x"))[0] == 2
    )  # noqa: PLR2004
    # FA-21: every shipped version lifts to the current one without loss.
    status, out, err = flow("workflow", "migrate", hello)
    assert (status, out) == (0, HELLO)
    assert API_VERSION in err
    old = write(tmp_path, "old.yaml", HELLO.replace(API_VERSION, "flow.papaia/v0"))
    assert flow("workflow", "migrate", old)[0] == 1
    assert flow("workflow", "migrate", "--write", hello)[0] == 0
    assert Path(hello).read_text(encoding="utf-8") == HELLO
    status, out, _ = flow("version")
    assert json.loads(out)["format"] == API_VERSION
    assert flow("nope")[0] == 2
    assert flow("run", "list")[0] == 2  # no API address


def test_migration_steps_are_chained(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        workflows.MIGRATIONS,
        "flow.papaia/v1beta0",
        (API_VERSION, lambda t: t.replace("flow.papaia/v1beta0", API_VERSION)),
    )
    lifted, steps = workflows.migrate(HELLO.replace(API_VERSION, "flow.papaia/v1beta0"))
    assert (lifted, steps) == (HELLO, [f"flow.papaia/v1beta0 -> {API_VERSION}"])
    with pytest.raises(workflows.MigrationError):
        workflows.migrate("apiVersion: [")


# -- against the API ------------------------------------------------------------------------


class Bridge(httpx.BaseTransport):
    """Sync transport for the CLI thread that sends on the test's event loop."""

    def __init__(self, rig: ApiRig, loop: asyncio.AbstractEventLoop) -> None:
        self.rig, self.loop = rig, loop

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        async def send() -> httpx.Response:
            answer = await self.rig.http.request(
                request.method,
                str(request.url),
                content=request.read(),
                headers=dict(request.headers),
            )
            return httpx.Response(
                answer.status_code, headers=answer.headers, content=answer.content
            )

        return asyncio.run_coroutine_threadsafe(send(), self.loop).result(timeout=30)


def bridge(rig: ApiRig, *roles: str, sub: str = "u-1") -> Callable[[Any], httpx.Client]:
    loop = asyncio.get_running_loop()

    def make(_args: Any) -> httpx.Client:
        return httpx.Client(
            transport=Bridge(rig, loop), base_url="http://flow", headers=auth(*roles, sub=sub)
        )

    return make


async def aflow(*argv: str, http: Callable[[Any], httpx.Client]) -> tuple[int, Any, str]:
    status, out, err = await asyncio.to_thread(flow, *argv, http=http)
    return status, json.loads(out) if out.strip() else None, err


def test_api_and_cli_report_the_same_codes_and_positions(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            for i, text in enumerate(BROKEN):
                path = write(tmp_path, f"b{i}.yaml", text)
                _status, local, _ = await aflow("workflow", "validate", "--json", path, http=None)  # type: ignore[arg-type]
                remote = await r.http.post(
                    "/api/v1/workflows/validate",
                    json={"definition": text},
                    headers=auth("flow-author"),
                )
                pairs = [(x["code"], x["path"], x["line"], x["column"]) for x in local["issues"]]
                assert pairs, text
                assert pairs == [
                    (x["code"], x["path"], x["line"], x["column"]) for x in remote.json()["issues"]
                ]

    run(body())


def test_api_commands(dsn: str, tmp_path: Path) -> None:  # noqa: F811, PLR0915
    async def body() -> None:  # noqa: PLR0915 - one walk through every command
        async with api_rig(dsn) as r:
            admin = bridge(r, "flow-admin")
            # Retry and replay are operator duties; payloads only for the starter (3.3).
            operator = bridge(r, "flow-operator")
            hello = write(tmp_path, "hello.yaml", HELLO)
            # Without a release the version is not activated (SE-13).
            status, _, err = await aflow("workflow", "apply", hello, http=admin)
            assert status != 0
            assert "FLOW-RELEASE-APPROVAL-REQUIRED" in err
            _, release, _ = await aflow("release", "submit", hello, http=admin)
            assert (release["state"], release["slots"]) == (
                "submitted",
                ["reviewer", "data_owner", "service_account"],
            )
            rid = str(release["id"])
            status, _, err = await aflow("release", "approve", rid, http=admin)
            # Four eyes are on: the administrator never approves the own version.
            assert "FLOW-REVIEW-SELF" in err
            # ADR 0083: a release without language-model steps has no test-set run.
            status, _, err = await aflow("release", "evaluate", rid, http=admin)
            assert (status != 0, "FLOW-API-CONFLICT" in err) == (True, True)
            status, _, err = await aflow("release", "evaluation", rid, http=admin)
            assert (status != 0, "FLOW-API-NOT-FOUND" in err) == (True, True)
            for slot, who in (
                ("reviewer", "rev"),
                ("data_owner", "dob"),
                ("service_account", "sao"),
            ):
                reviewer = bridge(r, "flow-reviewer", sub=who)
                _, release, _ = await aflow(
                    "release", "approve", rid, "--slot", slot, http=reviewer
                )
            assert release["state"] == "approved"
            _, listed_releases, _ = await aflow("release", "list", http=admin)
            assert [x["id"] for x in listed_releases["releases"]] == [release["id"]]
            auditor = bridge(r, "flow-auditor")
            _, evidence, _ = await aflow("release", "evidence", rid, http=auditor)
            assert [e["slot"] for e in evidence["evidence"]] == [
                "reviewer",
                "data_owner",
                "service_account",
            ]
            status, first, _ = await aflow("workflow", "apply", hello, http=admin)
            assert (status, first["state"]) == (0, "active")
            _, again, _ = await aflow("workflow", "apply", hello, http=admin)
            assert again["id"] == first["id"]  # same file, same key: no second deployment
            _, planned, _ = await aflow("workflow", "plan", "--remote", hello, http=admin)
            assert planned["diff"]["changed_components"] == []
            _, started, err = await aflow(
                "run", "start", "hello", "--input", '{"a": 1}', http=admin
            )
            assert "idempotency-key:" in err
            run_id = started["run_id"]
            _, listed, _ = await aflow("run", "list", "--workflow", "hello", http=admin)
            assert [x["run_id"] for x in listed["runs"]] == [run_id]
            _, view, _ = await aflow("run", "get", str(run_id), http=admin)
            assert (view["payload_view"], view["input"]) == ("withheld", None)
            _, cancelled, _ = await aflow(
                "run",
                "cancel",
                str(run_id),
                "--reason",
                "test",
                "--idempotency-key",
                "c1",
                http=admin,
            )
            assert cancelled["state"] == "cancelled"
            status, _, err = await aflow("run", "retry", str(run_id), http=admin)
            assert (status, "FLOW-ACCESS-NO-ROLE" in err) == (1, True)
            _, retried, _ = await aflow("run", "retry", str(run_id), http=operator)
            assert retried["retry_of"] == run_id
            _, resumed, _ = await aflow(
                "run", "retry", str(run_id), "--from-failed-step", http=operator
            )
            assert (resumed["retry_of"], resumed["from"]) == (run_id, "failed_step")
            _, found, _ = await aflow("run", "list", "--key", f"resume:{run_id}", http=admin)
            assert [x["run_id"] for x in found["runs"]] == [resumed["run_id"]]
            # Only a caller run in needs_reauth continues (SE-08): hello is 'service'.
            status, _, err = await aflow("run", "reauth", str(run_id), http=admin)
            assert (status, "FLOW-API-CONFLICT" in err) == (1, True)
            _, logs, _ = await aflow("run", "logs", str(run_id), http=admin)
            assert logs["journal"][-1]["target"] == "cancelled"
            status, _, err = await aflow(
                "run", "review", str(run_id), "--decision", "cancel", "--reason", "x", http=admin
            )
            assert status == 1
            assert "FLOW-API-CONFLICT" in err
            german = bridge(r, "flow-auditor")
            status, _, err = await aflow("--lang", "de", "run", "start", "hello", http=german)
            assert status == 1
            assert "FLOW-ACCESS-NO-ROLE: Ihre Rolle erlaubt diese Aktion nicht." in err
            assert "Nächster Schritt:" in err
            # providers, subscriptions, events
            other = write(tmp_path, "other.json", json.dumps(manifest("other")))
            _, reg, _ = await aflow("provider", "register", other, http=admin)
            assert reg["name"] == "other"
            _, provs, _ = await aflow("provider", "list", http=admin)
            assert [p["name"] for p in provs["providers"]] == ["demo", "other"]
            _, ver, _ = await aflow("provider", "verify", "other", http=admin)
            assert ver["findings"] == [{"code": "provider_not_accepted", "detail": "proposed"}]
            _, decided, _ = await aflow(
                "provider",
                "approve",
                "other",
                "--reason",
                "checked",
                http=bridge(r, "flow-reviewer", sub="rev"),
            )
            assert decided["state"] == "accepted"
            _, ver, _ = await aflow("provider", "verify", "other", http=admin)
            assert ver["ok"] is True
            seq = await r.event(first["definition_digest"])
            _, subs, _ = await aflow("subscription", "list", "--provider", "demo", http=admin)
            assert [s["id"] for s in subs["subscriptions"]] == ["s1"]
            _, sub, _ = await aflow("subscription", "get", "s1", http=admin)
            assert sub["position"] == "p1"
            _, reset, _ = await aflow("subscription", "reset-position", "s1", "--clear", http=admin)
            assert reset["position"] is None
            _, events, _ = await aflow("event", "list", "--subscription", "s1", http=admin)
            assert [e["sequence"] for e in events["events"]] == [seq]
            _, got, _ = await aflow("event", "get", str(seq), http=admin)
            assert got["id"] == "e1"
            _, replayed, _ = await aflow("event", "replay", str(seq), http=operator)
            assert replayed["replay_of"] == seq
            draft = write(tmp_path, "v2.yaml", HELLO.replace("1h", "2h"))
            _, drafted, _ = await aflow("workflow", "apply", "--draft", draft, http=admin)
            assert drafted["state"] == "draft"

    run(body())


def test_unreachable_api_exits_with_three() -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    def make(_args: Any) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(refused), base_url="http://flow")

    status, _, err = flow("provider", "list", http=make)
    assert status == 3
    assert "not reachable" in err


def test_access_and_switch_commands(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            admin = bridge(r, "flow-admin")
            await r.approve()
            await aflow("workflow", "apply", write(tmp_path, "h.yaml", HELLO), http=admin)
            _, listed, _ = await aflow("workflow", "list", http=admin)
            assert [w["workflow"] for w in listed["workflows"]] == ["hello"]
            _, one, _ = await aflow("workflow", "get", "hello", http=admin)
            assert one["active"]["workflow"] == "hello"
            _, folder, _ = await aflow("access", "folder", "/team", http=admin)
            assert folder == {"path": "/team"}
            ids = []
            for person in ("P-a", "P-b"):
                _, bound, _ = await aflow(
                    "access", "bind", "person", person, "/team", "owner", http=admin
                )
                ids.append(bound["id"])
            _, bindings, _ = await aflow("access", "bindings", "--folder", "/team", http=admin)
            assert [b["subject"] for b in bindings["bindings"]] == ["P-a", "P-b"]
            _, more, _ = await aflow(
                "access", "bind", "person", "P-c", "/team", "owner", http=admin
            )
            _, revoked, _ = await aflow("access", "revoke", str(more["id"]), http=admin)
            assert revoked == {"id": more["id"], "revoked": True}
            _, sim, _ = await aflow(
                "access",
                "simulate",
                "--person",
                "P-a",
                "--role",
                "flow-author",
                "--folder",
                "/team",
                "--environment",
                "dev",
                http=admin,
            )
            decisions = {d["action"]: d["allowed"] for d in sim["decisions"]}
            assert decisions["edit_draft"] is True
            assert decisions["approve_release"] is False
            _, on, _ = await aflow("switch", "folder:/demo", "on", "--reason", "x", http=admin)
            assert on["on"] is True
            # ADR 0134: the stop of the installation, and the scopes for operators.
            _, stopped, _ = await aflow("stopped", http=admin)
            assert (stopped["stopped"], stopped["switches"]) == (False, ["folder:demo"])
            status, _, err = await aflow("switch", "global", "on", "--reason", "x", http=admin)
            # Installation-wide switches only under break-glass (SE-27, ADR 0060).
            assert status != 0 and "FLOW-ACCESS-BREAKGLASS-INACTIVE" in err

    run(body())


def test_export_promote_and_rollback_commands(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:  # AR-37, AR-38 over the CLI
        async with api_rig(dsn) as r:
            await r.apply()
            first = await r.api.deployments.active("hello")
            assert first is not None
            await r.apply(HELLO.replace("duration: 1h", "duration: 2h"))
            operator = bridge(r, "flow-operator", sub="otto")
            status, bundle, err = await aflow("workflow", "export", "hello", http=operator)
            assert status == 0, err
            assert (bundle["kind"], bundle["environment"]) == ("FlowBundle", "dev")
            status, _, err = await aflow(
                "workflow", "rollback", "hello", first["deployment_digest"], http=operator
            )
            assert status == 0, err
            active = await r.api.deployments.active("hello")
            assert active is not None
            assert active["deployment_digest"] == first["deployment_digest"]
            # Promotion from the own environment is refused; from test it is a submission.
            same = write(tmp_path, "same.json", json.dumps(bundle))
            status, _, err = await aflow("workflow", "promote", same, http=operator)
            assert "FLOW-PROMOTION-SAME-ENVIRONMENT" in err
            other = write(tmp_path, "other.json", json.dumps({**bundle, "environment": "test"}))
            status, release, err = await aflow("workflow", "promote", other, http=operator)
            assert status == 0, err
            assert release["promoted_from"]["environment"] == "test"
            status, _, err = await aflow("workflow", "promote", str(tmp_path / "x"), http=operator)
            assert status == 2  # noqa: PLR2004
            assert "not a readable JSON file" in err
            status, retired, err = await aflow(
                "workflow", "retire", "hello", "--reason", "replaced", http=operator
            )
            assert status == 0, err
            assert retired["state"] == "retired"
            assert await r.api.deployments.active("hello") is None

    run(body())


def test_connection_commands(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    """ADR 0052: create, approve, grant, usage and a secret from a file; the
    value is in no output."""

    async def body() -> None:
        async with api_rig(dsn, shipped=("sql",)) as r:
            admin = bridge(r, "flow-admin", sub="adm1")
            spec = {
                "name": "crm",
                "contract": "sql@1",
                "provider": "sql",
                "effect": "read",
                "hosts": ["db.internal"],
                "data_class": "internal",
            }
            _, created, _ = await aflow(
                "connection", "create", write(tmp_path, "c.json", json.dumps(spec)), http=admin
            )
            assert (created["version"], created["slots"]) == (1, ["admin"])
            _, decided, _ = await aflow(
                "connection",
                "approve",
                "crm",
                "1",
                "--reason",
                "ok",
                http=bridge(r, "flow-admin", sub="adm2"),
            )
            assert decided["state"] == "approved"
            author = bridge(r, "flow-author", sub="aut")
            status, _, err = await aflow("connection", "usage", "crm", http=author)
            assert status != 0
            assert "FLOW-ACCESS-NO-USE-RIGHT" in err
            _, granted, _ = await aflow(
                "connection", "grant", "crm", "--kind", "person", "--subject", "P-aut", http=admin
            )
            _, usage, _ = await aflow("connection", "usage", "crm", http=author)
            assert usage["effect"] == "read"
            _, _, _ = await aflow("connection", "revoke", str(granted["id"]), http=admin)
            value = write(tmp_path, "pw.txt", "pw-from-file-0815\n")
            status, out, err = await asyncio.to_thread(
                flow,
                "connection",
                "set-secret",
                "crm",
                "password",
                "--from-file",
                value,
                http=admin,
            )
            assert status == 0, err
            assert "pw-from-file-0815" not in out + err
            _, listed, _ = await aflow("connection", "secrets", "crm", http=admin)
            assert [s["name"] for s in listed["secrets"]] == ["password"]
            secret = await r.api.control.secrets.read("crm", "password")  # type: ignore[attr-defined]
            assert secret.value == "pw-from-file-0815"
            _, gone, _ = await aflow("connection", "delete-secret", "crm", "password", http=admin)
            assert gone["deleted"] is True
            _, shown, _ = await aflow("connection", "get", "crm", http=admin)
            assert shown["versions"][0]["state"] == "approved"
            _, overview, _ = await aflow("connection", "list", http=admin)
            assert overview["connections"][0]["in_force"] == 1

    run(body())


def test_links_and_the_catalogue_from_the_command_line(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    # ADR 0115: `flow link ...` and `flow catalogue` are the API, nothing else.
    async def body() -> None:
        async with api_rig(dsn) as r:
            control = r.api.control
            assert isinstance(control, LocalControl)
            write_addon(tmp_path, "crm-standin", CRM)
            assert await control.links.scan(tmp_path) == {"proposed": 1}
            admin = bridge(r, "flow-admin", sub="adm")
            reviewer = bridge(r, "flow-reviewer", sub="rev")
            _, listed, _ = await aflow("link", "list", http=admin)
            assert [(x["addon"], x["state"]) for x in listed["links"]] == [
                ("crm-standin", "proposed")
            ]
            # A decision names the declaration `flow link show` printed.
            _, proposed, _ = await aflow("link", "show", "crm-standin", http=reviewer)
            digest = proposed["decision_digest"]
            decide = ("link", "approve", "crm-standin", "--digest", digest, "--reason")
            status, _, err = await aflow(*decide, "ok", http=admin)
            assert (status, "FLOW-ACCESS-NO-ROLE" in err) == (1, True)
            other = "sha256:" + "0" * 64
            status, _, err = await aflow(
                "link", "approve", "crm-standin", "--digest", other, "--reason", "ok", http=reviewer
            )
            assert (status, "FLOW-LINK-DECLARATION-CHANGED" in err) == (1, True)
            _, decided, _ = await aflow(*decide, "checked", http=reviewer)
            assert decided["state"] == "active"
            _, shown, _ = await aflow("link", "show", "crm-standin", http=admin)
            assert shown["types"] == ["crm_standin/add_note@1", "crm_standin/find_customer@1"]
            # The approved declaration as the link bridge reads it.
            _, approved, _ = await aflow("link", "show", "crm-standin", "--declaration", http=admin)
            assert approved == {"addon": "crm-standin", "version": "1.2.0", "declaration": CRM}
            secret = write(tmp_path, "signing.txt", base64.b64encode(b"s" * 32).decode() + "\n")
            _, stored, _ = await aflow(
                "link", "secret", "crm-standin", "--from-file", secret, http=admin
            )
            assert stored["addon"] == "crm-standin"
            assert "value" not in stored
            _, held, _ = await aflow("link", "quarantine", "crm-standin", http=admin)
            assert held == {"events": []}
            status, _, err = await aflow("link", "replay", "crm-standin", "7", http=admin)
            assert (status, "FLOW-LINK-NOT-QUARANTINED" in err) == (1, True)
            _, catalogue, _ = await aflow("catalogue", "--origin", "link", http=admin)
            assert [e["type"] for e in catalogue["entries"]] == shown["types"]
            _, everything, _ = await aflow("catalogue", http=admin)
            assert {"wait@1", "demo/tick@1"} <= {e["type"] for e in everything["entries"]}
            _, stopped, _ = await aflow(
                "link", "suspend", "crm-standin", "--reason", "incident", http=admin
            )
            assert stopped["state"] == "suspended"
            _, catalogue, _ = await aflow("catalogue", "--origin", "link", http=admin)
            assert catalogue["entries"] == []

    run(body())


# -- identity of a workflow (FL-14; FLO-27-A4/A5, ADR 0169) -------------------------------


class _Recorder:
    """flow-api as a mock: records the calls, answers with ``answer``."""

    def __init__(self, status: int = 201, body: dict[str, Any] | None = None) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.status, self.body = status, body if body is not None else {"state": "draft"}

    def make(self, _args: Any) -> httpx.Client:
        def handle(request: httpx.Request) -> httpx.Response:
            sent = json.loads(request.content) if request.content else None
            self.calls.append((request.method, request.url.path, sent))
            return httpx.Response(self.status, json=self.body)

        return httpx.Client(transport=httpx.MockTransport(handle), base_url="http://flow")


def test_the_identity_option_sets_who_the_workflow_runs_as(tmp_path: Path) -> None:
    path = write(tmp_path, "hello.yaml", HELLO)
    api = _Recorder()
    status, _, err = flow(
        "workflow", "apply", "--draft", "--identity", "svc-flow-d1", path, http=api.make
    )
    assert status == 0, err
    ((method, url, sent),) = api.calls
    assert (method, url) == ("POST", "/api/v1/workflows")
    assert yaml.safe_load(sent["definition"])["spec"]["run_as"] == {
        "mode": "service",
        "identity": "svc-flow-d1",
    }
    status, _, err = flow("release", "submit", "--identity", "caller", path, http=api.make)
    assert status == 0, err
    assert yaml.safe_load(api.calls[-1][2]["definition"])["spec"]["run_as"] == {"mode": "caller"}
    # The file itself is left as it is.
    assert Path(path).read_text(encoding="utf-8") == HELLO


# Plain scalars YAML 1.1 reads otherwise than the YAML 1.2 core schema of
# definitions (strict_yaml): booleans, underscore numbers, octal and nulls.
AMBIGUOUS = HELLO.replace(
    "      duration: 1h\n",
    "      duration: 1h\n"
    "    - id: note\n"
    "      type: set@1\n"
    "      values: {answer: no, country: NO, switch: on, size: 1_000, mode: 0o17,"
    " when: 2026-11-24, empty: ~, yes_word: Yes, ratio: 1.5, real: true}\n",
).replace("run_as: {mode: service, identity: svc-flow-demo}", "run_as: {mode: caller}")


@pytest.mark.parametrize("identity", ["svc-flow-demo", "caller"])
def test_the_identity_option_changes_nothing_but_run_as(tmp_path: Path, identity: str) -> None:
    before = strict_yaml.load(AMBIGUOUS).data
    assert before["spec"]["steps"][1]["values"]["answer"] == "no"
    for command in (("workflow", "apply", "--draft"), ("release", "submit")):
        api = _Recorder()
        status, _, err = flow(
            *command, "--identity", identity, write(tmp_path, "a.yaml", AMBIGUOUS), http=api.make
        )
        assert status == 0, err
        after = strict_yaml.load(api.calls[-1][2]["definition"]).data
        run_as = after["spec"].pop("run_as")
        chosen = {"mode": "service", "identity": identity}
        assert run_as == ({"mode": "caller"} if identity == "caller" else chosen)
        expected = json.loads(json.dumps(before))
        del expected["spec"]["run_as"]
        assert after == expected
        # The file differs from the one sent: the command says so.
        assert "--identity" in err and "comments" in err


# A caller workflow with a follow-on 'service' section (AR-06, ADR 0092): its
# run_as.identity names the account of that section.
SECTIONED = HELLO.replace(
    "run_as: {mode: service, identity: svc-flow-demo}",
    "run_as: {mode: caller, identity: svc-flow-next}",
).replace(
    "    - id: done\n",
    "    - id: later\n"
    "      type: block@1\n"
    "      as: service\n"
    "      steps:\n"
    "        - id: inner\n"
    "          type: wait@1\n"
    "          duration: 1m\n"
    "    - id: done\n",
)


@pytest.mark.parametrize(
    ("text", "identity", "run_as"),
    [
        # 'caller' keeps the account of the 'service' section.
        (SECTIONED, "caller", {"mode": "caller", "identity": "svc-flow-next"}),
        (
            SECTIONED.replace("mode: caller", "mode: service"),
            "caller",
            {"mode": "caller", "identity": "svc-flow-next"},
        ),
        (SECTIONED, "svc-flow-d1", {"mode": "service", "identity": "svc-flow-d1"}),
        # Without a 'service' section 'caller' names no account.
        (HELLO, "caller", {"mode": "caller"}),
    ],
)
def test_the_identity_option_changes_only_mode_and_identity(
    tmp_path: Path, text: str, identity: str, run_as: dict[str, str]
) -> None:
    api = _Recorder()
    status, _, err = flow(
        "workflow",
        "apply",
        "--draft",
        "--identity",
        identity,
        write(tmp_path, "r.yaml", text),
        http=api.make,
    )
    assert status == 0, err
    sent = strict_yaml.load(api.calls[-1][2]["definition"]).data
    assert sent["spec"]["run_as"] == run_as
    assert sent["spec"]["steps"] == strict_yaml.load(text).data["spec"]["steps"]


def test_an_identity_on_a_definition_that_is_not_strict_yaml_is_refused(tmp_path: Path) -> None:
    api = _Recorder()
    status, _, err = flow(
        "workflow",
        "apply",
        "--identity",
        "caller",
        write(tmp_path, "b.yaml", HELLO.replace("folder: demo", "folder: &a demo")),
        http=api.make,
    )
    assert status != 0 and "--identity" in err
    assert api.calls == []


@pytest.mark.parametrize("value", ["system", "svc-studio-x", "flow-engine", ""])
def test_an_identity_that_names_nobody_is_refused_before_any_call(
    tmp_path: Path, value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    api = _Recorder()
    status, _, _ = flow(
        "workflow", "apply", "--identity", value, write(tmp_path, "h.yaml", HELLO), http=api.make
    )
    # argparse writes the usage error itself.
    assert status == 2 and "svc-flow-<purpose>" in capsys.readouterr().err
    assert api.calls == []


def test_the_server_decides_whether_the_account_may_be_named(tmp_path: Path) -> None:
    refused = _Recorder(403, {"code": "FLOW-SERVICE-ACCOUNT-NOT-ALLOWED", "title": "x"})
    status, _, err = flow(
        "workflow",
        "apply",
        "--draft",
        "--identity",
        "svc-flow-d1",
        write(tmp_path, "h.yaml", HELLO),
        http=refused.make,
    )
    assert status != 0 and "FLOW-SERVICE-ACCOUNT-NOT-ALLOWED" in err
    listing = _Recorder(200, {"service_accounts": ["svc-flow-d1"]})
    status, out, _ = flow("workflow", "service-accounts", http=listing.make)
    assert status == 0 and json.loads(out) == {"service_accounts": ["svc-flow-d1"]}
    assert listing.calls == [("GET", "/api/v1/service-accounts", None)]
