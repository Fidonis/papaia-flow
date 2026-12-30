"""``flow-provider-enrol``: the identity of a provider an add-on brings
(OP-108, SE-91, P-35; ADR 0231).

The action ``enrol-provider`` of the add-on bundle runs it once per provider
and again before the certificate ends. For every name in
``FLOW_ENROL_PROVIDERS`` it writes, into ``<directory>/<name>``, exactly the
files the provider template reads:

* ``provider.pem``, ``provider.key``: certificate and key from the Flow CA;
* ``worker-ca.pem``, ``service-ca.pem``: the CAs of the callers and of
  flow-ingress (certificates only);
* ``signing.key``: the Ed25519 key the provider signs deliveries with (scheme
  ``v1a``). Made once; a key that lies there already is kept, so a vendor
  can bring one, and a renewal needs no new registration.

The directory belongs to uid 10001, the user of the provider, mode 0700.

Of the CA only the key of the provider intermediate is mounted; it is read
here and never written. Refused, before anything is
written: a shipped provider and the provider of the link bridge
(``flow-pki-init`` keeps those), a provider without a network of its own
(``flow-provider-networks``, ADR 0101), a target in or above a Docker volume,
the volume of the CA wherever it lies, the folder with the configuration of the
add-ons or Flow's own, which Flow's services mount, the root of a file system,
a target others may write, and a folder of the provider's name that holds
anything but these files. Links in the target are never followed. One run at a
time writes to a target.

Every run renews every name. A name taken off the list keeps its certificate
until the end or until ``flow-pki revoke``.

The process runs without a network, as root with ``CHOWN`` and
``DAC_OVERRIDE`` only: the CA key is root's, and the files go to another user.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from papaia_flow_contract import pki
from papaia_flow_contract.signing import public_key_text
from papaia_flow_services.pki_cli import _authority, _ed25519_pem
from papaia_flow_services.provider_host import SHIPPED
from papaia_flow_services.provider_networks import NAME

PROVIDER_UID = 10001
KEY_MAX = 16384
LINK_PROVIDER = "link"
_VOLUME = re.compile(r"/volumes/[^/]+/_data(/|$)")
# The folder with the configuration of every add-on, and Flow's own in it.
_CONFIG = re.compile(r"/addons(/papaia-flow(/.*)?)?$")
CA_CERT = "provider-ca.pem"
# What the provider reads, in the order it is written.
FILES = {
    "signing.key": 0o600,
    "worker-ca.pem": 0o644,
    "service-ca.pem": 0o644,
    "provider.key": 0o600,
    "provider.pem": 0o644,
}
_OCTAL = re.compile(r"\\([0-7]{3})")
_MOUNT_FIELDS = 5


class EnrolError(ValueError):
    """An enrolment that is refused; nothing is issued."""


@dataclass(frozen=True)
class Place:
    """Where the container of the action has its mounts."""

    ca: Path = Path("/run/flow-ca")
    out: Path = Path("/run/flow-providers")
    # The provider list of flow-provider-networks and the one of the bundle.
    egress: Path = Path("/etc/flow/providers/egress.json")
    bundle: Path = Path("/etc/flow/egress.json")
    mounts: Path = Path("/proc/self/mountinfo")
    owner: tuple[int, int] = (PROVIDER_UID, PROVIDER_UID)


@dataclass(frozen=True)
class Enrolled:
    name: str
    ends: dt.datetime
    serial: int
    signing_key: str
    new_signing_key: bool


def _providers(path: Path) -> set[str]:
    try:
        found = json.loads(path.read_text("utf-8")).get("providers", {})
        return {str(name) for name in found}
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        raise EnrolError(f"the provider list {path} cannot be read ({type(exc).__name__})") from exc


def link_provider(addon: str) -> str:
    """The provider name ``flow-pki-init`` derives from ``FLOW_LINK_ADDON``."""
    return re.sub(r"[^a-z0-9_]", "_", addon.lower())


def check_name(name: str, place: Place, link_addon: str = "") -> None:
    if not NAME.fullmatch(name):
        raise EnrolError(f"{name!r} is no provider name")
    if name in SHIPPED or name in _providers(place.bundle):
        raise EnrolError(f"{name} ships with papaia Flow, which keeps its certificate itself")
    if name == LINK_PROVIDER or (link_addon and name == link_provider(link_addon)):
        raise EnrolError(f"{name} is the provider of the link bridge of papaia Flow")
    try:
        pki.provider_dns(name)
    except ValueError as exc:
        raise EnrolError(str(exc)) from exc
    if name not in _providers(place.egress):
        raise EnrolError(
            f"{name} has no network in Flow; run flow-provider-networks with"
            f" --provider {name}=<subnet> first (ADR 0101)"
        )


def _mount(mounts: str, point: Path) -> tuple[str, str] | None:
    """Device and path inside its file system of what is mounted at ``point``."""
    found = None
    for line in mounts.splitlines():
        fields = line.split(" ")
        if len(fields) < _MOUNT_FIELDS:
            continue
        root, at = (_OCTAL.sub(lambda m: chr(int(m[1], 8)), f) for f in fields[3:5])
        if at == str(point):
            found = (fields[2], root)
    return found


def _within(path: str, parent: str) -> bool:
    return path == parent or path.startswith(parent.rstrip("/") + "/")


def check_target(place: Place) -> None:
    """The directory is one of the operator, and only its owner writes it.
    The kernel names the source of the mount, links on the host resolved."""
    mounts = place.mounts.read_text("utf-8")
    out, ca = _mount(mounts, place.out), _mount(mounts, place.ca / CA_CERT)
    if out is None or ca is None:
        raise EnrolError("the directory for the providers or the CA is not mounted")
    # The volume of the CA, wherever its driver options put it: the folder
    # above ``ca/provider-ca.pem``. A target inside it or above it is refused.
    volume = os.path.dirname(os.path.dirname(ca[1]))
    shared = ca[0] == out[0] and (_within(out[1], volume) or _within(volume, out[1]))
    if out[1] == "/" or shared or _VOLUME.search(out[1]) or _CONFIG.search(out[1]):
        raise EnrolError(
            "PAPAIA_FLOW_PROVIDER_DIR must be a directory of its own: no root of a file system,"
            " nothing in or above a volume of Docker, not the folder with the configuration of the"
            " add-ons and not that of papaia-flow"
        )
    if place.out.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise EnrolError(
            "others may write to the directory PAPAIA_FLOW_PROVIDER_DIR names; chmod go-w it"
        )


def _write(directory: int, name: str, data: bytes, mode: int, owner: tuple[int, int]) -> None:
    """A new file moved over the old name; a link at either name is replaced."""
    staged = f".{name}.new"
    with contextlib.suppress(FileNotFoundError):
        os.unlink(staged, dir_fd=directory)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(staged, flags, 0o600, dir_fd=directory)
    with os.fdopen(fd, "wb") as out:
        out.write(data)
        out.flush()
        os.fchmod(fd, mode)
        os.fchown(fd, *owner)
        os.fsync(fd)
    os.rename(staged, name, src_dir_fd=directory, dst_dir_fd=directory)


def _public_key(pem: bytes) -> str:
    try:
        key = serialization.load_pem_private_key(pem, None)
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        raise EnrolError("signing.key of the provider is no private key without password") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise EnrolError("signing.key of the provider is no Ed25519 key")
    return public_key_text(key)


def _kept_signing_key(directory: int) -> bytes | None:
    try:
        fd = os.open("signing.key", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise EnrolError("signing.key of the provider is a link or cannot be read") from exc
    with os.fdopen(fd, "rb") as found:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise EnrolError("signing.key of the provider is no file")
        return found.read(KEY_MAX + 1)


def check_folder(parent: int, name: str) -> None:
    """A folder that is there already is one of an earlier run, or empty: it
    is handed to another user, so nobody else's files may be in it. Changes
    nothing."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise EnrolError(f"{name} in the directory for the providers is no directory") from exc
    try:
        if set(os.listdir(fd)) - set(FILES) - {f".{file}.new" for file in FILES}:
            raise EnrolError(
                f"the folder {name} in the directory for the providers holds other files;"
                " it is left as it is"
            )
        kept = _kept_signing_key(fd)
        if kept is not None:
            _public_key(kept)
    finally:
        os.close(fd)


