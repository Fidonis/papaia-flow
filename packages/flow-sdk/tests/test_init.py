"""``flow provider init`` (OP-107, AR-35): the template unchanged passes the
conformance levels (B-12); its YAML files pass the repository's yamllint
rules; the runtime serves only over mTLS."""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest
import yaml
from yamllint import linter  # type: ignore[import-untyped]
from yamllint.config import YamlLintConfig  # type: ignore[import-untyped]

from papaia_flow_contract_core import spec
from papaia_flow_contract_core.signing import SigningAuth
from papaia_flow_contract_core.tls import MTLSProtocol
from papaia_flow_sdk import init, runtime
from papaia_flow_sdk.provider import Provider

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Path:
    target = tmp_path_factory.mktemp("gen") / "meter-provider"
    init.init(
        target,
        "meter",
        vendor="Example Works",
        title="Meter readings",
        source="https://git.example.com/meter",
    )
    return target


def test_repository_layout(generated: Path) -> None:
    for rel in (
        "pyproject.toml",
        "Dockerfile",
        "Makefile",
        ".gitignore",
        "README.md",
        "src/meter_provider/provider.py",
        "src/meter_provider/__main__.py",
        "tests/test_conformance.py",
        ".github/workflows/provider.yml",
        "deploy/papaia-addon/papaia-app.yaml",
        "deploy/papaia-addon/docker-compose.yml",
        "deploy/papaia-addon/.env.example",
        "integration/flow/providers/meter.yaml",
    ):
        assert (generated / rel).is_file(), rel
    text = "\n".join(
        p.read_text("utf-8")
        for p in generated.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    )
    assert "@@" not in text
    manifest = json.loads((generated / "integration/flow/providers/meter.yaml").read_text())
    assert spec.manifest_errors(manifest) == []
    assert manifest["metadata"]["name"] == "meter"
    assert manifest["metadata"]["vendor"] == "Example Works"
    assert "papaia-flow-sdk==" in (generated / "pyproject.toml").read_text()
    docker = (generated / "Dockerfile").read_text()
    assert "--no-index" in docker and "USER 10001:10001" in docker


def test_generated_conformance_job_passes(generated: Path) -> None:
    """B-12: the template unchanged passes ``core`` (and ``pull``)."""
    env = {**os.environ, "PYTHONPATH": str(generated / "src")}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
        cwd=generated,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "4 passed" in done.stdout


def test_yaml_follows_the_repository_rules(generated: Path) -> None:
    config = YamlLintConfig(file=str(REPO / ".yamllint"))
    for rel in (
        ".github/workflows/provider.yml",
        "deploy/papaia-addon/papaia-app.yaml",
        "deploy/papaia-addon/docker-compose.yml",
    ):
        text = (generated / rel).read_text("utf-8")
        yaml.safe_load(text)
        problems = [p for p in linter.run(text, config) if p.level == "error"]
        assert problems == [], (rel, problems)
    app = yaml.safe_load((generated / "deploy/papaia-addon/papaia-app.yaml").read_text())
    (component,) = app["components"]
    assert component["image_var"] == "PROVIDER_METER_IMAGE"
    assert component["source"] == "https://git.example.com/meter"
    compose = yaml.safe_load((generated / "deploy/papaia-addon/docker-compose.yml").read_text())
    # A name of its own per provider (ADR 0231): the worker stands on the
    # networks of all of them.
    assert list(compose["services"]) == ["provider-meter"]
    service = compose["services"]["provider-meter"]
    assert service["read_only"] is True and service["cap_drop"] == ["ALL"]
    # The network belongs to papaia-flow (OP-108, ADR 0101).
    assert compose["networks"]["provider"] == {
        "name": "${PAPAIA_PROJECT:-papaia}-flow-p-meter",
        "external": True,
    }
    assert service["networks"] == ["provider"]
    env = service["environment"]
    assert env["FLOW_INGRESS_URL"] == "https://flow-ingress:8443"
    assert env["NO_PROXY"] == "flow-ingress"
    # The files the action enrol-provider writes, all below the one mount.
    files = ("CERT", "KEY", "WORKER_CA", "SERVICE_CA", "SIGNING_KEY")
    read = {v for k, v in env.items() if k.endswith(files)}
    assert read == {
        f"/run/flow/{name}"
        for name in (
            "provider.pem",
            "provider.key",
            "worker-ca.pem",
            "service-ca.pem",
            "signing.key",
        )
    }
    assert app["requires"] == {"addon_api": 4, "addons": ["papaia-flow"]}


