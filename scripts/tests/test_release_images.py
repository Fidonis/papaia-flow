"""Image rules of the deliveries and of the release build (FLO-47, PLT-36, PLT-37).

Every image of a delivery is named with a fixed version tag and its digest,
runs without root, read only and without capabilities, and the image built
here is built for both platforms from pinned bases, scanned, listed and
signed. The cases below feed the rule check with broken deliveries; the last
block holds the tree itself to the rules.
"""

from __future__ import annotations

import datetime
import hashlib
import io
import json
import re
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import pytest
import release_images as ri
import yaml

ROOT = Path(__file__).resolve().parents[2]
DIGEST = "sha256:" + "a" * 64
OWN = "ghcr.io/fidonis/papaia-flow"
CONFIG = ri.load_config(ROOT)


def _workflow(name: str) -> dict[str, Any]:
    data = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _triggers(workflow: dict[str, Any]) -> set[str]:
    # YAML 1.1 reads the key `on` as the boolean True.
    on = workflow["on"] if "on" in workflow else workflow[True]  # type: ignore[index]
    return set(on)


def _runs(job: dict[str, Any]) -> str:
    return "\n".join(str(step["run"]) for step in job.get("steps", []) if "run" in step)


# --- image references --------------------------------------------------------


@pytest.mark.parametrize(
    "ref",
    [
        f"{OWN}:0.1.0@{DIGEST}",
        f"postgres:18.3@{DIGEST}",
        f"prom/prometheus:v3.16.0@{DIGEST}",
        f"alpine/socat:1.8.0.3@{DIGEST}",
        f"python:3.12.13-slim@{DIGEST}",
        f"127.0.0.1:57500/unpublished/papaia-flow:0.1.0@{DIGEST}",
    ],
)
def test_a_version_tag_with_a_digest_is_accepted(ref: str) -> None:
    assert ri.pin_problems(ref) == []


@pytest.mark.parametrize(
    ("ref", "word"),
    [
        (f"{OWN}:0.1.0", "digest"),
        (f"{OWN}@{DIGEST}", "tag"),
        (OWN, "tag"),
        (f"{OWN}:latest@{DIGEST}", "latest"),
        (f"{OWN}:dev@{DIGEST}", "dev"),
        (f"{OWN}:0.1.0-dev@{DIGEST}", "dev"),
        (f"{OWN}:main@{DIGEST}", "branch"),
        (f"{OWN}:feat-images@{DIGEST}", "version"),
        (f"{OWN}:18@{DIGEST}", "version"),
        (f"{OWN}:0.1.0@sha256:abc", "digest"),
        (f"{OWN}:0.1.0@sha512:{'a' * 64}", "digest"),
        (f"{OWN.upper()}:0.1.0@{DIGEST}", "name"),
    ],
)
def test_other_references_are_refused(ref: str, word: str) -> None:
    problems = ri.pin_problems(ref)
    assert problems, ref
    assert word in " ".join(problems)


# --- compose files -----------------------------------------------------------

SERVICE = {
    "image": f"${{PAPAIA_FLOW_IMAGE:-{OWN}:0.1.0@{DIGEST}}}",
    "read_only": True,
    "cap_drop": ["ALL"],
    "security_opt": ["no-new-privileges:true"],
}


