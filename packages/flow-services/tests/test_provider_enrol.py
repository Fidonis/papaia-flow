"""OP-108, SE-91, P-35 (ADR 0231): ``flow-provider-enrol`` issues what the
provider of an add-on needs, and nothing else.

* the files are the ones the template reads, for the provider's user only;
* the key of the CA never reaches the directory of the operator;
* a shipped provider, the provider of the link bridge, a provider without a
  network of its own and a directory inside a volume are refused before
  anything is written;
* a second run renews the certificate and keeps the signing key.
"""

from __future__ import annotations

import datetime as dt
import errno
import fcntl
import json
import os
import ssl
import stat
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from papaia_flow_contract import pki
from papaia_flow_contract.signing import public_key_text
from papaia_flow_contract.tls import client_context, server_context
from papaia_flow_services import pki_cli
from papaia_flow_services import provider_enrol as pe

ME = (os.getuid(), os.getgid())
VOLUMES = "/var/lib/docker/volumes"
OPERATOR = "/srv/papaia/providers"
FILES = {"provider.pem", "provider.key", "worker-ca.pem", "service-ca.pem", "signing.key"}


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture
def place(tmp_path: Path) -> pe.Place:
    ca, out = tmp_path / "ca", tmp_path / "out"
    pki_cli.init(ca)
    out.mkdir(mode=0o750)
    (tmp_path / "bundle.json").write_text(json.dumps({"providers": {"files": {}, "http": {}}}))
    (tmp_path / "egress.json").write_text(
        json.dumps({"providers": {"files": {}, "http": {}, "meter": {}, "my_scale": {}}})
    )
    place = pe.Place(
        ca=ca,
        out=out,
        egress=tmp_path / "egress.json",
        bundle=tmp_path / "bundle.json",
        mounts=tmp_path / "mountinfo",
        owner=ME,
    )
    _mounts(place, OPERATOR)
    return place


def _tree(place: pe.Place) -> dict[str, tuple[int, bytes]]:
    """Mode and content of everything below the target."""
    return {
        str(p.relative_to(place.out)): (p.lstat().st_mode, p.read_bytes() if p.is_file() else b"")
        for p in sorted(place.out.rglob("*"))
    }


def _mounts(
    place: pe.Place, source: str, volume: str = f"{VOLUMES}/papaia-flow_flow-pki/_data"
) -> None:
    place.mounts.write_text(
        "21 20 0:50 / / ro - overlay overlay ro\n"
        f"30 21 8:1 {volume}/ca/provider-ca.pem {place.ca}/provider-ca.pem ro - ext4 /dev/sda1 rw\n"
        f"31 21 8:1 {source} {place.out} rw,relatime - ext4 /dev/sda1 rw\n"
    )


def test_the_files_are_those_of_the_template(place: pe.Place) -> None:
    (done,) = pe.enrol(["meter"], place)
    target = place.out / "meter"
    assert {p.name for p in target.iterdir()} == FILES
    assert _mode(target) == 0o700
    assert _mode(target / "provider.key") == _mode(target / "signing.key") == 0o600
    cert = x509.load_pem_x509_certificate((target / "provider.pem").read_bytes())
    names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert names.get_values_for_type(x509.DNSName) == ["meter.provider.flow.internal"]
    assert done.ends == cert.not_valid_after_utc
    signing = serialization.load_pem_private_key((target / "signing.key").read_bytes(), None)
    assert done.signing_key == public_key_text(signing)  # type: ignore[arg-type]
    # They serve a listener for workers and a client of flow-ingress.
    pair = target / "provider.pem", target / "provider.key"
    assert isinstance(server_context(*pair, target / "worker-ca.pem"), ssl.SSLContext)
    assert isinstance(client_context(*pair, target / "service-ca.pem"), ssl.SSLContext)