@pytest.mark.skipif(shutil.which("hadolint") is None, reason="hadolint not installed")
def test_dockerfile_passes_hadolint(generated: Path) -> None:  # pragma: no cover
    subprocess.run(["hadolint", str(generated / "Dockerfile")], check=True)


def test_refusals(tmp_path: Path) -> None:
    with pytest.raises(init.InitError, match="name"):
        init.init(tmp_path / "a", "Bad-Name", vendor="v")
    with pytest.raises(init.InitError, match="vendor"):
        init.init(tmp_path / "b", "ok", vendor='say "hi"')
    with pytest.raises(init.InitError, match="license"):
        init.init(tmp_path / "c", "ok", vendor="v", license_id="my license; rm")
    with pytest.raises(init.InitError, match="source"):
        init.init(tmp_path / "d", "ok", vendor="v", source="http://plain")
    (tmp_path / "e").mkdir()
    (tmp_path / "e" / "x").write_text("")
    with pytest.raises(init.InitError, match="not empty"):
        init.init(tmp_path / "e", "ok", vendor="v")
    with pytest.raises(init.InitError, match="placeholder"):
        init.render("@@UNKNOWN@@", {})


def test_command_line(tmp_path: Path) -> None:
    out = io.StringIO()
    with redirect_stdout(out):
        assert init.main(["shop", "--vendor", "v", "--dir", str(tmp_path / "s")]) == 0
    assert "wrote 14 files" in out.getvalue()
    assert init.main(["Shop", "--vendor", "v", "--dir", str(tmp_path / "t")]) == 2


# -- runtime -----------------------------------------------------------------------


BASE = {
    "FLOW_PROVIDER_CERT": "/run/flow/provider.pem",
    "FLOW_PROVIDER_KEY": "/run/flow/provider.key",
    "FLOW_WORKER_CA": "/run/flow/worker-ca.pem",
}


def test_runtime_refuses_to_serve_without_mtls() -> None:
    with pytest.raises(SystemExit, match="mTLS"):
        runtime.Settings.from_env({})
    with pytest.raises(SystemExit, match="FLOW_SIGNING_KEY or FLOW_SIGNING_SECRET"):
        runtime.Settings.from_env({**BASE, "FLOW_INGRESS_URL": "https://i", "FLOW_SERVICE_CA": "c"})
    with pytest.raises(SystemExit, match="FLOW_SERVICE_CA"):
        runtime.Settings.from_env({**BASE, "FLOW_INGRESS_URL": "https://i"})
    settings = runtime.Settings.from_env({**BASE, "FLOW_INSTANCE": "m-1"})
    assert (settings.host, settings.port, settings.instance) == ("0.0.0.0", 8443, "m-1")  # noqa: S104
    assert settings.ingress_url is None and settings.buffer_dir is None
    provider = Provider("meter", vendor="v")
    assert runtime.flow_client(provider, settings) is None
    assert runtime.redeemer(provider, None, settings) is None
    with pytest.raises(ValueError, match="signing"):
        runtime.signing(settings)
    with pytest.raises(ValueError, match="flow-ingress"):
        runtime.flow_http(settings)
    config = runtime.server_config(provider.app(), settings)
    assert config.http is MTLSProtocol and config.lifespan == "off"


