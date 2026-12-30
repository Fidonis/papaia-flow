"""Units of the services without a database: proofs, tokens, answers, CLI (ADR 0034, ADR 0036)."""

from __future__ import annotations

import asyncio
import datetime as dt
import inspect
import json
import logging
import stat
from pathlib import Path
from typing import Any

import httpx
import pytest

from papaia_flow_contract import pki
from papaia_flow_engine.interface import Claim, CompensationClaim, StepPlan
from papaia_flow_engine.retry import Outcome
from papaia_flow_services import pki_cli, provider_host, workflows
from papaia_flow_services.ingress_service import secrets_from
from papaia_flow_services.secret_store import Keyring
from papaia_flow_services.tokens import (
    LeaseProofs,
    ProofError,
)
from papaia_flow_services.worker import StepResult, answer_result

NOW = dt.datetime(2030, 1, 1, tzinfo=dt.UTC)


def _claim(worker: str = "worker/default/w1") -> Claim:
    return Claim(
        run_id=1,
        idx=0,
        step_id="a",
        fence=7,
        attempt=1,
        repeatability="safe",
        worker=worker,
        lease_until=NOW,
        deadline=NOW,
        plan=StepPlan("a", provider="p"),
    )


def test_step_proof_round_trip_and_binding() -> None:
    proofs = LeaseProofs(b"k" * 32)
    proof = proofs.step(_claim())
    assert proofs.open_step(proof, "worker/default/w1") == _claim()
    with pytest.raises(ProofError):
        proofs.open_step(proof, "worker/default/w2")
    with pytest.raises(ProofError):
        LeaseProofs(b"o" * 32).open_step(proof, "worker/default/w1")
    with pytest.raises(ProofError):
        proofs.open_step("garbage", "worker/default/w1")
    with pytest.raises(ProofError):
        proofs.open_compensation(proof, "worker/default/w1")  # other kind
    with pytest.raises(ValueError, match="32"):
        LeaseProofs(b"short")


def test_compensation_proof_round_trip() -> None:
    proofs = LeaseProofs(b"k" * 32)
    claim = CompensationClaim(1, "a", 9, 2, 1, "worker/default/w1", NOW, StepPlan("a/compensate/u"))
    assert proofs.open_compensation(proofs.compensation(claim), claim.worker) == claim


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ({"status": "succeeded", "output": 1}, StepResult(Outcome.OK, 1)),
        (
            {"status": "failed", "error": {"class": "rate_limited", "retry_after_s": 5}},
            StepResult(Outcome.RATE_LIMITED, {"class": "rate_limited", "message": None}, 5),
        ),
        (
            {"status": "failed", "error": {"class": "weird"}},
            StepResult(Outcome.PERMANENT, {"class": "weird", "message": None}, None),
        ),
        (
            {"status": "running"},
            StepResult(Outcome.UNKNOWN_OUTCOME, {"class": "unknown_outcome", "status": "running"}),
        ),
        (None, StepResult(Outcome.UNKNOWN_OUTCOME, {"class": "unknown_outcome"})),
        # A refusal names its reason code (FLOW-112); free text is no reason.
        (
            {"status": "failed", "error": {"class": "auth", "message": "secret_unredeemable"}},
            StepResult(
                Outcome.AUTH,
                {
                    "class": "auth",
                    "message": "secret_unredeemable",
                    "reason": "secret_unredeemable",
                },
            ),
        ),
        (
            {"status": "failed", "error": {"class": "auth", "message": "password of anna refused"}},
            StepResult(Outcome.AUTH, {"class": "auth", "message": "password of anna refused"}),
        ),
    ],
)
def test_answers_map_to_outcomes(answer: object, expected: StepResult) -> None:
    assert answer_result(answer) == expected  # type: ignore[arg-type]


