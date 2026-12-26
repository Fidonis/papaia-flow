"""The contents of the built image (PLT-65-A4, PLT-63-A1).

``image_contents.py secrets`` searches the history (what ``docker history``
shows), the settings and every layer of an image for secrets - a file that
a later layer deletes is still in the image. ``image_contents.py extract``
lays the Flow code as the image ships it out under the paths of the
repository, so that the kit's static suite and its exception list run over
it unchanged.

The fixture images are OCI layouts written by the tests; every planted
secret is assembled at run time, so none is in the repository.
"""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

import image_contents as ic

ROOT = Path(__file__).resolve().parents[2]
SITE = "opt/flow/lib/python3.12/site-packages"
# Assembled here, never written as one literal.
PLANTED_KEY = "AK" + "IA" + "Q7" * 8
PLANTED_PEM = "-----BEGIN " + "PRIVATE KEY-----\n" + "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC" * 2 + "\n"
PLANTED_TOKEN = "gh" + "p_" + "x9" * 18


def _layer(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _blob(layout: Path, data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest()
    (layout / "blobs" / "sha256" / digest).write_bytes(data)
    return f"sha256:{digest}"


def image(
    layout: Path,
    layers: list[dict[str, bytes]],
    *,
    history: list[str] | None = None,
    env: list[str] | None = None,
) -> Path:
    """An OCI layout with one image of ``layers`` (gzip tar each)."""
    (layout / "blobs" / "sha256").mkdir(parents=True)
    (layout / "oci-layout").write_text('{"imageLayoutVersion": "1.0.0"}')
    blobs = [_blob(layout, _layer(files)) for files in layers]
    config = {
        "architecture": "amd64",
        "os": "linux",
        "config": {"Env": env or ["PATH=/opt/flow/bin:/usr/bin"], "User": "10001:10001"},
        "history": [{"created_by": line} for line in (history or ["COPY /opt/flow /opt/flow"])],
        "rootfs": {"type": "layers", "diff_ids": blobs},
    }
    config_digest = _blob(layout, json.dumps(config).encode())
    manifest = {
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "config": {
            "mediaType": "application/vnd.oci.image.config.v1+json",
            "digest": config_digest,
        },
        "layers": [
            {"mediaType": "application/vnd.oci.image.layer.v1.tar+gzip", "digest": d} for d in blobs
        ],
    }
    manifest_digest = _blob(layout, json.dumps(manifest).encode())
    index = {
        "schemaVersion": 2,
        "manifests": [
            {
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "digest": manifest_digest,
                "platform": {"os": "linux", "architecture": "amd64"},
            }
        ],
    }
    (layout / "index.json").write_text(json.dumps(index))
    return layout


CLEAN = {
    f"{SITE}/papaia_flow_engine/__init__.py": b'"""engine"""\n',
    "etc/flow/readme.txt": b"no secret here; password=CHANGE_ME in the examples\n",
}


def test_a_clean_image_has_no_finding(tmp_path: Path) -> None:
    layout = image(tmp_path / "img", [CLEAN], history=["ENV PATH=/opt/flow/bin", "USER 10001"])
    assert ic.secret_findings(layout) == []


def test_a_secret_deleted_by_a_later_layer_is_still_found(tmp_path: Path) -> None:
    """Whiteout: the file is gone from the file system, not from the image."""
    layers = [
        CLEAN | {"root/.aws/credentials": f"aws_access_key_id = {PLANTED_KEY}\n".encode()},
        {"root/.aws/.wh.credentials": b""},
    ]
    found = ic.secret_findings(image(tmp_path / "img", layers))
    assert found == [ic.Finding("layer 1: root/.aws/credentials", "aws-access-key")]
    assert PLANTED_KEY not in repr(found)


@pytest.mark.parametrize(
    ("files", "rule"),
    [
        ({"opt/flow/keys/service.pem": PLANTED_PEM.encode()}, "private-key"),
        ({"home/flow/notes.txt": f"https://u:{PLANTED_TOKEN}@host\n".encode()}, "github-token"),
        ({"home/flow/.git-credentials": b"https://u:p@host\n"}, "credential-file"),
        ({"opt/flow/.env": b"FLOW_DB_PASSWORD=abc\n"}, "env-file"),
    ],
)
def test_every_kind_of_planted_secret_is_found(
    tmp_path: Path, files: dict[str, bytes], rule: str
) -> None:
    found = ic.secret_findings(image(tmp_path / "img", [CLEAN, files]))
    assert [f.rule for f in found] == [rule]
    assert found[0].where.startswith("layer 2: ")


def test_a_secret_in_the_history_or_the_settings_is_found(tmp_path: Path) -> None:
    layout = image(
        tmp_path / "img",
        [CLEAN],
        history=[
            "ARG SOURCE_DATE_EPOCH=0",
            f"RUN |1 API_TOKEN={PLANTED_TOKEN} /bin/sh -c make",
            "ENV FLOW_DB_PASSWORD=s3cr3t-in-the-history",
        ],
        env=[
            "PATH=/usr/bin",
            "FLOW_DB_PASSWORD=s3cr3t-in-the-settings",
            "FLOW_DB_PASSWORD_FILE=/run/x",
        ],
    )
    found = ic.secret_findings(layout)
    assert ic.Finding("history 2", "github-token") in found
    assert ic.Finding("history 2", "secret-assignment") in found
    assert ic.Finding("history 3", "secret-assignment") in found
    assert ic.Finding("settings: Env", "secret-assignment") in found
    assert all("history 1" not in f.where for f in found)
    assert "s3cr3t" not in repr(found)


def test_the_command_fails_on_a_finding_and_names_no_value(tmp_path: Path) -> None:
    planted = image(tmp_path / "bad", [CLEAN, {"opt/flow/id.pem": PLANTED_PEM.encode()}])
    clean = image(tmp_path / "good", [CLEAN])
    script = ROOT / "scripts" / "image_contents.py"
    bad = subprocess.run(
        [sys.executable, str(script), "secrets", str(planted)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode == 1
    assert "layer 2: opt/flow/id.pem: private-key" in bad.stdout
    assert "MIIE" not in bad.stdout + bad.stderr
    good = subprocess.run(
        [sys.executable, str(script), "secrets", str(clean)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert good.returncode == 0, good.stdout + good.stderr


def test_extract_lays_the_shipped_flow_code_out_under_the_repository_paths(
    tmp_path: Path,
) -> None:
    changed = b'"""the shipped file"""\n'
    layers = [
        {
            f"{SITE}/papaia_flow_engine/__init__.py": b"",
            f"{SITE}/papaia_flow_engine/pool.py": b"old\n",
            f"{SITE}/papaia_flow_engine/gone.py": b"x\n",
            f"{SITE}/asyncpg/__init__.py": b"third party\n",
            f"{SITE}/papaia_flow_engine-0.1.0.dist-info/RECORD": b"",
        },
        {
            f"{SITE}/papaia_flow_engine/pool.py": changed,
            f"{SITE}/papaia_flow_engine/.wh.gone.py": b"",
        },
    ]
    out = tmp_path / "tree"
    ic.extract(image(tmp_path / "img", layers), out, ROOT)
    engine = out / "packages" / "flow-engine" / "src" / "papaia_flow_engine"
    assert (engine / "pool.py").read_bytes() == changed
    assert not (engine / "gone.py").exists()
    assert sorted(p.name for p in engine.iterdir()) == ["__init__.py", "pool.py"]
    # Code of others is not Flow's: the suite reads Flow's code only.
    assert not list(out.rglob("asyncpg"))
    # A second run replaces its own output, never a foreign directory.
    ic.extract(image(tmp_path / "img2", layers), out, ROOT)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("x")
    with pytest.raises(ic.ImageError, match="not an output"):
        ic.extract(image(tmp_path / "img3", layers), foreign, ROOT)


def test_extract_refuses_a_package_the_repository_does_not_have(tmp_path: Path) -> None:
    layers = [{f"{SITE}/papaia_flow_unknown/__init__.py": b""}]
    with pytest.raises(ic.ImageError, match="papaia_flow_unknown"):
        ic.extract(image(tmp_path / "img", layers), tmp_path / "tree", ROOT)


@pytest.mark.parametrize(
    "name", ["../escape.py", "/abs.py", f"{SITE}/papaia_flow_engine/../../x.py"]
)
def test_a_layer_that_leaves_the_image_is_refused(tmp_path: Path, name: str) -> None:
    with pytest.raises(ic.ImageError, match="leaves the image"):
        ic.secret_findings(image(tmp_path / "img", [{name: b"x"}]))


def test_the_static_suite_runs_over_the_extracted_code(tmp_path: Path) -> None:
    """PLT-63-A1 over the image: code that executes input fails the suite."""
    bad = b"import subprocess\n\ndef run(cmd):\n    return subprocess.run(cmd, shell=True)\n"
    layers = [
        {f"{SITE}/papaia_flow_engine/__init__.py": b"", f"{SITE}/papaia_flow_engine/x.py": bad}
    ]
    out = tmp_path / "tree"
    ic.extract(image(tmp_path / "img", layers), out, ROOT)
    kit = Path(sys.executable).parent / "papaia-kit"
    empty = tmp_path / "no-exceptions.toml"
    empty.write_text("version = 1\n")
    result = subprocess.run(  # noqa: S603 - the kit of this environment
        [str(kit), "conformance", "static", "--root", str(out), "--exceptions", str(empty),
         str(out / "packages" / "flow-engine" / "src")],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert result.returncode != 0, result.stdout
    assert "papaia_flow_engine/x.py" in result.stdout + result.stderr


# --- Debian packages of the final image (FLOW-103) -----------------------------

STATUS = "var/lib/dpkg/status"


def _status(*packages: tuple[str, str], state: str = "install ok installed") -> bytes:
    return "\n".join(
        f"Package: {name}\nStatus: {state}\nArchitecture: amd64\nVersion: {version}\n"
        for name, version in packages
    ).encode()


OLD_BASE = _status(
    ("libc6", "2.41-12+deb13u4"),
    ("libzstd1", "1.5.7+dfsg-1"),
    ("zlib1g", "1:1.3.dfsg+really1.3.1-1+b1"),
)
FIXED = _status(
    ("libc6", "2.41-12+deb13u4"),
    ("libzstd1", "1.5.7+dfsg-1+deb13u1"),
    ("zlib1g", "1:1.3.dfsg+really1.3.1-1+deb13u1"),
)
FLOORS = ["libzstd1=1.5.7+dfsg-1+deb13u1", "zlib1g=1:1.3.dfsg+really1.3.1-1+deb13u1"]


@pytest.mark.parametrize(
    ("older", "newer"),
    [
        ("1.5.7+dfsg-1", "1.5.7+dfsg-1+deb13u1"),
        ("1:1.3.dfsg+really1.3.1-1+b1", "1:1.3.dfsg+really1.3.1-1+deb13u1"),
        ("1.3.1-1", "1:1.0-1"),  # the epoch wins
        ("1.0~rc1-1", "1.0-1"),  # a tilde sorts before everything, even the end
        ("1.0-1", "1.0a-1"),
        ("1.0a-1", "1.0+-1"),  # letters sort before other characters
        ("1.9-1", "1.10-1"),  # numbers compare as numbers
        ("1.0", "1.0-1"),
        ("2.41-12+deb13u4", "2.41-12+deb13u5"),
        ("3.5.7-1~deb13u3", "3.5.9-1~deb13u1"),
        ("1:1.3.2-1", "1:1.3.dfsg+really1.3.1-1"),  # a letter sorts after the end
    ],
)
def test_debian_versions_compare_as_dpkg_does(older: str, newer: str) -> None:
    assert ic.compare_versions(older, newer) < 0
    assert ic.compare_versions(newer, older) > 0
    assert ic.compare_versions(newer, newer) == 0


@pytest.mark.parametrize("version", ["", "a1.0", "1.0 rc", "1:", "x:1.0", "1.0-", "1" * 200])
def test_a_malformed_debian_version_is_refused(version: str) -> None:
    with pytest.raises(ic.ImageError, match="version"):
        ic.parse_floors([f"libzstd1={version}"])


@pytest.mark.parametrize("floor", ["libzstd1", "=1.0", "Lib=1.0", "libzstd1>=1.0", "a b=1.0"])
def test_a_malformed_floor_is_refused(floor: str) -> None:
    with pytest.raises(ic.ImageError):
        ic.parse_floors([floor])


def test_the_old_base_fails_the_floors(tmp_path: Path) -> None:
    """The pinned base of 0.1.0 still carries both vulnerable packages."""
    layout = image(tmp_path / "img", [{STATUS: OLD_BASE}])
    found = [str(f) for f in ic.package_findings(layout, ic.parse_floors(FLOORS))]
    assert found == [
        "libzstd1: 1.5.7+dfsg-1 is older than 1.5.7+dfsg-1+deb13u1",
        "zlib1g: 1:1.3.dfsg+really1.3.1-1+b1 is older than 1:1.3.dfsg+really1.3.1-1+deb13u1",
    ]


def test_a_later_layer_with_the_fixed_packages_passes(tmp_path: Path) -> None:
    layout = image(tmp_path / "img", [{STATUS: OLD_BASE}, {STATUS: FIXED}, CLEAN])
    assert ic.package_findings(layout, ic.parse_floors(FLOORS)) == []
    newer = _status(("libzstd1", "1.5.7+dfsg-1+deb13u2"), ("zlib1g", "1:1.3.dfsg+really1.3.2-1"))
    layout = image(tmp_path / "img2", [{STATUS: newer}])
    assert ic.package_findings(layout, ic.parse_floors(FLOORS)) == []


def test_a_missing_or_removed_package_is_a_finding(tmp_path: Path) -> None:
    half = _status(("libzstd1", "1.5.7+dfsg-1+deb13u1"))
    removed = _status(
        ("libzstd1", "1.5.7+dfsg-1+deb13u1"),
        ("zlib1g", "1:1.3.dfsg+really1.3.1-1+deb13u1"),
        state="deinstall ok config-files",
    )
    for name, status in (("half", half), ("removed", removed)):
        layout = image(tmp_path / name, [{STATUS: status}])
        found = [str(f) for f in ic.package_findings(layout, ic.parse_floors(FLOORS))]
        assert "zlib1g: not installed" in found, name


def test_an_image_without_a_package_database_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ic.ImageError, match="dpkg"):
        ic.package_findings(image(tmp_path / "img", [CLEAN]), ic.parse_floors(FLOORS))
    deleted = [{STATUS: FIXED}, {"var/lib/dpkg/.wh.status": b""}]
    with pytest.raises(ic.ImageError, match="dpkg"):
        ic.package_findings(image(tmp_path / "img2", deleted), ic.parse_floors(FLOORS))


def test_the_packages_command_fails_on_an_old_package(tmp_path: Path) -> None:
    script = ROOT / "scripts" / "image_contents.py"
    old = image(tmp_path / "old", [{STATUS: OLD_BASE}])
    fixed = image(tmp_path / "fixed", [{STATUS: OLD_BASE}, {STATUS: FIXED}])
    bad = subprocess.run(
        [sys.executable, str(script), "packages", str(old), *FLOORS],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode == 1
    assert "libzstd1: 1.5.7+dfsg-1 is older than" in bad.stdout
    good = subprocess.run(
        [sys.executable, str(script), "packages", str(fixed), *FLOORS],
        capture_output=True,
        text=True,
        check=False,
    )
    assert good.returncode == 0, good.stdout + good.stderr
    assert "libzstd1 1.5.7+dfsg-1+deb13u1" in good.stdout
    refused = subprocess.run(
        [sys.executable, str(script), "packages", str(fixed), "libzstd1>=1"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert refused.returncode == 2  # noqa: PLR2004


def test_a_public_key_of_the_base_passes_only_as_that_exact_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0220: known upstream files by path and hash; nothing else passes."""
    path = "etc/ssl/private/ssl-cert-snakeoil.key"
    data = PLANTED_PEM.encode()
    assert ic.secret_findings(image(tmp_path / "a", [CLEAN, {path: data}]))
    monkeypatch.setattr(ic, "PUBLIC_KEYS", {(path, hashlib.sha256(data).hexdigest())})
    assert ic.secret_findings(image(tmp_path / "b", [CLEAN, {path: data}])) == []
    changed = ic.secret_findings(image(tmp_path / "c", [CLEAN, {path: data + b"\n"}]))
    assert [f.rule for f in changed] == ["private-key"]
    moved = ic.secret_findings(image(tmp_path / "d", [CLEAN, {"opt/flow/id.key": data}]))
    assert [f.rule for f in moved] == ["private-key"]