def _enrol(name: str, authority: pki.Authority, place: Place, parent: int) -> Enrolled:
    check_folder(parent, name)
    with contextlib.suppress(FileExistsError):
        os.mkdir(name, 0o700, dir_fd=parent)
    directory = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        # Changing the mode takes the owner: this process first, the provider last.
        os.fchown(directory, os.geteuid(), -1)
        os.fchmod(directory, 0o700)
        os.fchown(directory, *place.owner)
        kept = _kept_signing_key(directory)
        pem = _ed25519_pem() if kept is None else kept
        public = _public_key(pem)
        issued = authority.issue_provider(name)
        content = {
            "signing.key": pem,
            "worker-ca.pem": (place.ca / "worker-ca.pem").read_bytes(),
            "service-ca.pem": (place.ca / "service-ca.pem").read_bytes(),
            "provider.key": issued.key_pem,
            "provider.pem": issued.cert_pem,
        }
        for file, mode in FILES.items():
            _write(directory, file, content[file], mode, place.owner)
    finally:
        os.close(directory)
    return Enrolled(name, issued.cert.not_valid_after_utc, issued.serial, public, kept is None)


def enrol(names: list[str], place: Place, link_addon: str = "") -> list[Enrolled]:
    """Issue for every name; all of them are checked before the first one."""
    names = list(dict.fromkeys(names))
    for name in names:
        check_name(name, place, link_addon)
    check_target(place)
    try:
        authority = _authority(place.ca, "provider")
    except (OSError, ValueError) as exc:
        raise EnrolError("the CA of papaia Flow is not there; start papaia-flow first") from exc
    parent = os.open(place.out, os.O_RDONLY | os.O_DIRECTORY)
    try:
        # Held until the directory is closed; no file is left behind.
        try:
            fcntl.flock(parent, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise EnrolError("another run writes to this directory; try again after it") from exc
        except OSError as exc:
            raise EnrolError(
                "the directory PAPAIA_FLOW_PROVIDER_DIR names cannot be locked"
                f" ({exc.strerror}); use a local disk, not a network drive"
            ) from exc
        for name in names:
            check_folder(parent, name)
        return [_enrol(name, authority, place, parent) for name in names]
    finally:
        os.close(parent)


def main(env: Mapping[str, str] | None = None, place: Place | None = None) -> int:
    env = os.environ if env is None else env
    names = [n.strip() for n in env.get("FLOW_ENROL_PROVIDERS", "").split(",") if n.strip()]
    directory = env.get("FLOW_ENROL_DIR", "")
    try:
        if not names:
            raise EnrolError(
                "name the providers in PAPAIA_FLOW_ENROL_PROVIDERS (.env of the add-on)"
            )
        if not directory.startswith("/"):
            raise EnrolError(
                "PAPAIA_FLOW_PROVIDER_DIR (.env of the add-on) must name a directory of the host"
                " by its absolute path"
            )
        done = enrol(names, place or Place(), env.get("FLOW_LINK_ADDON", ""))
    except (EnrolError, OSError) as exc:
        print(f"ERROR {exc}", file=sys.stderr)  # noqa: T201
        return 2
    for one in done:
        host = f"provider-{one.name.replace('_', '-')}"
        kind = "new signing key" if one.new_signing_key else "signing key kept"
        print(  # noqa: T201
            f"OK    {one.name}: {directory.rstrip('/')}/{one.name},"
            f" certificate until {one.ends:%Y-%m-%d}, serial {one.serial:X}, {kind}\n"
            f"      register with: --endpoint https://{host}:8443 --signing-key {one.signing_key}\n"
            "      after a renewal: stop and start the add-on of the provider"
        )
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