def test_pki_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ca = tmp_path / "ca"
    out = tmp_path / "out"
    assert pki_cli.main(["init", str(ca)]) == 0
    with pytest.raises(SystemExit):
        pki_cli.main(["init", str(ca)])
    assert stat.S_IMODE((ca / "offline" / "root-ca").stat().st_mode) == 0o600
    for args in (
        ["provider", "files"],
        ["worker", "default", "w1"],
        ["server", "flow-control", "localhost"],
        ["client", "api"],
    ):
        assert pki_cli.main(["issue", *args, "--dir", str(ca), "--out", str(out)]) == 0
    names = capsys.readouterr().out.split()
    assert names == ["provider-files", "worker-default-w1", "server-flow-control", "client-api"]
    assert stat.S_IMODE((out / "worker-default-w1.key").stat().st_mode) == 0o600
    with pytest.raises(SystemExit):
        pki_cli.main(["issue", "worker", "only-pool", "--dir", str(ca), "--out", str(out)])
    serial = pki.Issued((out / "provider-files.pem").read_bytes(), b"").serial
    assert pki_cli.main(["revoke", f"{serial:X}", "--dir", str(ca)]) == 0
    assert (ca / "revoked.txt").read_text().split() == [f"{serial:X}"]
    assert pki_cli.main(["check", str(out / "provider-files.pem")]) == 0
    pki_cli.main(
        ["issue", "provider", "old", "--dir", str(ca), "--out", str(out), "--days", "0.0001"]
    )
    assert pki_cli.main(["check", str(out / "provider-old.pem")]) == 3


def test_signing_secrets_from_files(tmp_path: Path) -> None:
    (tmp_path / "files.secret").write_bytes(b"s" * 32 + b"\n")
    of = secrets_from(tmp_path)
    assert list(of("files")) == [b"s" * 32]
    assert list(of("other")) == []
    assert list(of("../x")) == []
    assert list(secrets_from(None)("files")) == []