def test_no_key_of_the_ca_reaches_the_directory(place: pe.Place) -> None:
    before = {p: p.read_bytes() for p in place.ca.rglob("*") if p.is_file()}
    pe.enrol(["meter", "my_scale"], place)
    written = b"".join(p.read_bytes() for p in place.out.rglob("*") if p.is_file())
    keys = [*(place.ca / "keys").iterdir(), *(place.ca / "offline").iterdir()]
    assert len(keys) == 4
    for key in keys:
        assert key.read_bytes().splitlines()[1] not in written
    assert {p: p.read_bytes() for p in place.ca.rglob("*") if p.is_file()} == before


def test_a_second_run_renews_and_keeps_the_signing_key(place: pe.Place) -> None:
    (first,) = pe.enrol(["meter"], place)
    old = (place.out / "meter" / "provider.pem").read_bytes()
    (second,) = pe.enrol(["meter"], place)
    new = (place.out / "meter" / "provider.pem").read_bytes()
    assert old != new and second.signing_key == first.signing_key
    assert first.new_signing_key and not second.new_signing_key
    pair = place.out / "meter" / "provider.pem", place.out / "meter" / "provider.key"
    server_context(*pair, place.out / "meter" / "worker-ca.pem")  # the pair fits
    assert {p.name for p in (place.out / "meter").iterdir()} == FILES


def test_a_signing_key_of_the_vendor_is_kept_and_closed(place: pe.Place) -> None:
    target = place.out / "meter"
    target.mkdir(mode=0o755)
    pem = pki_cli._ed25519_pem()
    (target / "signing.key").write_bytes(pem)
    (target / "signing.key").chmod(0o644)
    (done,) = pe.enrol(["meter"], place)
    assert not done.new_signing_key
    assert (target / "signing.key").read_bytes() == pem
    assert _mode(target / "signing.key") == 0o600 and _mode(target) == 0o700


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("files", "ships with papaia Flow"),
        ("mqtt", "ships with papaia Flow"),
        ("schedule", "ships with papaia Flow"),
        ("sql", "ships with papaia Flow"),
        ("link", "link bridge"),
        ("my_addon", "link bridge"),
        ("gauge", "no network"),
        ("Meter", "no provider name"),
        ("../ca", "no provider name"),
        ("meter/x", "no provider name"),
        ("", "no provider name"),
        ("meter\n", "no provider name"),
        ("meter_", "DNS label"),
    ],
)
def test_other_names_are_refused_before_anything_is_written(
    place: pe.Place, name: str, reason: str
) -> None:
    known = json.loads(place.egress.read_text())
    known["providers"] |= {"mqtt": {}, "my_addon": {}, "meter_": {}, "link": {}, "schedule": {}}
    place.egress.write_text(json.dumps(known))
    with pytest.raises(pe.EnrolError, match=reason):
        pe.enrol(["meter", name], place, link_addon="My-Addon")
    assert list(place.out.iterdir()) == []


@pytest.mark.parametrize(
    "source",
    [
        f"{VOLUMES}/papaia-flow_flow-pki/_data",
        f"{VOLUMES}/papaia-flow_flow-pki/_data/ca",
        f"{VOLUMES}/papaia-flow_flow-pki/_data/provider-files",
        f"{VOLUMES}/papaia-flow_flow-files/_data/x",
        "/data/docker/volumes/other_volume/_data",
        VOLUMES,
        "/var/lib/docker",
        "/",
        "/srv/papaia/config/addons",
        "/srv/papaia/config/addons/papaia-flow",
        "/srv/papaia/config/addons/papaia-flow/providers",
    ],
)
def test_a_directory_of_flow_is_refused(place: pe.Place, source: str) -> None:
    _mounts(place, source)
    with pytest.raises(pe.EnrolError, match="directory of its own"):
        pe.enrol(["meter"], place)
    assert list(place.out.iterdir()) == []