def test_runtime_flow_client_signs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = tmp_path / "signing.secret"
    secret.write_bytes(b"s" * 32 + b"\n")
    env = {
        **BASE,
        "FLOW_INGRESS_URL": "https://flow-ingress:8443",
        "FLOW_SERVICE_CA": str(tmp_path / "ca.pem"),
        "FLOW_SIGNING_SECRET": str(secret),
        "FLOW_BUFFER_DIR": str(tmp_path / "buf"),
    }
    seen: list[tuple[Path, Path, Path]] = []
    monkeypatch.setattr(runtime, "client_context", lambda c, k, ca: seen.append((c, k, ca)))
    settings = runtime.Settings.from_env(env)
    provider = Provider("meter", vendor="v")
    flow = runtime.flow_client(provider, settings)
    assert flow is not None and flow.provider == "meter"
    assert flow.manifest_digest == spec.manifest_digest(provider.manifest())
    assert seen == [(settings.cert, settings.key, tmp_path / "ca.pem")]
    assert isinstance(flow.http.auth, SigningAuth)
    assert settings.buffer_dir == tmp_path / "buf"


def test_runtime_signs_v1a_with_its_own_key_and_redeems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SE-91 (c): an own provider signs with its Ed25519 key; ``keygen`` makes it."""
    from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
    from cryptography.hazmat.primitives.asymmetric import ec  # noqa: PLC0415

    out = io.StringIO()
    with redirect_stdout(out):
        assert runtime.main(Provider("m", vendor="v"), ["keygen", str(tmp_path / "s.key")]) == 0
    assert oct((tmp_path / "s.key").stat().st_mode & 0o777) == "0o600"
    public = out.getvalue().strip()
    with pytest.raises(FileExistsError):
        runtime.keygen(tmp_path / "s.key")
    cert_key = tmp_path / "provider.key"
    cert_key.write_bytes(
        ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setattr(runtime, "client_context", lambda c, k, ca: None)
    env = {
        **BASE,
        "FLOW_PROVIDER_KEY": str(cert_key),
        "FLOW_INGRESS_URL": "https://flow-ingress:8443",
        "FLOW_SERVICE_CA": str(tmp_path / "ca.pem"),
        "FLOW_SIGNING_KEY": str(tmp_path / "s.key"),
    }
    settings = runtime.Settings.from_env(env)
    auth = runtime.signing(settings)
    assert auth.private_key is not None and auth.secret is None
    from papaia_flow_contract_core.signing import public_key_text  # noqa: PLC0415

    assert public_key_text(auth.private_key) == public
    provider = Provider("meter", vendor="v")
    flow = runtime.flow_client(provider, settings)
    redeem = runtime.redeemer(provider, flow, settings)
    assert redeem is not None and redeem.provider == "meter"
    (tmp_path / "bad.key").write_bytes(cert_key.read_bytes())
    bad = runtime.Settings.from_env({**env, "FLOW_SIGNING_KEY": str(tmp_path / "bad.key")})
    with pytest.raises(SystemExit, match="Ed25519"):
        runtime.signing(bad)
    with pytest.raises(SystemExit):
        runtime.main(provider, ["keygen"])


def test_runtime_prints_the_manifest() -> None:
    provider = Provider("meter", vendor="v")
    out = io.StringIO()
    with redirect_stdout(out):
        assert runtime.main(provider, ["manifest"]) == 0
    assert json.loads(out.getvalue()) == provider.manifest()


def test_an_action_reaches_flow_ingress_through_the_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0231: the runtime hands the client to the provider, so an action can
    upload an artifact without a runtime of its own."""
    provider = Provider("m", vendor="v")
    assert provider.flow is None
    client = object()
    monkeypatch.setattr(runtime, "flow_client", lambda _p, _s: client)
    monkeypatch.setattr(runtime, "redeemer", lambda *_: None)
    monkeypatch.setattr(runtime, "server_config", lambda *_: None)

    class Server:
        should_exit = False

        def __init__(self, _config: object) -> None: ...

        async def serve(self) -> None: ...

    monkeypatch.setattr("papaia_flow_sdk.runtime.uvicorn.Server", Server)
    stop = asyncio.Event()
    stop.set()
    asyncio.run(runtime.run(provider, runtime.Settings.from_env(BASE), stop))
    assert provider.flow is client