def test_pki_keys_are_private_and_kept(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert pki_cli.main(["keys", str(tmp_path)]) == 0
    names = (
        "proof.key",
        "artifact.key",
        "context.pem",
        "idp-client.pem",
        "governance.pem",
        "pseudonym.key",
    )
    assert capsys.readouterr().out.split() == [
        "proof.key",
        "artifact.key",
        "context.pem",
        "idp-client.pem",
        "governance.pem",
        "pseudonym.key",
        "secret-master-1.key",
        "export.pem",
    ]
    for name in names:
        assert stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o600
    # Public JWKS of the ES256 keys (ADR 0056): no private part.
    for name, kid in (("context", "flow-context-1"), ("idp-client", "flow-idp-1")):
        (jwk,) = json.loads((tmp_path / f"{name}-jwks.json").read_text())["keys"]
        assert (jwk["kid"], jwk["crv"], "d" in jwk) == (kid, "P-256", False)
    # The master key loads as a keyring (32 bytes, not readable by others).
    (tmp_path / "ring").mkdir()
    (tmp_path / "secret-master-1.key").rename(tmp_path / "ring" / "dev-1.key")
    assert Keyring.load(tmp_path / "ring", "dev-1").active == "dev-1"
    before = (tmp_path / "proof.key").read_bytes()
    assert pki_cli.keys(tmp_path) == ["secret-master-1.key"]  # moved away above
    assert pki_cli.keys(tmp_path) == []
    assert (tmp_path / "proof.key").read_bytes() == before


def test_provider_host_knows_only_shipped_providers(tmp_path: Path) -> None:
    assert provider_host.app_for("files", {"FLOW_FILES_ROOT": str(tmp_path)}) is not None
    # enforce is the default: without the verifier settings the host refuses to start
    with pytest.raises(SystemExit, match="FLOW_CONTEXT_ISSUER"):
        provider_host.app_for("sql-standin", {"FLOW_STANDIN_DIR": str(tmp_path)})
    off = {"FLOW_STANDIN_DIR": str(tmp_path), "FLOW_CONTEXT_MODE": "off"}
    assert provider_host.app_for("sql-standin", off) is not None
    rows = tmp_path / "rows.json"
    rows.write_text("[]")
    env = {**off, "FLOW_STANDIN_ROWS": str(rows)}
    assert provider_host.app_for("sql-standin", env) is not None
    with pytest.raises(SystemExit):
        provider_host.app_for("other", {})


def test_provider_host_serves_the_mcp_bridge_with_the_approved_manifest(tmp_path: Path) -> None:
    """ADR 0075: the bridge is an OIDC resource; enforce needs the verifier."""
    from papaia_flow_providers.mcp_bridge import manifest_from_tools  # noqa: PLC0415

    manifest = manifest_from_tools("Wiki", [{"name": "search", "inputSchema": {}}]).manifest
    (tmp_path / "m.json").write_text(json.dumps(manifest))
    env = {"FLOW_MCP_MANIFEST": str(tmp_path / "m.json"), "FLOW_MCP_URL": "https://wiki/mcp"}
    with pytest.raises(SystemExit, match="FLOW_CONTEXT_ISSUER"):
        provider_host.app_for("mcp", env)
    assert provider_host.app_for("mcp", {**env, "FLOW_CONTEXT_MODE": "off"}) is not None


def test_provider_host_gives_sql_and_docs_an_artifact_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR 0080: export pages go over the stream bridge's mTLS and signing."""
    from papaia_flow_contract import spec  # noqa: PLC0415
    from papaia_flow_providers import sql  # noqa: PLC0415

    made: list[dict[str, str]] = []

    def client(env: dict[str, str]) -> httpx.AsyncClient:
        made.append(env)
        return httpx.AsyncClient()

    monkeypatch.setattr(provider_host, "stream_client", client)
    env = {
        "FLOW_INGRESS_URL": "https://flow-ingress:8443",
        "FLOW_INSTANCE": "sql-1",
        "FLOW_SIGNING_SECRET": "/run/flow/signing.secret",
        "FLOW_SERVICE_CA": "/run/flow/service-ca.pem",
    }
    flow = provider_host.artifact_client("sql", env)
    assert flow is not None and made == [env]
    assert (flow.provider, flow.instance) == ("sql", "sql-1")
    assert flow.manifest_digest == spec.manifest_digest(sql.MANIFEST)
    assert provider_host.artifact_client("docs", {}) is None
    assert provider_host.app_for("docs", env) is not None


def test_provider_host_gives_the_bridges_an_artifact_channel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """ADR 0228: the link bridge and the MCP bridge fetch files of the run
    under the name of their registration."""
    from papaia_flow_contract import spec  # noqa: PLC0415
    from papaia_flow_providers import link_bridge, mcp_bridge  # noqa: PLC0415

    monkeypatch.setattr(
        provider_host, "stream_client", lambda env, limits=None: httpx.AsyncClient()
    )
    monkeypatch.setattr(provider_host, "_certificate_key", lambda env: object())
    given: dict[str, dict[str, Any]] = {}
    for name, module in (("link", link_bridge), ("mcp", mcp_bridge)):
        monkeypatch.setattr(
            module, "create_app", lambda *a, name=name, **kw: given.setdefault(name, kw)
        )
    manifest = mcp_bridge.manifest_from_tools("Archive", [{"name": "upload"}]).manifest
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), "utf-8")
    declaration = {
        "api": 1,
        "source": "urn:papaia:addon:paper-archive",
        "actions": [
            {
                "name": "upload",
                "version": 1,
                "title": {"de": "Ablegen", "en": "File"},
                "via": "tools",
                "server": "archive-tools",
                "tool": "upload",
                "identity": "service",
                "effect": "write",
                "input_schema": {"type": "object"},
                "output_schema": {"type": "object"},
            }
        ],
    }
    (tmp_path / "declaration.json").write_text(
        json.dumps({"version": "1.0.0", "declaration": declaration}), "utf-8"
    )
    env = {
        "FLOW_INGRESS_URL": "https://flow-ingress:8443",
        "FLOW_INSTANCE": "bridge-1",
        "FLOW_SIGNING_SECRET": "/run/flow/signing.secret",
        "FLOW_SERVICE_CA": "/run/flow/service-ca.pem",
        "FLOW_CONTEXT_MODE": "off",
        "FLOW_MCP_MANIFEST": str(tmp_path / "manifest.json"),
        "FLOW_MCP_URL": "http://archive/mcp",
        "FLOW_LINK_ADDON": "paper-archive",
        "FLOW_LINK_DECLARATION": str(tmp_path / "declaration.json"),
    }
    provider_host.app_for("mcp", env)
    provider_host.app_for("link", env)
    assert given["mcp"]["artifacts"].provider == "archive"
    assert given["mcp"]["artifacts"].manifest_digest == spec.manifest_digest(manifest)
    assert given["link"]["artifacts"].provider == "paper_archive"
    # Without the channel the bridge starts; a call that names a file is refused.
    given.clear()
    del env["FLOW_INGRESS_URL"]
    provider_host.app_for("link", env)
    assert given["link"]["artifacts"] is None