@pytest.mark.parametrize("source", ["/srv/flow-ca", "/srv/flow-ca/ca", "/srv/flow-ca/x", "/srv"])
def test_the_volume_of_the_ca_is_known_wherever_it_lies(place: pe.Place, source: str) -> None:
    """A volume with ``driver_opts: device=/srv/flow-ca`` has no ``_data``."""
    _mounts(place, source, volume="/srv/flow-ca")
    with pytest.raises(pe.EnrolError, match="directory of its own"):
        pe.enrol(["meter"], place)
    _mounts(place, "/srv/flow-ca-providers", volume="/srv/flow-ca")
    assert pe.enrol(["meter"], place)


def test_the_root_of_a_file_system_is_refused_on_any_device(place: pe.Place) -> None:
    _mounts(place, "/")
    place.mounts.write_text(place.mounts.read_text().replace("31 21 8:1", "31 21 8:2"))
    with pytest.raises(pe.EnrolError, match="directory of its own"):
        pe.enrol(["meter"], place)


def test_a_folder_with_other_files_is_left_as_it_is(place: pe.Place) -> None:
    """The folder of an add-on that bears the provider's name, say."""
    folder = place.out / "meter"
    folder.mkdir(mode=0o755)
    (folder / ".env").write_text("SECRET=x")
    (folder / ".env").chmod(0o640)
    before = _tree(place)
    with pytest.raises(pe.EnrolError, match=r"holds other files"):
        pe.enrol(["my_scale", "meter"], place)
    assert _tree(place) == before  # nor is the first name begun


def test_what_a_broken_run_left_is_taken_over(place: pe.Place) -> None:
    folder = place.out / "meter"
    folder.mkdir()
    (folder / ".provider.key.new").write_bytes(b"half")
    pe.enrol(["meter"], place)
    assert {p.name for p in folder.iterdir()} == FILES


def test_a_drive_without_locks_is_named(place: pe.Place, monkeypatch: pytest.MonkeyPatch) -> None:
    def flock(_fd: int, _operation: int) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(fcntl, "flock", flock)
    with pytest.raises(pe.EnrolError, match="network drive"):
        pe.enrol(["meter"], place)
    assert list(place.out.iterdir()) == []