def _delivery(
    tmp_path: Path, services: dict[str, Any], *, env: str | None = None, version: str = "0.1.0"
) -> Path:
    bundle = tmp_path / "deploy" / "papaia-addon"
    bundle.mkdir(parents=True, exist_ok=True)
    compose = bundle / "docker-compose.yml"
    compose.write_text(yaml.safe_dump({"services": services}), encoding="utf-8")
    manifest = {
        "version": version,
        "components": [
            {"id": "papaia-flow", "image_var": "PAPAIA_FLOW_IMAGE", "version": version},
            {"id": "postgres", "image_var": "PAPAIA_FLOW_POSTGRES_IMAGE", "version": "18.3"},
        ],
    }
    (bundle / "papaia-app.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    if env is None:
        env = (
            f"PAPAIA_FLOW_IMAGE={OWN}:0.1.0@{DIGEST}\n"
            f"PAPAIA_FLOW_POSTGRES_IMAGE=postgres:18.3@{DIGEST}\n"
        )
    (bundle / ".env.example").write_text(env, encoding="utf-8")
    return compose


def _config(*deviations: tuple[str, ...]) -> ri.Config:
    """Deviations as (service, rule) or (service, "capabilities", name, ...)."""
    return ri.Config(
        platforms=("linux/amd64", "linux/arm64"),
        images=(
            ri.OwnImage(
                OWN, "PAPAIA_FLOW_IMAGE", "deploy/images/flow/Dockerfile", "services", True
            ),
        ),
        deviations=tuple(
            ri.Deviation(
                "deploy/papaia-addon/docker-compose.yml", service, rule, "needed", tuple(caps)
            )
            for service, rule, *caps in deviations
        ),
    )


def _problems(tmp_path: Path, services: dict[str, Any], *deviations: tuple[str, ...]) -> str:
    compose = _delivery(tmp_path, services)
    return "\n".join(ri.compose_problems(tmp_path, compose, _config(*deviations)))


def test_a_hardened_pinned_service_passes(tmp_path: Path) -> None:
    assert _problems(tmp_path, {"flow-api": SERVICE}) == ""


@pytest.mark.parametrize(
    ("change", "word"),
    [
        ({"image": f"${{PAPAIA_FLOW_IMAGE:-{OWN}:0.1.0}}"}, "digest"),
        ({"image": f"${{PAPAIA_FLOW_IMAGE:-{OWN}:latest@{DIGEST}}}"}, "latest"),
        ({"image": "${PAPAIA_FLOW_IMAGE}"}, "default"),
        ({"image": f"${{PAPAIA_FLOW_IMAGE:-{OWN}:0.2.0@{DIGEST}}}"}, "0.1.0"),
        ({"image": f"${{OTHER_IMAGE:-{OWN}:0.1.0@{DIGEST}}}"}, "PAPAIA_FLOW_IMAGE"),
        ({"build": {"context": "."}}, "build"),
        ({"read_only": False}, "read_only"),
        ({"cap_drop": ["NET_RAW"]}, "cap_drop"),
        ({"security_opt": []}, "no-new-privileges"),
        ({"privileged": True}, "privileged"),
        ({"user": "0:0"}, "root"),
        ({"user": "root"}, "root"),
        ({"user": "00"}, "root"),
        ({"user": "0000:1"}, "root"),
        ({"user": "00:00"}, "root"),
        ({"user": 0}, "root"),
        ({"user": "+0"}, "numeric"),
        ({"user": "0x0"}, "numeric"),
        ({"user": " 0"}, "numeric"),
        ({"user": "10001:flow"}, "numeric"),
        ({"pid": "host"}, "host"),
        ({"ipc": "host"}, "host"),
        ({"network_mode": "host"}, "host"),
        ({"userns_mode": "host"}, "host"),
        ({"security_opt": ["no-new-privileges:true", "seccomp:unconfined"]}, "unconfined"),
        ({"security_opt": ["no-new-privileges:true", "apparmor=unconfined"]}, "unconfined"),
        ({"security_opt": ["no-new-privileges:true", "label:disable"]}, "label"),
        ({"devices": ["/dev/kmsg:/dev/kmsg"]}, "devices"),
        ({"volumes": ["/var/run/docker.sock:/var/run/docker.sock:ro"]}, "socket"),
        (
            {"volumes": [{"type": "bind", "source": "/run/docker.sock", "target": "/d.sock"}]},
            "socket",
        ),
        ({"network_mode": "container:other"}, "namespace"),
        ({"network_mode": "service:flow-db"}, "namespace"),
        ({"pid": "container:other"}, "namespace"),
        ({"pid": "service:flow-db"}, "namespace"),
        ({"ipc": "container:other"}, "namespace"),
        ({"ipc": "service:flow-db"}, "namespace"),
        ({"ipc": "Service:flow-db"}, "namespace"),
        ({"volumes": ["/:/host:ro"]}, "host directory"),
        ({"volumes": ["/run:/host-run:ro"]}, "host directory"),
        ({"volumes": ["/var/run:/host-run:ro"]}, "host directory"),
        ({"volumes": ["/var/run/:/host-run"]}, "host directory"),
        ({"volumes": ["/var/../run:/host-run"]}, "host directory"),
        ({"volumes": ["/run/containerd:/c:ro"]}, "host directory"),
        ({"volumes": ["/var:/host-var:ro"]}, "host directory"),
        ({"volumes": ["${FLOW_HOST_DIR:-/run}:/host-run:ro"]}, "host directory"),
        ({"volumes": ["${FLOW_SOCKET:-/var/run/docker.sock}:/d.sock"]}, "socket"),
        (
            {"volumes": [{"type": "bind", "source": "/", "target": "/host", "read_only": True}]},
            "host directory",
        ),
        (
            {"volumes": [{"type": "bind", "source": "/var/run", "target": "/host-run"}]},
            "host directory",
        ),
        (
            {"security_opt": ["no-new-privileges:true", "no-new-privileges:false"]},
            "contradicts",
        ),
        (
            {"security_opt": ["no-new-privileges=false", "no-new-privileges:true"]},
            "contradicts",
        ),
        ({"group_add": ["0"]}, "group_add"),
        ({"group_add": ["docker"]}, "group_add"),
        ({"sysctls": {"net.ipv4.ip_forward": 1}}, "sysctls"),
        ({"sysctls": ["kernel.msgmax=65536"]}, "sysctls"),
        ({"user": "flow"}, "numeric"),
        ({"cap_add": ["CHOWN"]}, "capabilities"),
    ],
)
def test_a_broken_service_is_reported(tmp_path: Path, change: dict[str, Any], word: str) -> None:
    found = _problems(tmp_path, {"flow-api": {**SERVICE, **change}})
    assert "flow-api" in found
    assert word in found


@pytest.mark.parametrize(
    "change",
    [
        {"network_mode": "none"},
        {"volumes": ["flow-pki:/run/flow:ro"]},
        {"volumes": ["./integration/papaia-flow/postgres:/etc/papaia-flow/postgres:ro"]},
        {"volumes": ["${PAPAIA_PKI_DIR:-./pki}/papaia-flow/flow-api:/etc/papaia-flow/tls:ro"]},
        {"volumes": [{"type": "volume", "source": "flow-pki", "target": "/run/flow"}]},
        {"volumes": [{"type": "tmpfs", "target": "/run"}]},
        {"volumes": ["/srv/papaia/flow:/var/lib/flow"]},
    ],
)
def test_settings_inside_the_confinement_pass(tmp_path: Path, change: dict[str, Any]) -> None:
    assert _problems(tmp_path, {"flow-api": {**SERVICE, **change}}) == ""


def test_a_foreign_image_without_a_user_counts_as_root(tmp_path: Path) -> None:
    database = {**SERVICE, "image": f"${{PAPAIA_FLOW_POSTGRES_IMAGE:-postgres:18.3@{DIGEST}}}"}
    assert "root" in _problems(tmp_path, {"flow-db": database})
    assert _problems(tmp_path, {"flow-db": database}, ("flow-db", "root")) == ""
    assert _problems(tmp_path, {"flow-db": {**database, "user": "999:999"}}) == ""


def test_a_component_version_must_match_the_tag(tmp_path: Path) -> None:
    database = {
        **SERVICE,
        "user": "999",
        "image": f"${{PAPAIA_FLOW_POSTGRES_IMAGE:-postgres:17.9@{DIGEST}}}",
    }
    assert "18.3" in _problems(tmp_path, {"flow-db": database})


def test_a_capability_deviation_names_exactly_the_added_capabilities(tmp_path: Path) -> None:
    service = {**SERVICE, "cap_add": ["CHOWN", "FOWNER"]}
    listed = ("flow-api", "capabilities", "FOWNER", "CHOWN")
    assert _problems(tmp_path, {"flow-api": service}, listed) == ""
    more = {**service, "cap_add": ["CHOWN", "FOWNER", "SYS_ADMIN"]}
    found = _problems(tmp_path, {"flow-api": more}, listed)
    assert "SYS_ADMIN" in found
    assert "flow-api" in found
    fewer = _problems(tmp_path, {"flow-api": {**service, "cap_add": ["CHOWN"]}}, listed)
    assert "FOWNER" in fewer
    assert "capabilities" in _problems(
        tmp_path, {"flow-api": service}, ("flow-api", "capabilities")
    )


@pytest.mark.parametrize(
    ("old", "new", "word"),
    [
        ('capabilities = ["CHOWN", "DAC_OVERRIDE", "FOWNER"]\n', "", "capabilities"),
        ('"DAC_OVERRIDE", "FOWNER"]', '"DAC_OVERRIDE", "fowner"]', "capabilities"),
        ('"DAC_OVERRIDE", "FOWNER"]', '"DAC_OVERRIDE", 7]', "capabilities"),
        ('"DAC_OVERRIDE", "FOWNER"]', '"DAC_OVERRIDE", "CHOWN"]', "capabilities"),
        (
            'rule = "root"\nreason = "one-shot',
            'rule = "root"\ncapabilities = ["CHOWN"]\nreason = "one-shot',
            "capabilities",
        ),
    ],
)
def test_the_capability_list_of_a_deviation_is_validated(
    tmp_path: Path, old: str, new: str, word: str
) -> None:
    _delivery(tmp_path, {"flow-api": SERVICE})
    _dockerfile(tmp_path, DOCKERFILE)
    text = (ROOT / ri.CONFIG_PATH).read_text(encoding="utf-8")
    assert old in text
    target = tmp_path / "deploy" / "images" / "images.toml"
    target.write_text(text.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(ri.ImageError, match=word):
        ri.load_config(tmp_path)


def test_a_deviation_without_a_service_is_stale(tmp_path: Path) -> None:
    found = _problems(tmp_path, {"flow-api": SERVICE}, ("flow-api", "capabilities"))
    assert "stale" in found


def test_the_example_environment_names_the_same_pins(tmp_path: Path) -> None:
    compose = _delivery(tmp_path, {"flow-api": SERVICE}, env=f"PAPAIA_FLOW_IMAGE={OWN}:0.1.0\n")
    found = "\n".join(ri.compose_problems(tmp_path, compose, _config()))
    assert ".env.example" in found
    compose = _delivery(tmp_path, {"flow-api": SERVICE}, env="OTHER=1\n")
    assert ".env.example" in "\n".join(ri.compose_problems(tmp_path, compose, _config()))


# --- Dockerfile --------------------------------------------------------------

DOCKERFILE = f"""\
FROM ghcr.io/astral-sh/uv:0.11.28@{DIGEST} AS uv
FROM python:3.12.13-slim@{DIGEST} AS build
COPY --from=uv /uv /usr/local/bin/uv
FROM python:3.12.13-slim@{DIGEST} AS services
ARG VERSION=0.0.0
LABEL org.opencontainers.image.version="${{VERSION}}"
COPY --from=build /opt/flow /opt/flow
USER 10001:10001
"""


def _dockerfile(tmp_path: Path, text: str) -> str:
    path = tmp_path / "deploy" / "images" / "flow" / "Dockerfile"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return "\n".join(ri.dockerfile_problems(tmp_path, _config().images[0]))


def test_a_pinned_dockerfile_passes(tmp_path: Path) -> None:
    assert _dockerfile(tmp_path, DOCKERFILE) == ""


@pytest.mark.parametrize(
    ("old", "new", "word"),
    [
        (f"python:3.12.13-slim@{DIGEST} AS build", "python:3.12.13-slim AS build", "digest"),
        (f"uv:0.11.28@{DIGEST}", f"uv:latest@{DIGEST}", "latest"),
        ("--from=uv", "--from=ghcr.io/astral-sh/uv:0.11.28", "digest"),
        ("USER 10001:10001", "USER root", "USER"),
        ("USER 10001:10001", "USER 0", "USER"),
        ("USER 10001:10001", "USER 00", "USER"),
        ("USER 10001:10001", "USER 000:10001", "USER"),
        ("USER 10001:10001", "USER +0", "USER"),
        ("USER 10001:10001", "", "USER"),
        ("AS services", "AS runtime", "services"),
        ('LABEL org.opencontainers.image.version="${VERSION}"', "", "version"),
    ],
)
def test_a_broken_dockerfile_is_reported(tmp_path: Path, old: str, new: str, word: str) -> None:
    assert old in DOCKERFILE
    assert word in _dockerfile(tmp_path, DOCKERFILE.replace(old, new))


# --- configuration, build and pin --------------------------------------------


def test_unknown_fields_of_the_configuration_are_refused(tmp_path: Path) -> None:
    _delivery(tmp_path, {"flow-api": SERVICE})
    _dockerfile(tmp_path, DOCKERFILE)
    target = tmp_path / "deploy" / "images"
    text = (ROOT / ri.CONFIG_PATH).read_text(encoding="utf-8")
    (target / "images.toml").write_text(text + '\n[extra]\nkey = "value"\n', encoding="utf-8")
    with pytest.raises(ri.ImageError, match="extra"):
        ri.load_config(tmp_path)
    (target / "images.toml").write_text(
        text.replace('rule = "root"', 'rule = "anything"'), encoding="utf-8"
    )
    with pytest.raises(ri.ImageError, match="rule"):
        ri.load_config(tmp_path)


def test_edition_deviations_drop_out_of_a_core_tree_only(tmp_path: Path) -> None:
    # ADR 0109: make core-isolated checks the core from a tree without editions/.
    _delivery(tmp_path, {"flow-api": SERVICE})
    _dockerfile(tmp_path, DOCKERFILE)
    text = (ROOT / ri.CONFIG_PATH).read_text(encoding="utf-8")
    (tmp_path / "deploy" / "images" / "images.toml").write_text(text, encoding="utf-8")
    core = ri.load_config(tmp_path)
    assert core.deviations
    assert not [d for d in core.deviations if d.compose.startswith("editions/")]
    (tmp_path / "editions").mkdir()
    with pytest.raises(ri.ImageError, match="editions/standalone/docker-compose.yml"):
        ri.load_config(tmp_path)


def test_the_build_names_everything_that_shapes_the_bytes(tmp_path: Path) -> None:
    image = CONFIG.images[0]
    command = ri.build_command(
        ROOT, CONFIG, image, version="0.1.0", metadata=tmp_path / "m.json", dest=tmp_path / "i.tar"
    )
    joined = " ".join(command)
    assert command[:3] == ["docker", "buildx", "build"]
    assert "--platform linux/amd64,linux/arm64" in joined
    assert "--target services" in joined
    assert "--build-arg VERSION=0.1.0" in joined
    assert "--build-arg SOURCE_DATE_EPOCH=0" in joined
    assert "--provenance=false" in command
    assert "rewrite-timestamp=true" in joined
    assert "type=oci" in joined
    assert "push=true" not in joined
    pushed = ri.build_command(
        ROOT, CONFIG, image, version="0.1.0", metadata=tmp_path / "m.json", push="registry.test/x"
    )
    assert "name=registry.test/x/papaia-flow:0.1.0" in " ".join(pushed)
    assert "push=true" in " ".join(pushed)


@pytest.mark.parametrize("prefix", ["", "Registry.test", "registry.test/x y", "-o=/tmp", "a/../b"])
def test_a_push_prefix_is_validated(tmp_path: Path, prefix: str) -> None:
    with pytest.raises(ri.ImageError):
        ri.build_command(
            ROOT, CONFIG, CONFIG.images[0], version="0.1.0", metadata=tmp_path / "m", push=prefix
        )


def test_the_built_image_is_named_with_version_and_digest(tmp_path: Path) -> None:
    image = CONFIG.images[0]
    (tmp_path / f"{image.short}.build.json").write_text(
        json.dumps({"containerimage.digest": DIGEST}), encoding="utf-8"
    )
    assert ri.built_ref(ROOT, image, tmp_path) == (
        f"{image.name}:{ri.release_version(ROOT)}@{DIGEST}"
    )
    with pytest.raises(ri.ImageError):
        ri.built_ref(ROOT, image, tmp_path / "missing")


def test_the_built_digest_is_read_from_the_build_record(tmp_path: Path) -> None:
    record = tmp_path / "m.json"
    record.write_text(json.dumps({"containerimage.digest": DIGEST}), encoding="utf-8")
    assert ri.read_digest(record) == DIGEST
    record.write_text(json.dumps({"containerimage.digest": "sha256:short"}), encoding="utf-8")
    with pytest.raises(ri.ImageError):
        ri.read_digest(record)


class _Builder:
    """Stands in for buildx: records each command and writes the build record."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, digests: list[str]) -> None:
        self.commands: list[list[str]] = []
        self.digests = list(digests)
        monkeypatch.setattr(subprocess, "run", self.run)
        monkeypatch.setattr(ri, "unpack", lambda *args, **kwargs: {})

    def run(self, command: list[str], **kwargs: Any) -> Any:
        self.commands.append(command)
        record = Path(command[command.index("--metadata-file") + 1])
        record.write_text(
            json.dumps({"containerimage.digest": self.digests.pop(0)}), encoding="utf-8"
        )
        return subprocess.CompletedProcess(command, 0)

    @property
    def pushes(self) -> list[int]:
        return [i for i, c in enumerate(self.commands) if "push=true" in " ".join(c)]


def test_nothing_is_pushed_before_the_build_gave_the_pinned_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    image = CONFIG.images[0]
    pinned = ri.pinned_digest(ROOT, CONFIG, image)
    other = "sha256:" + "b" * 64
    assert other != pinned

    # Another digest: the archive build is the only command, nothing reaches a registry.
    builder = _Builder(monkeypatch, [other, pinned])
    with pytest.raises(ri.ImageError, match="nothing was pushed"):
        ri.publish(ROOT, CONFIG, image, out=tmp_path, push="registry.test/x", no_cache=False)
    assert len(builder.commands) == 1
    assert builder.pushes == []
    assert "type=oci" in " ".join(builder.commands[0])

    # The pinned digest: first the archive build, then the push, in that order.
    builder = _Builder(monkeypatch, [pinned, pinned])
    assert (
        ri.publish(ROOT, CONFIG, image, out=tmp_path, push="registry.test/x", no_cache=False)
        == pinned
    )
    assert builder.pushes == [1]
    assert "type=oci" in " ".join(builder.commands[0])

    # The registry build is compared as well; a difference fails the release.
    builder = _Builder(monkeypatch, [pinned, other])
    with pytest.raises(ri.ImageError, match="must not be signed"):
        ri.publish(ROOT, CONFIG, image, out=tmp_path, push="registry.test/x", no_cache=False)
    assert builder.pushes == [1]


def test_the_command_line_pushes_through_the_checked_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    builder = _Builder(monkeypatch, ["sha256:" + "b" * 64])
    # Without --verify-pin as well: a push is never issued unchecked.
    assert ri.main(["build", "--out", str(tmp_path), "--push", "registry.test/x"]) == 2  # noqa: PLR2004
    assert builder.pushes == []
    assert "nothing was pushed" in capsys.readouterr().err


# The files the build, the pin and the version are read from: a copy of the
# tree's own deliveries, so the stale pin below never touches the checkout.
_PIN_TREE = (
    "deploy/images/images.toml",
    "deploy/images/flow/Dockerfile",
    "deploy/papaia-addon/docker-compose.yml",
    "deploy/papaia-addon/.env.example",
    "deploy/papaia-addon/papaia-app.yaml",
    "editions/standalone/docker-compose.yml",
    "editions/standalone/.env.example",
    "packages/flow-services/pyproject.toml",
)


def _pin_tree(tmp_path: Path) -> Path:
    root = tmp_path / "tree"
    for rel in _PIN_TREE:
        if (ROOT / rel).is_file():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes((ROOT / rel).read_bytes())
    return root


def test_a_stale_pin_fails_with_the_command_to_repin_and_passes_after_image_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """FLO-47: a release branch build fails on a stale pin and names how to re-pin."""
    root = _pin_tree(tmp_path)
    monkeypatch.setattr(ri, "REPO_ROOT", root)
    out = tmp_path / "out"
    image = ri.load_config(root).images[0]
    stale = ri.pinned_digest(root, ri.load_config(root), image)
    fresh = "sha256:" + "c" * 64
    assert fresh != stale

    # The tree changed since the last pin: the build gives another digest.
    _Builder(monkeypatch, [fresh])
    assert ri.main(["build", "--out", str(out), "--verify-pin"]) == 2  # noqa: PLR2004
    err = capsys.readouterr().err
    assert f"built {fresh}" in err
    assert f"pin {stale}" in err
    assert "make image-build image-pin" in err
    assert f"release_images.py pin --digest {fresh}" in err

    # `make image-pin`: the digest of the build record goes into the deliveries.
    record = json.loads((out / f"{image.short}.build.json").read_text(encoding="utf-8"))
    assert ri.main(["pin", "--digest", record["containerimage.digest"]]) == 0
    assert ri.check(root) == []
    assert ri.pinned_digest(root, ri.load_config(root), image) == fresh

    # The same tree builds the same digest again: the job passes.
    _Builder(monkeypatch, [fresh])
    assert ri.main(["build", "--out", str(out), "--verify-pin"]) == 0
    assert f"{OWN}:{ri.release_version(root)}@{fresh}" in capsys.readouterr().out


def test_a_refused_push_names_the_command_to_repin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    image = CONFIG.images[0]
    other = "sha256:" + "b" * 64
    _Builder(monkeypatch, [other])
    with pytest.raises(ri.ImageError, match="make image-build image-pin"):
        ri.publish(ROOT, CONFIG, image, out=tmp_path, push="registry.test/x", no_cache=False)


def test_an_invalid_prefix_stops_before_any_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    builder = _Builder(monkeypatch, [])
    with pytest.raises(ri.ImageError):
        ri.publish(ROOT, CONFIG, CONFIG.images[0], out=tmp_path, push="-o=/tmp", no_cache=False)
    assert builder.commands == []


def test_the_reference_to_sign_is_built_from_a_checked_prefix() -> None:
    image = CONFIG.images[0]
    pinned = ri.pinned_digest(ROOT, CONFIG, image)
    assert ri.sign_ref(ROOT, CONFIG, image, "registry.test/x") == (
        f"registry.test/x/papaia-flow@{pinned}"
    )
    assert ri.sign_ref(ROOT, CONFIG, image, "127.0.0.1:57500/unpublished") == (
        f"127.0.0.1:57500/unpublished/papaia-flow@{pinned}"
    )


@pytest.mark.parametrize(
    "prefix",
    [
        "",
        "Registry.test",
        "registry.test/x y",
        "-o=/tmp",
        "a/../b",
        "registry.test/x;id",
        "registry.test/$(id)",
        "registry.test/`id`",
        'registry.test/x" --key other "',
        "registry.test/x\nother",
        "registry.test/" + "a" * 200,
    ],
)
def test_a_prefix_that_is_no_registry_path_is_never_signed(prefix: str) -> None:
    with pytest.raises(ri.ImageError, match="registry prefix"):
        ri.sign_ref(ROOT, CONFIG, CONFIG.images[0], prefix)


def test_the_command_line_prints_the_reference_to_sign(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pinned = ri.pinned_digest(ROOT, CONFIG, CONFIG.images[0])
    # The prefix is read from the environment, so no shell line ever carries it.
    monkeypatch.setenv("IMAGE_PUSH_PREFIX", "registry.test/x")
    assert ri.main(["sign-ref"]) == 0
    assert capsys.readouterr().out.strip() == f"registry.test/x/papaia-flow@{pinned}"
    monkeypatch.setenv("IMAGE_PUSH_PREFIX", "registry.test/$(id)")
    assert ri.main(["sign-ref"]) == 2  # noqa: PLR2004
    refused = capsys.readouterr()
    assert refused.out == ""
    assert "registry prefix" in refused.err
    monkeypatch.delenv("IMAGE_PUSH_PREFIX")
    assert ri.main(["sign-ref"]) == 2  # noqa: PLR2004
    assert capsys.readouterr().out == ""


def test_the_scan_list_names_the_images_not_built_here(tmp_path: Path) -> None:
    foreign = ri.foreign_refs(ROOT, CONFIG)
    assert foreign
    assert len(foreign) == len(ri.delivery_refs(ROOT)) - 1
    assert not [ref for ref in foreign if ri.split_ref(ref)[0] == OWN]
    # A delivery without any other image is a broken list, not an empty scan.
    _delivery(tmp_path, {"flow-api": SERVICE})
    with pytest.raises(ri.ImageError, match="no image"):
        ri.foreign_refs(tmp_path, _config())


def _archive(tmp_path: Path, extra: str | None = None) -> Path:
    blobs: dict[str, bytes] = {}

    def add(data: Any) -> str:
        raw = json.dumps(data).encode()
        digest = hashlib.sha256(raw).hexdigest()
        blobs[digest] = raw
        return f"sha256:{digest}"

    images = [
        {"digest": add({"arch": arch}), "platform": {"os": "linux", "architecture": arch}}
        for arch in ("amd64", "arm64")
    ]
    top = {"manifests": [{"digest": add({"manifests": images})}]}
    files = {f"blobs/sha256/{digest}": raw for digest, raw in blobs.items()}
    files |= {"index.json": json.dumps(top).encode(), "oci-layout": b"{}"}
    if extra:
        files[extra] = b"x"
    path = tmp_path / "image.oci.tar"
    with tarfile.open(path, "w") as tar:
        for name, raw in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
    return path


def test_the_archive_gives_one_layout_per_platform(tmp_path: Path) -> None:
    layouts = ri.unpack(_archive(tmp_path), tmp_path / "out", "papaia-flow")
    assert set(layouts) == {"amd64", "arm64"}
    for arch, layout in layouts.items():
        assert layout.name == f"papaia-flow.{arch}"
        (entry,) = json.loads((layout / "index.json").read_text())["manifests"]
        assert entry["platform"]["architecture"] == arch
        blob = layout / "blobs" / "sha256" / entry["digest"].removeprefix("sha256:")
        assert json.loads(blob.read_text()) == {"arch": arch}


@pytest.mark.parametrize("name", ["../escape", "blobs/sha256/../../x", "etc/passwd"])
def test_an_archive_with_other_entries_is_refused(tmp_path: Path, name: str) -> None:
    with pytest.raises(ri.ImageError, match="unexpected entry"):
        ri.unpack(_archive(tmp_path, extra=name), tmp_path / "out", "papaia-flow")


def test_pin_writes_the_digest_into_compose_and_example(tmp_path: Path) -> None:
    other = "sha256:" + "b" * 64
    services = {"flow-api": SERVICE, "flow-worker": {**SERVICE, "user": "10001"}}
    compose = _delivery(tmp_path, services)
    changed = ri.pin(tmp_path, _config(), _config().images[0], "0.1.0", other)
    assert {path.name for path in changed} == {"docker-compose.yml", ".env.example"}
    assert compose.read_text(encoding="utf-8").count(f"{OWN}:0.1.0@{other}") == 2
    assert DIGEST not in (compose.parent / ".env.example").read_text(encoding="utf-8").split()[0]
    assert ri.compose_problems(tmp_path, compose, _config()) == []
    assert ri.pinned_digest(tmp_path, _config(), _config().images[0]) == other
    with pytest.raises(ri.ImageError):
        ri.pin(tmp_path, _config(), _config().images[0], "0.1.0", "sha256:nope")


# --- the tree ----------------------------------------------------------------


def test_the_deliveries_follow_the_image_rules() -> None:
    assert ri.check(ROOT) == []


def test_the_addon_compose_is_a_checked_delivery() -> None:
    names = {path.relative_to(ROOT).as_posix() for path in ri.delivery_files(ROOT)}
    assert "deploy/papaia-addon/docker-compose.yml" in names
    refs = ri.delivery_refs(ROOT)
    assert len(refs) >= 4  # noqa: PLR2004 - Flow, PostgreSQL, the link, Prometheus
    assert all("@sha256:" in ref for ref in refs)


def test_the_release_version_is_one_version() -> None:
    version = ri.release_version(ROOT)
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    services = (ROOT / "packages" / "flow-services" / "pyproject.toml").read_text()
    assert f'version = "{version}"' in services


def test_every_root_or_capability_deviation_has_a_reason() -> None:
    expected = {
        ("flow-db", "root", ()),
        ("flow-db", "capabilities", ("CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID")),
        ("flow-pki-init", "root", ()),
        ("flow-pki-init", "capabilities", ("CHOWN", "DAC_OVERRIDE", "FOWNER")),
    }
    if (ROOT / "editions").exists():  # not in the core tree (ADR 0109)
        expected |= {
            # Backup archive of the standalone delivery: one-shot, no network.
            ("flow-backup-pack", "root", ()),
            ("flow-backup-pack", "capabilities", ("CHOWN", "DAC_OVERRIDE")),
            ("flow-backup-unpack", "root", ()),
            ("flow-backup-unpack", "capabilities", ("CHOWN", "DAC_OVERRIDE", "FOWNER")),
            # Standalone: the one-shot that puts the operator's certificate in force.
            ("flow-edge-cert", "root", ()),
            ("flow-edge-cert", "capabilities", ("CHOWN", "DAC_OVERRIDE", "FOWNER")),
        }
    assert {(d.service, d.rule, d.capabilities) for d in CONFIG.deviations} == expected
    assert all(len(d.reason) > 20 for d in CONFIG.deviations)  # noqa: PLR2004


def test_lint_runs_the_image_rule() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    lint = re.search(r"^lint:(.*)$", makefile, re.M)
    assert lint is not None
    assert "check-images" in lint[1]
    for target in ("image-build", "image-sbom", "image-scan", "image-sign", "deps-scan"):
        assert re.search(rf"^{target}:", makefile, re.M), target
    for tool in ("TRIVY_IMAGE", "COSIGN_IMAGE"):
        value = re.search(rf"^{tool} \?= (\S+)$", makefile, re.M)
        assert value is not None, tool
        assert ri.pin_problems(value[1]) == []
    assert "cyclonedx" in makefile


def test_the_scanner_writes_the_complete_report_and_the_gate_decides() -> None:
    """Every severity, fixed and not fixed, reaches the gate (scripts/scan_gate.py)."""
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    report = re.search(r"^TRIVY_REPORT := (.*)$", makefile, re.M)
    assert report is not None
    assert "--format json" in report[1]
    assert "--list-all-pkgs" in report[1]
    trivy_lines = [line for line in makefile.splitlines() if "TRIVY" in line]
    for dropped in ("--severity", "--ignore-unfixed", "--ignorefile", "--exit-code"):
        assert not [line for line in trivy_lines if dropped in line], dropped
    for target in ("image-scan", "deps-scan"):
        recipe = _recipe(target)
        assert "$(TRIVY_REPORT)" in recipe, target
        assert "$(GATE) --out" in recipe, target


def _recipe(target: str) -> str:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    found = re.search(rf"^{target}:.*\n((?:\t.*\n)+)", makefile, re.M)
    assert found is not None, target
    return found[1]


def test_the_scan_covers_both_platforms_and_fails_closed() -> None:
    recipe = _recipe("image-scan")
    # The list comes from the configuration and its failure stops the target.
    assert "refs --foreign" in recipe
    assert re.search(r"refs --foreign\)\" \|\| exit 1", recipe)
    assert re.search(r'test -n "\$\$refs" \|\|', recipe)
    assert "ghcr.io/fidonis" not in recipe
    assert "grep" not in recipe
    # Each pinned image is scanned for each delivered platform.
    assert re.search(r'image --platform "linux/\$\$arch" "\$\$ref"', recipe)
    assert recipe.count("for arch in amd64 arm64") == 2  # noqa: PLR2004


def test_the_push_target_uses_the_checked_path_only() -> None:
    recipe = _recipe("image-push")
    assert "build --out $(IMAGE_OUT) --push" in recipe
    assert "docker push" not in (ROOT / "Makefile").read_text(encoding="utf-8")


CALLER = '--user "$$(id -u):$$(id -g)"'


def test_the_scanner_runs_as_the_calling_user_without_capabilities() -> None:
    """Root without capabilities cannot write a cache or an output directory
    that belongs to the calling user (a hosted Linux runner); the caller can."""
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    found = re.search(r"^TRIVY := ((?:.*\\\n)*.*)$", makefile, re.M)
    assert found is not None
    trivy = found[1]
    # Fixed in the call itself, not left to DOCKER_RUN_OPTS.
    assert CALLER in trivy
    assert "--cap-drop ALL" in trivy
    assert "--security-opt no-new-privileges:true" in trivy
    assert trivy.index(CALLER) < trivy.index("$(TRIVY_IMAGE)")
    for target in ("image-sbom", "image-scan", "deps-scan"):
        recipe = _recipe(target)
        assert "$(TRIVY) " in recipe, target
        assert "docker run" not in recipe, target


def test_signing_runs_as_the_calling_user_without_capabilities() -> None:
    """The registry sign-in is a file of the calling user (mode 0600); the
    signing container reads it as that user."""
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    found = re.search(r"^COSIGN := ((?:.*\\\n)*.*)$", makefile, re.M)
    assert found is not None
    cosign = found[1]
    assert CALLER in cosign
    assert "--cap-drop ALL" in cosign
    assert "--security-opt no-new-privileges:true" in cosign
    assert cosign.index(CALLER) < cosign.index("$(COSIGN_IMAGE)")
    # A home the calling user can write, whatever uid that is.
    assert "-e HOME=" in cosign
    recipe = _recipe("image-sign")
    assert "docker run" not in recipe
    assert recipe.count("$(COSIGN) ") == 2  # noqa: PLR2004


def test_no_recipe_puts_the_registry_prefix_into_a_shell_line() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    recipes = "\n".join(line for line in makefile.splitlines() if line.startswith("\t"))
    assert "$(IMAGE_PUSH_PREFIX)" not in recipes
    sign = _recipe("image-sign")
    # The reference comes checked from the script; a refused prefix stops the target.
    assert re.search(r'ref="\$\$\(\$\(IMAGES\) sign-ref\)" \|\| exit', sign)
    assert "papaia-flow@" not in sign
    assert "pinned" not in sign


def test_the_release_job_names_an_environment_for_its_secrets() -> None:
    workflow = _workflow("images.yml")
    # Secrets bound to a protected environment are out of reach of a workflow
    # file that a tag outside the protection brings along.
    assert workflow["jobs"]["release"]["environment"] == "release"
    assert "environment" not in workflow["jobs"]["images"]
    docs = (ROOT / "docs" / "operations" / "images.md").read_text(encoding="utf-8")
    assert "environment `release`" in docs
    assert "`v*`" in docs


def test_the_open_decision_on_the_transparency_log_is_recorded() -> None:
    docs = (ROOT / "docs" / "operations" / "images.md").read_text(encoding="utf-8")
    assert "Open decision" in docs
    assert "before the first release" in docs


def test_signing_keeps_the_private_registry_path_out_of_the_public_log() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    flags = re.search(r"^COSIGN_FLAGS \?= (.*)$", makefile, re.M)
    assert flags is not None
    assert flags[1].strip() == "--tlog-upload=false"
    recipe = _recipe("image-sign")
    assert recipe.count("$(COSIGN_FLAGS)") == 2  # noqa: PLR2004
    docs = (ROOT / "docs" / "operations" / "images.md").read_text(encoding="utf-8")
    assert "--tlog-upload=false" in docs
    assert "--insecure-ignore-tlog" in docs


def test_the_pull_request_run_builds_lists_and_scans() -> None:
    workflow = _workflow("images.yml")
    assert {"pull_request", "push"} <= _triggers(workflow)
    runs = _runs(workflow["jobs"]["images"])
    for target in ("make image-build", "make image-sbom", "make image-scan", "make deps-scan"):
        assert target in runs
    assert "push" not in workflow["jobs"]["images"].get("permissions", {})
    assert "COSIGN" not in json.dumps(workflow["jobs"]["images"])


def _build_step(workflow: dict[str, Any]) -> dict[str, Any]:
    steps = [s for s in workflow["jobs"]["images"]["steps"] if s.get("name") == "Build"]
    assert len(steps) == 1
    step = steps[0]
    assert isinstance(step, dict)
    return step


@pytest.mark.parametrize(
    ("env", "verified"),
    [
        # A push to a release branch.
        ({"GITHUB_REF": "refs/heads/releases/0.1.0"}, True),
        # A pull request into a release branch (the ref is the merge ref).
        ({"GITHUB_REF": "refs/pull/7/merge", "GITHUB_BASE_REF": "releases/0.1.0"}, True),
        # The merge queue of a release branch.
        (
            {
                "GITHUB_REF": "refs/heads/gh-readonly-queue/releases/0.1.0/pr-7-abc",
                "MERGE_GROUP_BASE": "refs/heads/releases/0.1.0",
            },
            True,
        ),
        # The default branch and pull requests into it may lag behind the pin.
        ({"GITHUB_REF": "refs/heads/main"}, False),
        ({"GITHUB_REF": "refs/pull/8/merge", "GITHUB_BASE_REF": "main"}, False),
        ({"GITHUB_REF": "refs/heads/feat/releases/x"}, False),
        # A version tag is verified by the release job itself.
        ({"GITHUB_REF": "refs/tags/v0.1.0"}, False),
    ],
)
def test_a_release_branch_build_verifies_the_pin(
    tmp_path: Path, env: dict[str, str], verified: bool
) -> None:
    """FLO-47: every push, pull request and merge queue run of a release
    branch builds with --verify-pin; the pin no longer drifts until the tag."""
    step = _build_step(_workflow("images.yml"))
    assert step["env"]["MERGE_GROUP_BASE"] == "${{ github.event.merge_group.base_ref }}"
    # The step runs as written, with `make` replaced by a recorder.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    make = bin_dir / "make"
    make.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{calls}"\n', encoding="utf-8")
    make.chmod(0o755)
    clean = {"PATH": f"{bin_dir}:/usr/bin:/bin", "GITHUB_BASE_REF": "", "MERGE_GROUP_BASE": ""}
    done = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", step["run"]],
        env={**clean, **env},
        check=False,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    lines = calls.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("image-build")
    assert ("IMAGE_BUILD_FLAGS=--verify-pin" in lines[0]) is verified


def test_the_pin_procedure_is_documented() -> None:
    contributing = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert "make image-build image-pin" in contributing
    assert "releases/" in contributing
    assert "--verify-pin" in contributing
    docs = (ROOT / "docs" / "operations" / "images.md").read_text(encoding="utf-8")
    assert "Between releases the pin names the image of the last release build" not in docs
    assert "releases/" in docs


def test_only_a_version_tag_pushes_and_signs() -> None:
    workflow = _workflow("images.yml")
    release = workflow["jobs"]["release"]
    assert release["if"] == "startsWith(github.ref, 'refs/tags/v')"
    assert "images" in release["needs"]
    runs = _runs(release)
    assert "make image-push" in runs
    assert "make image-sign" in runs
    assert "release_images.py tag" in runs
    text = (ROOT / ".github" / "workflows" / "images.yml").read_text(encoding="utf-8")
    assert not re.search(r"COSIGN_(PRIVATE_KEY|PASSWORD):\s*[^$\s]", text)


def test_a_version_tag_outside_the_default_branch_is_refused() -> None:
    release = _workflow("images.yml")["jobs"]["release"]
    steps = release["steps"]
    # The whole history is needed to place the tag.
    assert steps[0]["with"]["fetch-depth"] == 0
    runs = [str(step.get("run", "")) for step in steps]
    guard = next(i for i, run in enumerate(runs) if "merge-base --is-ancestor" in run)
    assert "origin/${DEFAULT_BRANCH}" in runs[guard]
    assert steps[guard]["env"]["DEFAULT_BRANCH"] == "${{ github.event.repository.default_branch }}"
    later = [i for i, run in enumerate(runs) if "docker login" in run or "make image-" in run]
    assert later
    assert guard < min(later)


def test_the_release_job_pushes_once_and_after_the_scan() -> None:
    runs = _runs(_workflow("images.yml")["jobs"]["release"])
    assert runs.count("make image-push") == 1
    assert runs.index("image-scan") < runs.index("make image-push")


def test_the_nightly_run_scans_the_default_branch() -> None:
    workflow = _workflow("nightly.yml")
    assert "schedule" in _triggers(workflow)
    runs = _runs(workflow["jobs"]["image-scan"])
    assert "make image-scan" in runs
    assert "make deps-scan" in runs


EXCEPTION = {
    "id": "CVE-2026-0001",
    "purls": ["pkg:deb/debian/example"],
    "statement": "no fixed package yet; the code is not reached",
    "expired_at": datetime.date(2026, 12, 31),
}
TODAY = datetime.date(2026, 11, 21)


def test_a_scoped_dated_exception_passes() -> None:
    assert ri.exception_problems({"vulnerabilities": [EXCEPTION]}, TODAY) == []
    by_path = {k: v for k, v in EXCEPTION.items() if k != "purls"} | {"paths": ["usr/bin/x"]}
    assert ri.exception_problems({"vulnerabilities": [by_path]}, TODAY) == []
    assert ri.exception_problems({}, TODAY) == []


@pytest.mark.parametrize(
    ("change", "word"),
    [
        ({"purls": None}, "paths or purls"),
        ({"purls": []}, "paths or purls"),
        ({"purls": [""]}, "paths or purls"),
        ({"purls": "pkg:deb/debian/example"}, "paths or purls"),
        ({"expired_at": datetime.date(2027, 2, 20)}, "90 days"),
        ({"expired_at": datetime.date(2030, 1, 1)}, "90 days"),
        ({"expired_at": "2026-13-45"}, "date"),
        ({"expired_at": "soon"}, "date"),
        ({"expired_at": None}, "date"),
        ({"statement": "short"}, "statement"),
        ({"id": "anything"}, "id"),
        ({"note": "x"}, "unknown"),
    ],
)
def test_a_broken_exception_is_reported(change: dict[str, Any], word: str) -> None:
    entry = {k: v for k, v in (EXCEPTION | change).items() if v is not None}
    found = "\n".join(ri.exception_problems({"vulnerabilities": [entry]}, TODAY))
    assert word in found


def test_other_shapes_of_the_exception_file_are_refused() -> None:
    assert ri.exception_problems({"misconfigurations": []}, TODAY)
    assert ri.exception_problems({"vulnerabilities": ["CVE-2026-0001"]}, TODAY)
    assert ri.exception_problems(["CVE-2026-0001"], TODAY)


def test_a_date_as_text_is_read_as_a_date() -> None:
    entry = EXCEPTION | {"expired_at": "2026-12-31"}
    assert ri.exception_problems({"vulnerabilities": [entry]}, TODAY) == []


PINNED = ri.foreign_refs(ROOT, CONFIG)
FOREIGN = next(ref for ref in PINNED if ref.startswith("postgres:"))
THIRD_PARTY_STATEMENT = (
    f"Debian ships the fix; {FOREIGN.split('@', 1)[0]} is not rebuilt with it"
    f" ({FOREIGN.split('@', 1)[1]}, checked 2026-11-20, linux/amd64 and linux/arm64)"
)
THIRD_PARTY = {
    "id": "CVE-2026-0002",
    "image": FOREIGN,
    "package": "libexample1",
    "statement": THIRD_PARTY_STATEMENT,
    "added": datetime.date(2026, 11, 20),
    "expires": datetime.date(2026, 12, 4),
    "countersignature": "pending",
}


def test_a_digest_scoped_third_party_entry_of_14_days_passes() -> None:
    data = {"vulnerabilities": [THIRD_PARTY]}
    assert ri.exception_problems(data, TODAY, PINNED) == []
    signed = THIRD_PARTY | {"countersignature": "signed 2026-11-21"}
    assert ri.exception_problems({"vulnerabilities": [signed]}, TODAY, PINNED) == []
    as_text = THIRD_PARTY | {"added": "2026-11-20", "expires": "2026-12-04"}
    assert ri.exception_problems({"vulnerabilities": [as_text]}, TODAY, PINNED) == []


@pytest.mark.parametrize(
    ("change", "word"),
    [
        ({"expires": datetime.date(2026, 12, 5)}, "14 days"),
        ({"expires": datetime.date(2026, 11, 19)}, "before added"),
        ({"added": datetime.date(2026, 11, 22), "expires": datetime.date(2026, 12, 1)}, "future"),
        ({"image": FOREIGN.split("@", 1)[0]}, "digest"),
        ({"image": FOREIGN.split("@", 1)[0] + "@sha256:" + "c" * 64}, "not pinned"),
        ({"image": None}, "paths or purls"),
        ({"package": None}, "package"),
        ({"package": "two words"}, "package"),
        ({"countersignature": None}, "countersignature"),
        ({"countersignature": "yes"}, "countersignature"),
        ({"added": None}, "added"),
        ({"expires": "soon"}, "expires"),
        ({"purls": ["pkg:deb/debian/libexample1"]}, "unknown"),
        ({"expired_at": datetime.date(2026, 12, 1)}, "unknown"),
        ({"note": "x"}, "unknown"),
        ({"statement": "short"}, "statement"),
        ({"statement": "Debian ships the fix (checked 2026-11-20, linux/amd64)"}, "tag"),
        (
            {"statement": THIRD_PARTY_STATEMENT.replace(FOREIGN.split("@", 1)[1], "x")},
            "digest",
        ),
        (
            {"statement": THIRD_PARTY_STATEMENT.replace("checked 2026-11-20", "checked")},
            "date of the check",
        ),
        (
            {"statement": THIRD_PARTY_STATEMENT.replace("2026-11-20", "2026-11-22")},
            "date of the check",
        ),
        (
            {"statement": THIRD_PARTY_STATEMENT.replace(" and linux/arm64", "")},
            "platforms",
        ),
    ],
)
def test_a_wider_third_party_entry_is_refused(change: dict[str, Any], word: str) -> None:
    entry = {k: v for k, v in (THIRD_PARTY | change).items() if v is not None}
    found = "\n".join(ri.exception_problems({"vulnerabilities": [entry]}, TODAY, PINNED))
    assert word in found


def test_the_check_holds_third_party_entries_to_the_pinned_images(tmp_path: Path) -> None:
    unpinned = THIRD_PARTY | {"image": "postgres:18.7@sha256:" + "c" * 64}
    found = ri.exception_problems({"vulnerabilities": [unpinned]}, TODAY, PINNED)
    assert any("not pinned" in problem for problem in found)


def test_the_own_form_never_names_an_image() -> None:
    entry = EXCEPTION | {"image": FOREIGN}
    found = "\n".join(ri.exception_problems({"vulnerabilities": [entry]}, TODAY, PINNED))
    assert "unknown" in found


def test_the_exceptions_of_the_tree_follow_the_gate_rule() -> None:
    data = yaml.safe_load((ROOT / ri.EXCEPTIONS_PATH).read_text(encoding="utf-8"))
    today = datetime.datetime.now(tz=datetime.UTC).date()
    deliveries = ri.delivery_pins(ROOT)
    assert ri.exception_problems(data, today, PINNED, deliveries) == []
    # No finding with a fix is excepted for the own image: no entry of the own form.
    entries = (data or {}).get("vulnerabilities") or []
    assert all("image" in entry for entry in entries)
    # The rule check (make lint) holds the file to the same rules.
    assert ri.check(ROOT) == []


def test_the_delivery_names_no_moving_image_anywhere() -> None:
    for path in ri.delivery_files(ROOT):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"image:.*:(latest|dev)\b", text), path
    example = (ROOT / "deploy" / "papaia-addon" / ".env.example").read_text(encoding="utf-8")
    assert not re.search(r"_IMAGE=.*:(latest|dev)\b", example)


# --- Debian packages of the final stage (FLOW-103) -----------------------------

ZSTD = "1.5.7+dfsg-1+deb13u1"
ZLIB = "1:1.3.dfsg+really1.3.1-1+deb13u1"
PACKAGES = (
    ri.DebPackage("libzstd1", ZSTD, ("CVE-2026-124851",)),
    ri.DebPackage("zlib1g", ZLIB, ("CVE-2026-85091",)),
)
UPGRADED = f"""\
FROM ghcr.io/astral-sh/uv:0.11.28@{DIGEST} AS uv
FROM python:3.12.13-slim@{DIGEST} AS build
COPY --from=uv /uv /usr/local/bin/uv
FROM python:3.12.13-slim@{DIGEST} AS runtime
RUN apt-get update \\
    && DEBIAN_FRONTEND=noninteractive apt-get install --yes --no-install-recommends \\
        --only-upgrade libzstd1={ZSTD} zlib1g={ZLIB} \\
    && rm -rf /var/lib/apt/lists/* /var/log/apt/* /var/log/dpkg.log
FROM runtime AS services
ARG VERSION=0.0.0
LABEL org.opencontainers.image.version="${{VERSION}}"
COPY --from=build /opt/flow /opt/flow
USER 10001:10001
"""


def _upgrade_problems(
    tmp_path: Path, text: str, packages: tuple[ri.DebPackage, ...] = PACKAGES
) -> str:
    path = tmp_path / "deploy" / "images" / "flow" / "Dockerfile"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    config = ri.Config(CONFIG.platforms, _config().images, (), packages)
    return "\n".join(ri.dockerfile_problems(tmp_path, config.images[0], config.packages))


def test_an_upgrade_of_the_declared_packages_passes(tmp_path: Path) -> None:
    assert _upgrade_problems(tmp_path, UPGRADED) == ""


@pytest.mark.parametrize(
    ("old", "new", "word"),
    [
        # Another version than the declared one.
        (f"libzstd1={ZSTD}", "libzstd1=1.5.7+dfsg-1+deb13u2", "libzstd1"),
        # No exact version: apt would take whatever the archive has.
        (f"libzstd1={ZSTD}", "libzstd1", "exact version"),
        # A package that is not declared.
        (f"zlib1g={ZLIB}", f"zlib1g={ZLIB} curl=8.14.1-2", "curl"),
        # Only an upgrade of what the base has, nothing new, no recommends.
        ("--only-upgrade ", "", "--only-upgrade"),
        ("--no-install-recommends ", "", "--no-install-recommends"),
        # The signature checks of apt stay on.
        ("--yes ", "--yes --allow-unauthenticated ", "signature"),
        ("--yes ", "--yes -o Acquire::AllowInsecureRepositories=true ", "signature"),
        ("apt-get update", "apt-get update --allow-insecure-repositories", "signature"),
        (
            "apt-get update",
            "echo 'deb [trusted=yes] http://x/ y main' > /etc/apt/s.list; apt-get update",
            "signature",
        ),
        # The lists of the archive do not stay in the image.
        (" && rm -rf /var/lib/apt/lists/*", "", "/var/lib/apt/lists"),
        # Another installer than apt-get install with exact versions.
        ("apt-get install", "apt install", "apt-get install"),
        ("apt-get install", "apt-get upgrade && apt-get install", "apt-get install"),
        ("apt-get update", "apt-get update && dpkg -i /tmp/x.deb", "apt-get install"),
    ],
)
def test_a_loose_package_step_is_reported(tmp_path: Path, old: str, new: str, word: str) -> None:
    assert old in UPGRADED
    assert word in _upgrade_problems(tmp_path, UPGRADED.replace(old, new))


def test_an_upgrade_without_declared_packages_is_reported(tmp_path: Path) -> None:
    assert "libzstd1" in _upgrade_problems(tmp_path, UPGRADED, packages=PACKAGES[1:])


@pytest.mark.parametrize(
    ("entry", "word"),
    [
        ({"name": "libzstd1", "version": ZSTD}, "fixes"),
        ({"name": "libzstd1", "version": ZSTD, "fixes": []}, "fixes"),
        ({"name": "libzstd1", "version": ZSTD, "fixes": ["not-an-id"]}, "fixes"),
        ({"name": "libzstd1", "version": "latest", "fixes": ["CVE-2026-124851"]}, "version"),
        ({"name": "Lib Zstd", "version": ZSTD, "fixes": ["CVE-2026-124851"]}, "name"),
        ({"name": "libzstd1", "version": ZSTD, "fixes": ["CVE-2026-124851"], "x": "y"}, "unknown"),
    ],
)
def test_a_broken_package_declaration_is_refused(
    tmp_path: Path, entry: dict[str, Any], word: str
) -> None:
    _delivery(tmp_path, {"flow-api": SERVICE})
    _dockerfile(tmp_path, DOCKERFILE)
    text = (ROOT / ri.CONFIG_PATH).read_text(encoding="utf-8")
    text = re.sub(r"(?ms)^\[\[package\]\].*?(?=^\[\[|\Z)", "", text)
    fields = "\n".join(f"{k} = {json.dumps(v)}" for k, v in entry.items())
    (tmp_path / "deploy" / "images" / "images.toml").write_text(
        f"{text}\n[[package]]\n{fields}\n", encoding="utf-8"
    )
    with pytest.raises(ri.ImageError, match=word):
        ri.load_config(tmp_path)


def test_the_final_image_takes_the_fixed_zstd_and_zlib() -> None:
    """CVE-2026-124851 (libzstd1) and CVE-2026-85091 (zlib1g): the fixed
    packages are declared, the Dockerfile upgrades to exactly them and
    `make image-packages` checks them in the built image."""
    declared = {p.name: p for p in CONFIG.packages}
    assert declared["libzstd1"].version == ZSTD
    assert "CVE-2026-124851" in declared["libzstd1"].fixes
    assert declared["zlib1g"].version == ZLIB
    assert "CVE-2026-85091" in declared["zlib1g"].fixes
    dockerfile = (ROOT / "deploy" / "images" / "flow" / "Dockerfile").read_text(encoding="utf-8")
    assert f"libzstd1={ZSTD}" in dockerfile
    assert f"zlib1g={ZLIB}" in dockerfile
    assert ri.check(ROOT) == []
    printed = subprocess.run(
        ["python", str(ROOT / "scripts" / "release_images.py"), "packages"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert f"libzstd1={ZSTD}" in printed
    assert f"zlib1g={ZLIB}" in printed


OPENSSL = "3.5.10-1~deb13u1"


def test_the_final_image_takes_the_fixed_openssl() -> None:
    """CVE-2026-107494 and CVE-2026-124709 (libssl3t64, openssl,
    openssl-provider-legacy): each package is declared with both ids, the
    Dockerfile upgrades to exactly that version and `make image-packages`
    checks it in the built image."""
    declared = {p.name: p for p in CONFIG.packages}
    dockerfile = (ROOT / "deploy" / "images" / "flow" / "Dockerfile").read_text(encoding="utf-8")
    printed = subprocess.run(
        ["python", str(ROOT / "scripts" / "release_images.py"), "packages"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    for name in ("libssl3t64", "openssl", "openssl-provider-legacy"):
        assert declared[name].version == OPENSSL, name
        assert {"CVE-2026-107494", "CVE-2026-124709"} <= set(declared[name].fixes), name
        assert f"{name}={OPENSSL}" in dockerfile.split(), name
        assert f"{name}={OPENSSL}" in printed, name


def test_the_package_check_covers_both_platforms_and_runs_in_ci() -> None:
    recipe = _recipe("image-packages")
    assert "release_images.py packages" in recipe or "$(IMAGES) packages" in recipe
    assert "image_contents.py packages" in recipe
    assert "for arch in amd64 arm64" in recipe
    assert "|| exit 1" in recipe
    for name, job in (("images.yml", "images"), ("nightly.yml", "image-scan")):
        runs = _runs(_workflow(name)["jobs"][job])
        assert "make image-packages" in runs, name
        assert runs.index("make image-build") < runs.index("make image-packages"), name


# --- postgres re-pin, countersignature at the release, upstream check (FLOW-121)

# postgres:18.7 as its tag names it now (resolved 2026-11-29): upstream
# rebuilt only the linux/riscv64 image on 2026-11-26, so the index changed
# while the images of linux/amd64 and linux/arm64 are those of the earlier
# pin, which upstream had rebuilt with the Kerberos and zlib fixes.
POSTGRES = "postgres:18.7@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328"
# The earlier digest, split so that this file does not name it either.
STALE_POSTGRES = "c69930" + "3802144847d238196173655dbbecf7a96aeca1565f2b02eb671a1f0b6b"
POSTGRES_FILES = (
    "deploy/papaia-addon/docker-compose.yml",
    "deploy/papaia-addon/.env.example",
    "editions/standalone/docker-compose.yml",
    "editions/standalone/.env.example",
)
# Critical and high findings with a fixed version that the scan of POSTGRES
# reported on both platforms (make image-scan, 2026-11-29): zstd in Debian and
# the Go standard library of gosu. No rebuilt upstream image carries their fix.
POSTGRES_FIXABLE = frozenset(
    {
        ("CVE-2026-124851", "libzstd1"),
        ("CVE-2026-124851", "zstd"),
        *(
            (vid, "stdlib")
            for vid in (
                "CVE-2025-61726",
                "CVE-2025-61729",
                "CVE-2025-68121",
                "CVE-2026-111943",
                "CVE-2026-25679",
                "CVE-2026-27145",
                "CVE-2026-32280",
                "CVE-2026-32281",
                "CVE-2026-32283",
                "CVE-2026-33811",
                "CVE-2026-33814",
                "CVE-2026-33818",
                "CVE-2026-39820",
                "CVE-2026-39821",
                "CVE-2026-39822",
                "CVE-2026-39836",
                "CVE-2026-42499",
                "CVE-2026-42504",
                "CVE-2026-56853",
                "CVE-2026-56858",
                "CVE-2026-56859",
                "CVE-2026-56860",
                "CVE-2026-56862",
                "CVE-2026-78667",
                "CVE-2026-78669",
                "CVE-2026-97031",
            )
        ),
    }
)
# The term of the entries: the renewal of 2026-12-07, after the upstream check and
# a new scan of both platforms, gave every entry of the file a new term of
# 14 days (the renewal of 2026-11-29 ended on 2026-12-13).
POSTGRES_ADDED = datetime.date(2026, 12, 7)
POSTGRES_EXPIRES = datetime.date(2026, 12, 21)
# The security officer countersigned the renewal on 2026-12-07.
POSTGRES_COUNTERSIGNATURE = "signed 2026-12-07"
# DSA-6682-1 (CVE-2026-107494, CVE-2026-124709) in the OpenSSL packages of the
# same digest: a new submission of 2026-12-04, renewed with the others on
# 2026-12-07.
OPENSSL_PACKAGES = frozenset({"libssl3t64", "openssl", "openssl-provider-legacy"})
OPENSSL_IDS = frozenset({"CVE-2026-107494", "CVE-2026-124709"})
OPENSSL_ADDED = datetime.date(2026, 12, 7)
OPENSSL_EXPIRES = datetime.date(2026, 12, 21)
OPENSSL_COUNTERSIGNATURE = "signed 2026-12-07"
# CVE-2026-136270 in the glibc packages of the same digest: a submission of
# 2026-12-15 that waits for the countersignature.
GLIBC_PACKAGES = frozenset({"libc-bin", "libc-l10n", "libc6", "locales"})
GLIBC_ID = "CVE-2026-136270"
GLIBC_ADDED = datetime.date(2026, 12, 15)
GLIBC_EXPIRES = datetime.date(2026, 12, 29)
_CHECKED = re.compile(r"\b(?:checked|scanned) ([0-9]{4}-[0-9]{2}-[0-9]{2})\b")


def _tree_entries() -> list[dict[str, Any]]:
    data = yaml.safe_load((ROOT / ri.EXCEPTIONS_PATH).read_text(encoding="utf-8")) or {}
    entries = data.get("vulnerabilities") or []
    assert isinstance(entries, list)
    return entries


def test_both_deliveries_pin_the_rebuilt_postgres_digest() -> None:
    for name in POSTGRES_FILES:
        if ri._edition_absent(ROOT, name):  # noqa: SLF001 - the core tree (ADR 0109)
            continue
        text = (ROOT / name).read_text(encoding="utf-8")
        assert POSTGRES in text, name
    assert POSTGRES in PINNED
    found = subprocess.run(
        ["git", "grep", "-l", "-I", STALE_POSTGRES[:12]],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert found.returncode == 1, found.stdout
    assert found.stdout == ""


def _postgres_entries(packages: frozenset[str] | None = None) -> list[dict[str, Any]]:
    """The entries of postgres for ``packages``; without it those of no own submission."""
    own = OPENSSL_PACKAGES | GLIBC_PACKAGES
    return [
        e
        for e in _tree_entries()
        if str(e.get("image", "")).startswith("postgres:")
        and (e["package"] in packages if packages is not None else e["package"] not in own)
    ]


def test_the_postgres_entries_follow_the_scan_of_the_pinned_digest() -> None:
    entries = _postgres_entries()
    assert {e["image"] for e in entries} == {POSTGRES}
    assert {(e["id"], e["package"]) for e in entries} == POSTGRES_FIXABLE
    assert len(entries) == len(POSTGRES_FIXABLE)
    for entry in entries:
        assert ri._as_date(entry["added"]) == POSTGRES_ADDED, entry["id"]  # noqa: SLF001
        assert ri._as_date(entry["expires"]) == POSTGRES_EXPIRES, entry["id"]  # noqa: SLF001
        assert entry["countersignature"] == POSTGRES_COUNTERSIGNATURE, entry["id"]


def test_the_openssl_entries_hold_the_renewal_of_2026_12_07() -> None:
    entries = _postgres_entries(OPENSSL_PACKAGES)
    assert {(e["id"], e["package"]) for e in entries} == {
        (vid, package) for vid in OPENSSL_IDS for package in OPENSSL_PACKAGES
    }
    assert len(entries) == len(OPENSSL_IDS) * len(OPENSSL_PACKAGES)
    for entry in entries:
        where = (entry["id"], entry["package"])
        assert entry["image"] == POSTGRES, where
        assert ri._as_date(entry["added"]) == OPENSSL_ADDED, where  # noqa: SLF001
        assert ri._as_date(entry["expires"]) == OPENSSL_EXPIRES, where  # noqa: SLF001
        assert entry["countersignature"] == OPENSSL_COUNTERSIGNATURE, where
        statement = " ".join(str(entry["statement"]).split())
        for text in (
            "postgres:18.7",
            POSTGRES.split("@", 1)[1],
            f"checked {OPENSSL_ADDED}",
            "linux/amd64",
            "linux/arm64",
            "3.5.9-1~deb13u1",
            "3.5.10-1~deb13u1",
            "DSA-6682-1",
        ):
            assert text in statement, (where, text)


def test_the_glibc_entries_hold_the_submission_of_2026_12_15() -> None:
    entries = _postgres_entries(GLIBC_PACKAGES)
    assert sorted((e["id"], e["package"]) for e in entries) == sorted(
        (GLIBC_ID, package) for package in GLIBC_PACKAGES
    )
    for entry in entries:
        where = (entry["id"], entry["package"])
        assert entry["image"] == POSTGRES, where
        assert ri._as_date(entry["added"]) == GLIBC_ADDED, where  # noqa: SLF001
        assert ri._as_date(entry["expires"]) == GLIBC_EXPIRES, where  # noqa: SLF001
        signature = str(entry["countersignature"])
        assert signature == "pending" or signature.startswith("signed "), where


def test_every_statement_names_tag_digest_date_and_platforms() -> None:
    today = datetime.datetime.now(tz=datetime.UTC).date()
    entries = _tree_entries()
    assert entries
    for entry in entries:
        name, tag, digest = ri.split_ref(entry["image"])
        statement = " ".join(str(entry["statement"]).split())
        assert f"{name}:{tag}" in statement, entry["id"]
        assert digest is not None
        assert digest in statement, entry["id"]
        dates = [datetime.date.fromisoformat(d) for d in _CHECKED.findall(statement)]
        assert dates, entry["id"]
        added = ri._as_date(entry["added"])  # noqa: SLF001
        assert added is not None, entry["id"]
        assert all(added <= d <= today for d in dates), entry["id"]
        assert "linux/amd64" in statement, entry["id"]
        assert "linux/arm64" in statement, entry["id"]


# The release refuses a pending countersignature; the milestone branch accepts it.

SIGNED = THIRD_PARTY | {"countersignature": "signed 2026-11-21"}


def _exceptions_file(tmp_path: Path, *entries: dict[str, Any]) -> Path:
    path = tmp_path / "exceptions.yaml"
    path.write_text(yaml.safe_dump({"vulnerabilities": list(entries)}), encoding="utf-8")
    return path


def test_a_pending_entry_is_named_and_refuses_the_release(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = SIGNED | {"id": "CVE-2026-0003", "package": "libother1"}
    assert ri.pending_exceptions({"vulnerabilities": [THIRD_PARTY, other]}) == [
        f"CVE-2026-0002 libexample1 {FOREIGN}"
    ]
    path = _exceptions_file(tmp_path, THIRD_PARTY, other)
    assert ri.main(["signed", "--file", str(path)]) == 1
    err = capsys.readouterr().err
    assert "CVE-2026-0002" in err
    assert "libexample1" in err
    assert FOREIGN in err
    assert "CVE-2026-0003" not in err


def test_all_signed_entries_pass_the_release_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = SIGNED | {"id": "CVE-2026-0003", "package": "libother1"}
    path = _exceptions_file(tmp_path, SIGNED, other)
    assert ri.main(["signed", "--file", str(path)]) == 0
    assert "2 entries" in capsys.readouterr().out
    assert ri.main(["signed", "--file", str(_exceptions_file(tmp_path))]) == 0


@pytest.mark.parametrize(
    "data",
    [
        ["CVE-2026-0002"],
        {"vulnerabilities": [THIRD_PARTY | {"countersignature": "yes"}]},
        {"vulnerabilities": [{k: v for k, v in THIRD_PARTY.items() if k != "countersignature"}]},
        {"vulnerabilities": ["CVE-2026-0002"]},
    ],
)
def test_an_entry_without_a_valid_signature_counts_as_pending(data: object) -> None:
    assert ri.pending_exceptions(data)


def test_the_milestone_branch_still_accepts_pending_entries() -> None:
    assert ri.exception_problems({"vulnerabilities": [THIRD_PARTY]}, TODAY, PINNED) == []
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    lint = re.search(r"^lint:(.*)$", makefile, re.M)
    assert lint is not None
    assert "check-exceptions-signed" not in lint[1]
    assert "release_images.py signed" in _recipe("check-exceptions-signed") or (
        "$(IMAGES) signed" in _recipe("check-exceptions-signed")
    )
    images = _workflow("images.yml")
    assert "check-exceptions-signed" not in _runs(images["jobs"]["images"])
    for name in ("ci.yml", "nightly.yml"):
        assert "check-exceptions-signed" not in json.dumps(_workflow(name)), name


def test_the_version_tag_refuses_pending_entries_before_anything_is_pushed() -> None:
    runs = _runs(_workflow("images.yml")["jobs"]["release"])
    assert "make check-exceptions-signed" in runs
    assert runs.index("make check-exceptions-signed") < runs.index("make image-push")
    assert runs.index("make check-exceptions-signed") < runs.index("docker login")
    # The local release target runs it as well.
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    final = re.search(r"^check-release-final:([^#\n]*)", makefile, re.M)
    assert final is not None
    assert "check-exceptions-signed" in final[1].split()


# Weekly upstream check against a recorded registry index, without network.

INDEX = (FIXTURES_REGISTRY := ROOT / "scripts" / "tests" / "fixtures" / "registry") / (
    "postgres-18.7.index.json"
)


def _recorded_index() -> bytes:
    # The recorded body has no final newline; the file gets one from the editor rules.
    return INDEX.read_bytes().removesuffix(b"\n")


class _Registry:
    """Replays the registry: a bearer challenge, an anonymous token, the index."""

    def __init__(self, body: bytes, *, challenge: bool = True) -> None:
        self.body = body
        self.challenge = challenge
        self.calls: list[tuple[str, str, dict[str, str]]] = []

    def __call__(
        self, method: str, url: str, headers: dict[str, str]
    ) -> tuple[int, dict[str, str], bytes]:
        self.calls.append((method, url, headers))
        if url.startswith("https://auth.docker.io/token?"):
            return 200, {}, b'{"token": "recorded-anonymous"}'
        assert url == "https://registry-1.docker.io/v2/library/postgres/manifests/18.7"
        if self.challenge and "authorization" not in {k.lower() for k in headers}:
            realm = (
                'Bearer realm="https://auth.docker.io/token",service="registry.docker.io",'
                'scope="repository:library/postgres:pull"'
            )
            return 401, {"www-authenticate": realm}, b""
        digest = "sha256:" + hashlib.sha256(self.body).hexdigest()
        media = "application/vnd.oci.image.index.v1+json"
        return 200, {"docker-content-digest": digest, "content-type": media}, self.body


@pytest.fixture
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("the unit test opened a connection")

    monkeypatch.setattr("urllib.request.urlopen", refuse)


@pytest.mark.usefixtures("_no_network")
def test_an_unchanged_tag_passes_the_upstream_check() -> None:
    assert hashlib.sha256(_recorded_index()).hexdigest() == POSTGRES.rsplit(":", 1)[1]
    registry = _Registry(_recorded_index())
    data = {"vulnerabilities": [THIRD_PARTY | {"image": POSTGRES}]}
    unchanged, moved = ri.upstream_check(data, registry)
    assert moved == []
    assert unchanged == [f"postgres:18.7 {POSTGRES.split('@', 1)[1]}"]
    # Anonymous token, scope pull only; it never appears in a result line.
    token_calls = [url for _, url, _ in registry.calls if "auth.docker.io" in url]
    assert token_calls
    assert all("scope=repository%3Alibrary%2Fpostgres%3Apull" in url for url in token_calls)
    assert "recorded-anonymous" not in " ".join(unchanged)
    accept = registry.calls[-1][2]["Accept"]
    assert "application/vnd.oci.image.index.v1+json" in accept
    assert "application/vnd.docker.distribution.manifest.list.v2+json" in accept


@pytest.mark.usefixtures("_no_network")
def test_a_moved_tag_fails_the_upstream_check_with_both_digests() -> None:
    stale = f"postgres:18.7@sha256:{STALE_POSTGRES}"
    data = {"vulnerabilities": [THIRD_PARTY | {"image": stale}, THIRD_PARTY | {"image": stale}]}
    unchanged, moved = ri.upstream_check(data, _Registry(_recorded_index()))
    assert unchanged == []
    assert moved == [
        f"postgres:18.7 pinned sha256:{STALE_POSTGRES} now {POSTGRES.split('@', 1)[1]}"
    ]


@pytest.mark.usefixtures("_no_network")
def test_the_command_line_of_the_upstream_check_fails_on_a_moved_tag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ri, "http_fetch", _Registry(_recorded_index()))
    stale = _exceptions_file(
        tmp_path, THIRD_PARTY | {"image": f"postgres:18.7@sha256:{STALE_POSTGRES}"}
    )
    assert ri.main(["upstream", "--file", str(stale)]) == 1
    err = capsys.readouterr().err
    assert f"pinned sha256:{STALE_POSTGRES}" in err
    assert POSTGRES.split("@", 1)[1] in err
    current = _exceptions_file(tmp_path, THIRD_PARTY | {"image": POSTGRES})
    assert ri.main(["upstream", "--file", str(current)]) == 0
    assert "postgres:18.7" in capsys.readouterr().out


@pytest.mark.usefixtures("_no_network")
def test_a_digest_header_that_contradicts_the_body_is_refused() -> None:
    class Lying(_Registry):
        def __call__(
            self, method: str, url: str, headers: dict[str, str]
        ) -> tuple[int, dict[str, str], bytes]:
            status, head, body = super().__call__(method, url, headers)
            if status == 200 and "docker-content-digest" in head:  # noqa: PLR2004
                head = head | {"docker-content-digest": "sha256:" + "d" * 64}
            return status, head, body

    data = {"vulnerabilities": [THIRD_PARTY | {"image": POSTGRES}]}
    with pytest.raises(ri.ImageError, match="digest"):
        ri.upstream_check(data, Lying(_recorded_index()))


@pytest.mark.parametrize(
    ("header", "word"),
    [
        ('Bearer realm="http://auth.docker.io/token",service="registry.docker.io"', "https"),
        ('Basic realm="registry"', "bearer"),
        ("Bearer service=registry.docker.io", "realm"),
    ],
)
@pytest.mark.usefixtures("_no_network")
def test_an_unusable_challenge_is_refused(header: str, word: str) -> None:
    def registry(
        method: str, url: str, headers: dict[str, str]
    ) -> tuple[int, dict[str, str], bytes]:
        return 401, {"www-authenticate": header}, b""

    data = {"vulnerabilities": [THIRD_PARTY | {"image": POSTGRES}]}
    with pytest.raises(ri.ImageError, match=word):
        ri.upstream_check(data, registry)


@pytest.mark.parametrize(
    ("name", "host", "repository"),
    [
        ("postgres", "registry-1.docker.io", "library/postgres"),
        ("nginx", "registry-1.docker.io", "library/nginx"),
        ("prom/prometheus", "registry-1.docker.io", "prom/prometheus"),
        ("docker.io/prom/prometheus", "registry-1.docker.io", "prom/prometheus"),
        ("quay.io/keycloak/keycloak", "quay.io", "keycloak/keycloak"),
        ("127.0.0.1:57500/unpublished/x", "127.0.0.1:57500", "unpublished/x"),
    ],
)
def test_the_registry_of_an_image_is_found(name: str, host: str, repository: str) -> None:
    assert ri.registry_location(name) == (host, repository)


def test_the_upstream_check_runs_every_week_without_credentials() -> None:
    workflow = _workflow("upstream.yml")
    on = workflow["on"] if "on" in workflow else workflow[True]  # type: ignore[index]
    (schedule,) = on["schedule"]
    minute, hour, day, month, weekday = schedule["cron"].split()
    assert (day, month) == ("*", "*")
    assert weekday.isdigit()
    assert "workflow_dispatch" in on
    assert workflow["permissions"] == {"contents": "read"}
    jobs = [job for job in workflow["jobs"].values() if "make check-upstream" in _runs(job)]
    assert len(jobs) == 1
    text = (ROOT / ".github" / "workflows" / "upstream.yml").read_text(encoding="utf-8")
    assert "secrets." not in text
    assert "docker login" not in text
    assert "$(IMAGES) upstream" in _recipe("check-upstream")


def test_the_re_pin_term_and_the_release_rule_are_documented() -> None:
    docs = " ".join(
        (ROOT / "docs" / "operations" / "images.md").read_text(encoding="utf-8").split()
    )
    assert "make check-upstream" in docs
    assert "3 working days" in docs
    assert "make check-exceptions-signed" in docs
    assert "never extends" in docs


# --- the owner of an exception (FLOW-120) -----------------------------------
#
# An entry may name `compose`, the delivery file that pins its image. The core
# is checked from a tree without editions/ (ADR 0109): an entry the edition
# owns keeps its form there, only the pin match drops out.

EDITION = "editions/standalone/docker-compose.yml"
BUNDLE = "deploy/papaia-addon/docker-compose.yml"
EDGE = "nginx:1.31.9-alpine@sha256:" + "e" * 64
DB = "postgres:18.3@sha256:" + "d" * 64  # the component version of _delivery
OWNER_TODAY = datetime.date(2026, 11, 26)
HARDENED = {
    "read_only": True,
    "cap_drop": ["ALL"],
    "security_opt": ["no-new-privileges:true"],
    "user": "999:999",
}
IMAGES_TOML = """\
version = 1
platforms = ["linux/amd64", "linux/arm64"]

[[image]]
name = "ghcr.io/fidonis/papaia-flow"
variable = "PAPAIA_FLOW_IMAGE"
dockerfile = "deploy/images/flow/Dockerfile"
target = "services"
"""


def _owned(image: str, **change: Any) -> dict[str, Any]:
    name, digest = image.split("@", 1)
    entry: dict[str, Any] = {
        "id": "CVE-2026-86144",
        "image": image,
        "package": "libxml2",
        "statement": (
            f"The distribution ships the fix; {name} is not rebuilt with it: {digest}"
            " is the current digest of the tag (checked 2026-11-26, linux/amd64 and"
            " linux/arm64)."
        ),
        "added": datetime.date(2026, 11, 25),
        "expires": datetime.date(2026, 12, 9),
        "countersignature": "pending",
    }
    entry.update(change)
    return {key: value for key, value in entry.items() if value is not None}


def _owner_tree(
    tmp_path: Path, *entries: dict[str, Any], edition: bool = True, edge: str = EDGE
) -> Path:
    """A tree with the bundle (Flow, PostgreSQL) and, unless ``edition`` is off, the edge."""
    db = HARDENED | {"image": f"${{PAPAIA_FLOW_POSTGRES_IMAGE:-{DB}}}"}
    _delivery(
        tmp_path,
        {"flow-api": SERVICE, "flow-db": db},
        env=f"PAPAIA_FLOW_IMAGE={OWN}:0.1.0@{DIGEST}\nPAPAIA_FLOW_POSTGRES_IMAGE={DB}\n",
    )
    _dockerfile(tmp_path, DOCKERFILE)
    (tmp_path / ri.CONFIG_PATH).write_text(IMAGES_TOML, encoding="utf-8")
    (tmp_path / "README.md").write_text("tree\n", encoding="utf-8")
    if edition:
        standalone = tmp_path / EDITION
        standalone.parent.mkdir(parents=True)
        services = {"flow-edge": HARDENED | {"image": f"${{PAPAIA_FLOW_EDGE_IMAGE:-{edge}}}"}}
        standalone.write_text(yaml.safe_dump({"services": services}), encoding="utf-8")
        (standalone.parent / ".env.example").write_text(
            f"PAPAIA_FLOW_EDGE_IMAGE={edge}\n", encoding="utf-8"
        )
    exceptions = tmp_path / ri.EXCEPTIONS_PATH
    exceptions.parent.mkdir(parents=True, exist_ok=True)
    exceptions.write_text(
        yaml.safe_dump({"vulnerabilities": list(entries)}, sort_keys=False), encoding="utf-8"
    )
    return tmp_path


def _owner_check(tree: Path) -> str:
    return "\n".join(ri.check(tree, OWNER_TODAY))


def test_an_entry_the_edition_owns_passes_the_core_tree(tmp_path: Path) -> None:
    tree = _owner_tree(tmp_path, _owned(EDGE, compose=EDITION), edition=False)
    assert ri.check(tree, OWNER_TODAY) == []


def test_an_owned_entry_passes_the_full_tree_only_while_its_compose_pins_the_image(
    tmp_path: Path,
) -> None:
    tree = _owner_tree(tmp_path / "pinned", _owned(EDGE, compose=EDITION))
    assert ri.check(tree, OWNER_TODAY) == []
    moved = "nginx:1.31.9-alpine@sha256:" + "f" * 64
    tree = _owner_tree(tmp_path / "moved", _owned(EDGE, compose=EDITION), edge=moved)
    found = _owner_check(tree)
    assert f"{EDITION} does not pin" in found
    assert "vulnerabilities[0]" in found


def test_an_entry_of_the_bundle_names_the_bundle_compose(tmp_path: Path) -> None:
    owned = _owned(DB, id="CVE-2026-0002", package="libpq5", compose=BUNDLE)
    plain = _owned(DB, id="CVE-2026-0003", package="libpq5")
    for edition in (True, False):
        tree = _owner_tree(tmp_path / str(edition), owned, plain, edition=edition)
        assert ri.check(tree, OWNER_TODAY) == []


@pytest.mark.parametrize("edition", [True, False])
@pytest.mark.parametrize(
    ("image", "compose", "word"),
    [
        # Not a delivery file: an existing file of the tree, the configuration.
        (EDGE, "README.md", "not a compose file of a delivery"),
        (EDGE, ri.CONFIG_PATH, "not a compose file of a delivery"),
        (EDGE, "editions/standalone/.env.example", "not a compose file of a delivery"),
        # A delivery file that pins other images.
        (EDGE, BUNDLE, f"{BUNDLE} does not pin"),
        # Outside the repository or not in its plain form.
        (EDGE, "/etc/docker-compose.yml", "not a compose file of a delivery"),
        (EDGE, "../docker-compose.yml", "not a compose file of a delivery"),
        (EDGE, "editions/../../docker-compose.yml", "not a compose file of a delivery"),
        (EDGE, "editions/./standalone/docker-compose.yml", "not a compose file of a delivery"),
        (EDGE, "editions\\standalone\\docker-compose.yml", "not a compose file of a delivery"),
        (EDGE, "", "not a compose file of a delivery"),
        (EDGE, ["editions/standalone/docker-compose.yml"], "not a compose file of a delivery"),
        (EDGE, "editions/" + "a/" * 200 + "docker-compose.yml", "not a compose file"),
    ],
)
def test_a_compose_that_does_not_own_the_image_fails(
    tmp_path: Path, edition: bool, image: str, compose: object, word: str
) -> None:
    entry = _owned(image, compose=compose)
    tree = _owner_tree(tmp_path, entry, edition=edition)
    found = _owner_check(tree)
    assert word in found
    assert "vulnerabilities[0]" in found


@pytest.mark.parametrize("edition", [True, False])
def test_an_entry_for_the_image_built_here_fails_although_its_compose_pins_it(
    tmp_path: Path, edition: bool
) -> None:
    # The owner check adds to the rule of a third-party entry, it never replaces it.
    flow = f"{OWN}:0.1.0@{DIGEST}"
    tree = _owner_tree(tmp_path, _owned(flow, compose=BUNDLE), edition=edition)
    assert flow in ri.delivery_pins(tree).pins[BUNDLE]
    found = _owner_check(tree)
    assert f"image {flow} is not pinned by a delivery" in found
    assert "vulnerabilities[0]" in found


def test_an_entry_for_the_flow_image_of_the_tree_fails_with_the_bundle_compose() -> None:
    deliveries = ri.delivery_pins(ROOT)
    flow = next(ref for ref in deliveries.pins[BUNDLE] if ref.startswith(f"{OWN}:"))
    entry = _owned(flow, compose=BUNDLE)
    problems = ri.exception_problems({"vulnerabilities": [entry]}, OWNER_TODAY, PINNED, deliveries)
    assert any(f"image {flow} is not pinned by a delivery" in p for p in problems), problems


def test_the_edition_compose_does_not_own_an_image_of_the_bundle(tmp_path: Path) -> None:
    tree = _owner_tree(tmp_path, _owned(DB, package="libpq5", compose=EDITION))
    found = _owner_check(tree)
    assert f"{EDITION} does not pin" in found
    assert "vulnerabilities[0]" in found


def test_an_entry_only_the_edition_pins_must_name_its_compose(tmp_path: Path) -> None:
    tree = _owner_tree(tmp_path / "full", _owned(EDGE))
    found = _owner_check(tree)
    assert "must name compose" in found
    assert EDITION in found
    # The core tree knows no pin of it: the entry fails there as it does today.
    tree = _owner_tree(tmp_path / "core", _owned(EDGE), edition=False)
    assert "not pinned by a delivery" in _owner_check(tree)


@pytest.mark.parametrize(
    ("change", "word"),
    [
        ({"expires": datetime.date(2026, 12, 10)}, "14 days"),
        ({"added": datetime.date(2026, 11, 27)}, "future"),
        ({"countersignature": "yes"}, "countersignature"),
        ({"package": "two words"}, "package"),
        ({"id": "nothing"}, "id names no finding"),
        ({"statement": "short"}, "statement"),
        ({"statement": "The fix is out; checked 2026-11-26 on linux/amd64 and linux/arm64"}, "tag"),
        ({"image": "nginx:1.31.9-alpine"}, "digest"),
        ({"note": "x"}, "unknown"),
    ],
)
def test_the_form_of_an_owned_entry_still_counts_in_the_core_tree(
    tmp_path: Path, change: dict[str, Any], word: str
) -> None:
    tree = _owner_tree(tmp_path, _owned(EDGE, compose=EDITION) | change, edition=False)
    assert word in _owner_check(tree)


def test_the_full_tree_is_held_to_the_owner_of_every_entry() -> None:
    deliveries = ri.delivery_pins(ROOT)
    assert set(deliveries.pins) == {
        path.relative_to(ROOT).as_posix() for path in ri.delivery_files(ROOT)
    }
    assert deliveries.editions_absent == (not (ROOT / "editions").exists())
    assert deliveries.refs == frozenset(ri.delivery_refs(ROOT))


def test_the_edition_entries_of_the_tree_name_the_standalone_compose() -> None:
    owned = {
        (entry["id"], entry["image"].split(":", 1)[0])
        for entry in _tree_entries()
        if entry.get("compose") == EDITION
    }
    # The edge runs nginx alpine-slim; its one finding with a fix waits for an
    # upstream build with it (CVE-2026-124709, OpenSSL QUIC server).
    assert owned == {
        ("CVE-2026-102554", "quay.io/keycloak/keycloak"),
        ("CVE-2026-107494", "nginx"),
        ("CVE-2026-124709", "nginx"),
        ("CVE-2026-140044", "nginx"),
    }
    others = [entry for entry in _tree_entries() if entry.get("compose") != EDITION]
    assert all("compose" not in entry for entry in others)


def test_the_owner_of_an_exception_is_documented() -> None:
    header = (ROOT / ri.EXCEPTIONS_PATH).read_text(encoding="utf-8").split("vulnerabilities:")[0]
    header = " ".join(header.replace("#", " ").split())
    assert "`compose`" in header
    assert "make core-isolated" in header
    docs = " ".join(
        (ROOT / "docs" / "operations" / "images.md").read_text(encoding="utf-8").split()
    )
    exceptions = docs.split("### Exceptions", 1)[1].split("### Monthly review", 1)[0]
    assert "`compose`" in exceptions
    assert "make core-isolated" in exceptions
    assert "must name `compose`" in exceptions