def test_a_provider_without_a_signing_secret_starts_without_an_artifact_channel(
    tmp_path: Path,
) -> None:
    """The add-on's provider-files once had FLOW_INGRESS_URL but no signing
    secret and died at start (KeyError). An optional channel that is not
    wired leaves the provider running; read_file then answers permanent."""
    env = {"FLOW_INGRESS_URL": "https://flow-ingress:8443", "FLOW_FILES_ROOT": str(tmp_path)}
    assert provider_host.artifact_client("files", env) is None
    assert provider_host.app_for("files", env) is not None


def test_provider_host_redeems_for_every_provider_whose_contract_declares_secrets(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """FLOW-112: a provider whose contract declares secrets redeems them at
    flow-ingress with its certificate; one that declares none gets no
    redeemer (and so never a value), whatever the environment holds."""
    monkeypatch.setattr(
        provider_host, "stream_client", lambda env, limits=None: httpx.AsyncClient()
    )
    monkeypatch.setattr(provider_host, "_certificate_key", lambda env: object())
    env = {"FLOW_INGRESS_URL": "https://flow-ingress:8443", "FLOW_FILES_ROOT": "/tmp"}  # noqa: S108
    declaring = {
        name
        for name, manifest in provider_host.SHIPPED.items()
        if (manifest["spec"].get("connection") or {}).get("secrets")
    }
    assert {"http", "soap", "mail", "sql", "mqtt"} <= declaring
    assert not declaring & {"files", "schedule", "docs", "modbus", "webhook"}
    for name in declaring:
        found = provider_host.redeemer(name, env)
        assert found is not None and found.provider == name
    for name in ("files", "schedule", "docs"):
        assert provider_host.redeemer(name, env) is None
    handed: dict[str, dict[str, object]] = {}
    for table, name in ((provider_host.LISTENERS, "soap"), (provider_host.EXPORTS, "mail")):
        monkeypatch.setitem(table, name, lambda name=name, **kw: handed.setdefault(name, kw))
        provider_host.app_for(name, env)
    assert handed["soap"]["redeem"] is not None
    assert handed["mail"]["redeem"] is not None
    # mqtt runs as a stream provider; its listener for publish is app_for's
    # too, so a connection with credentials can be redeemed.
    monkeypatch.setitem(provider_host.LISTENERS, "mqtt", lambda **kw: handed.setdefault("mqtt", kw))
    provider_host.app_for("mqtt", env)
    assert handed["mqtt"]["redeem"] is not None
    # The stream path builds that listener through app_for, not bare: a bare
    # create_app() refused every publish with credentials (secret_unredeemable).
    stream = inspect.getsource(provider_host.run_stream)
    assert "mqtt.create_app(" not in stream
    assert "action_listener(env, app_for(name, env))" in stream
    with caplog.at_level(logging.WARNING):
        assert provider_host.redeemer("http", {}) is None
    assert "http declares secrets but has no FLOW_INGRESS_URL" in caplog.text


def test_provider_host_serves_the_m4_providers() -> None:
    """Every shipped provider of M4 with a listener has a host and a manifest
    under its own name (AR-51: same registry as any provider)."""
    for name in ("http", "soap", "docs", "sql", "mail", "modbus", "mqtt"):
        assert provider_host.app_for(name, {}) is not None
        assert provider_host.SHIPPED[name]["metadata"]["name"] == name
    # Stream providers have no listener for Flow; their manifest is shipped.
    assert provider_host.SHIPPED["webhook"]["metadata"]["name"] == "webhook"
    assert "webhook" in provider_host.STREAM
    # mqtt has both: the listener for publish and the stream bridge.
    assert "mqtt" in provider_host.STREAM
    # The R3 stand-in registers under the name of the provider it stands for.
    assert provider_host.SHIPPED["sql-standin"]["metadata"]["name"] == "sql"


def test_environment_from_json() -> None:

    env = workflows.environment_from(
        {"name": "dev", "connections": {"c": {"contract": "files@1", "endpoint": "e"}}}
    )
    assert env.name == "dev"
    assert env.connections["c"].contract == "files@1"
    assert env.connections["c"].endpoint == "e"
    assert env.connections["c"].data_class == ""
    # The class of a connection of the installation file (ADR 0121: answers).
    classed = {"contract": "sql@1", "data_class": "internal"}
    env = workflows.environment_from({"name": "dev", "connections": {"c": classed}})
    assert env.connections["c"].data_class == "internal"
    wrong = {"name": "dev", "connections": {"c": {**classed, "data_class": "secret"}}}
    for bad in ({}, {"name": "dev", "connections": {"c": {}}}, wrong):
        with pytest.raises(ValueError):
            workflows.environment_from(bad)
    # AR-36: one of the three environments, nothing else.
    for name in ("staging", "production", "Prod"):
        with pytest.raises(ValueError, match="AR-36"):
            workflows.environment_from({"name": name})


def test_provider_triggers_skip_builtin_ones() -> None:

    text = Path("deploy/compose/dev/demo/file-receipt.yaml")
    root = Path(__file__).resolve().parents[3]
    triggers = workflows.provider_triggers((root / text).read_text("utf-8"))
    assert triggers == [
        {
            "id": "new-pdf",
            "provider": "files",
            "trigger": "new_file",
            "version": 1,
            "config": {"directory": "incoming", "pattern": "*.pdf", "settle_s": 0},
            "connection": "dev-files",
        }
    ]


def test_worker_stand_ins() -> None:
    from papaia_flow_engine.retry import Outcome  # noqa: PLC0415
    from papaia_flow_services.worker import (  # noqa: PLC0415
        STANDIN_LLM_TEXT,
        standin_executors,
    )

    async def call(executor: Any, config: dict[str, Any]) -> StepResult:
        result: StepResult = await executor({"config": config})
        return result

    assert standin_executors("") == {}
    both = standin_executors("llm, notify")
    # A round of a model with tools is answered by the same stand-in.
    assert set(both) == {"llm", "llm.tools", "notify"}
    llm = asyncio.run(call(both["llm"], {"model": "m"}))
    assert (llm.outcome, llm.output["text"], llm.output["model"]) == (
        Outcome.OK,
        STANDIN_LLM_TEXT,
        "m",
    )
    sent = asyncio.run(call(both["notify"], {"to": {"roles": ["x"]}, "text": "abc"}))
    assert sent.output == {"delivered": False, "to": {"roles": ["x"]}, "chars": 3}
    with pytest.raises(ValueError, match="mail"):
        standin_executors("llm,mail")


def test_scope_effect_comes_from_the_manifest() -> None:
    """ADR 0056: ``ty_scope`` names the effect class; undeclared counts as write (SE-70)."""
    from papaia_flow_contract.registry import Target  # noqa: PLC0415 - local to this check

    target = Target("sql", None, "direct", "platform", "accepted", (), (("query", "read"),))
    assert target.effect("query") == "read"
    assert target.effect("drop") == "write"