def test_a_second_run_at_the_same_time_is_refused(place: pe.Place) -> None:
    fd = os.open(place.out, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with pytest.raises(pe.EnrolError, match="another run"):
            pe.enrol(["meter"], place)
        assert list(place.out.iterdir()) == []
    finally:
        os.close(fd)
    assert pe.enrol(["meter"], place)


def test_the_directory_must_be_a_mount(place: pe.Place) -> None:
    place.mounts.write_text("21 20 0:50 / / ro - overlay overlay ro\n")
    with pytest.raises(pe.EnrolError, match="not mounted"):
        pe.enrol(["meter"], place)


@pytest.mark.parametrize("mode", [0o770, 0o777, 0o1777, 0o702])
def test_a_directory_others_may_write_is_refused(place: pe.Place, mode: int) -> None:
    place.out.chmod(mode)
    with pytest.raises(pe.EnrolError, match="chmod go-w"):
        pe.enrol(["meter"], place)
    assert list(place.out.iterdir()) == []


def test_links_are_never_followed(place: pe.Place, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (place.out / "meter").symlink_to(elsewhere)
    with pytest.raises(pe.EnrolError, match="no directory"):
        pe.enrol(["meter"], place)
    assert list(elsewhere.iterdir()) == []
    (place.out / "meter").unlink()
    (place.out / "meter").mkdir()
    victim = tmp_path / "victim"
    victim.write_bytes(b"untouched")
    for name in ("provider.pem", "provider.key", ".provider.key.new"):
        (place.out / "meter" / name).symlink_to(victim)
    pe.enrol(["meter"], place)
    assert victim.read_bytes() == b"untouched"
    assert not (place.out / "meter" / "provider.key").is_symlink()
    (place.out / "meter" / "signing.key").unlink()
    # A link to a valid key is not followed either.
    key = tmp_path / "other.key"
    key.write_bytes(pki_cli._ed25519_pem())
    (place.out / "meter" / "signing.key").symlink_to(key)
    before = _tree(place)
    with pytest.raises(pe.EnrolError, match=r"signing\.key"):
        pe.enrol(["meter"], place)
    assert _tree(place) == before


@pytest.mark.parametrize("content", [b"", b"no key", b"ec"])
def test_a_foreign_signing_key_is_refused_not_replaced(place: pe.Place, content: bytes) -> None:
    (place.out / "meter").mkdir(mode=0o755)
    body = pki_cli._p256_pem() if content == b"ec" else content
    (place.out / "meter" / "signing.key").write_bytes(body)
    with pytest.raises(pe.EnrolError, match=r"signing\.key"):
        pe.enrol(["meter"], place)
    assert (place.out / "meter" / "signing.key").read_bytes() == body
    assert {p.name for p in (place.out / "meter").iterdir()} == {"signing.key"}
    assert _mode(place.out / "meter") == 0o755  # refused, so not taken over


def test_the_command_names_the_next_step(
    place: pe.Place, capsys: pytest.CaptureFixture[str]
) -> None:
    env = {"FLOW_ENROL_PROVIDERS": "meter, my_scale", "FLOW_ENROL_DIR": OPERATOR}
    assert pe.main(env, place) == 0
    out = capsys.readouterr().out
    assert f"{OPERATOR}/meter" in out
    assert "--endpoint https://provider-meter:8443" in out
    assert "--endpoint https://provider-my-scale:8443" in out
    signing = (place.out / "meter" / "signing.key").read_bytes()
    key = serialization.load_pem_private_key(signing, None)
    assert f"--signing-key {public_key_text(key)}\n" in out  # type: ignore[arg-type]
    assert "PRIVATE KEY" not in out
    # What `flow-pki revoke` takes, should the certificate be withdrawn.
    cert = x509.load_pem_x509_certificate((place.out / "meter" / "provider.pem").read_bytes())
    assert f"serial {cert.serial_number:X}" in out


@pytest.mark.parametrize(
    ("env", "reason"),
    [
        ({}, "PAPAIA_FLOW_ENROL_PROVIDERS"),
        ({"FLOW_ENROL_PROVIDERS": "meter"}, "PAPAIA_FLOW_PROVIDER_DIR"),
        ({"FLOW_ENROL_PROVIDERS": "meter", "FLOW_ENROL_DIR": "rel"}, "absolute"),
        ({"FLOW_ENROL_PROVIDERS": "files", "FLOW_ENROL_DIR": OPERATOR}, "ships with"),
    ],
)
def test_the_command_refuses_with_a_reason(
    place: pe.Place, capsys: pytest.CaptureFixture[str], env: dict[str, str], reason: str
) -> None:
    assert pe.main(env, place) == 2
    assert reason in capsys.readouterr().err
    assert list(place.out.iterdir()) == []


def test_a_missing_ca_or_provider_list_is_a_reason_not_a_trace(
    place: pe.Place, capsys: pytest.CaptureFixture[str]
) -> None:
    env = {"FLOW_ENROL_PROVIDERS": "meter", "FLOW_ENROL_DIR": OPERATOR}
    place.egress.write_text("[]")
    assert pe.main(env, place) == 2
    place.egress.write_text(json.dumps({"providers": {"meter": {}}}))
    (place.ca / "keys" / "provider-ca").unlink()
    assert pe.main(env, place) == 2
    assert "Traceback" not in capsys.readouterr().err


def test_the_certificate_lives_as_long_as_every_leaf(place: pe.Place) -> None:
    (done,) = pe.enrol(["meter"], place)
    left = done.ends - dt.datetime.now(dt.UTC)
    assert dt.timedelta(days=pki.LEAF_DAYS - 1) < left <= dt.timedelta(days=pki.LEAF_DAYS)
