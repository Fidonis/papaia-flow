"""``flow-pki``: the Flow CA on the command line (OP-114, P-35; ADR 0034).

``flow-pki init DIR`` creates the root and the intermediates ``provider``,
``worker`` and ``service``. The root key is written to ``DIR/offline/`` and
must be moved off the host; it is only needed to create intermediates. The
intermediate keys go to ``DIR/keys/`` (mode 0600), never into a database or
a restore point.

``flow-pki issue provider ID``, ``issue worker POOL ID``, ``issue server
NAME...`` and ``issue client SERVICE`` (client certificate of a Flow service
towards ``flow-control``, ADR 0044) write ``<name>.pem`` and ``<name>.key`` to ``--out``.
``flow-pki keys OUT`` writes the keys of ``flow-control`` and ``flow-ingress``.
``flow-pki idp-identity IDENTITY --out DIR`` writes the own ``private_key_jwt``
key of one service identity at the IdP (``IDENTITY.pem`` and its public
``IDENTITY-jwks.json``; ADR 0057); an existing key is kept.
``flow-pki idp-account ACCOUNT --from FILE --out DIR`` takes the key of a
service account the core keeps (``svc-<module>-<purpose>``, ``private_key_jwt``
on P-256) into ``DIR`` under the ``kid`` the core registers, its RFC 7638
thumbprint; without ``FILE`` an old copy is removed (ADR 0153).
``flow-pki revoke SERIAL`` adds a serial to ``DIR/revoked.txt``, the list
every listener reads. ``flow-pki check CERT`` exits 3 when the certificate
is due for renewal (two thirds of its lifetime, P-35).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
from collections.abc import Callable
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from papaia_flow_contract import pki
from papaia_flow_contract.context import ContextAssertions, jwk_thumbprint


def _authority(directory: Path, role: str) -> pki.Authority:
    store = pki.DirectoryKeyStore(directory / "keys")
    cert = (directory / f"{role}-ca.pem").read_bytes()
    return pki.Authority.load(cert, store.get(f"{role}-ca"))


def init(directory: Path) -> None:
    if (directory / "root-ca.pem").exists():
        raise SystemExit(f"{directory} already holds a CA")
    directory.mkdir(parents=True, exist_ok=True)
    root = pki.Authority.create_root()
    (directory / "root-ca.pem").write_bytes(root.cert_pem)
    pki.DirectoryKeyStore(directory / "offline").put("root-ca", root.key_pem)
    store = pki.DirectoryKeyStore(directory / "keys")
    for role in pki.ROLES:
        ca = root.intermediate(role)
        (directory / f"{role}-ca.pem").write_bytes(ca.cert_pem)
        store.put(f"{role}-ca", ca.key_pem)
    pki.write_revocations(directory / "revoked.txt", set())


def issue(directory: Path, kind: str, args: list[str], out: Path, days: float) -> str:
    if kind == "provider" and len(args) == 1:
        issued = _authority(directory, "provider").issue_provider(args[0], days=days)
        name = f"provider-{args[0]}"
    elif kind == "worker" and len(args) == 2:  # noqa: PLR2004
        issued = _authority(directory, "worker").issue_worker(args[0], args[1], days=days)
        name = f"worker-{args[0]}-{args[1]}"
    elif kind == "server" and args:
        issued = _authority(directory, "service").issue_server(args, days=days)
        name = f"server-{args[0]}"
    elif kind == "client" and len(args) == 1:
        issued = _authority(directory, "service").issue_service_client(args[0], days=days)
        name = f"client-{args[0]}"
    else:
        raise SystemExit(
            "usage: issue provider ID | worker POOL ID | server NAME... | client SERVICE"
        )
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{name}.pem").write_bytes(issued.cert_pem)
    fd = os.open(out / f"{name}.key", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(issued.key_pem)
    return name


def _ed25519_pem() -> bytes:
    return Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def _p256_pem() -> bytes:
    return ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


# ES256 keys of flow-control and the kid their public JWKS carries: the
# context assertion (SE-06) and the client key of ``flow`` at the IdP
# (private_key_jwt, SE-52); ADR 0056.
P256_KEYS = {"context": "flow-context-1", "idp-client": "flow-idp-1"}


def keys(out: Path) -> list[str]:
    """Keys of flow-control and flow-ingress: lease proofs, artifacts, the
    context assertion and the IdP client key (with their public JWKS), the
    anchor key of the governance chain, the pseudonym key (SE-60, SE-61) and
    the first master key of the secret store (SE-21).

    Existing files are kept, so a restart does not invalidate running leases.
    """
    out.mkdir(parents=True, exist_ok=True)
    written = []
    material: dict[str, Callable[[], bytes]] = {
        "proof.key": lambda: secrets.token_bytes(32),
        "artifact.key": lambda: secrets.token_bytes(32),
        "context.pem": _p256_pem,
        "idp-client.pem": _p256_pem,
        "governance.pem": _ed25519_pem,
        "pseudonym.key": lambda: secrets.token_bytes(32),
        # First master key of the built-in secret store (ADR 0051).
        "secret-master-1.key": lambda: secrets.token_bytes(32),
        # Signing key of bundles, apart from the anchor key (ADR 0114, ADR 0118).
        "export.pem": _ed25519_pem,
    }
    for name, make in material.items():
        path = out / name
        if path.exists():
            continue
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(make())
        written.append(name)
    for name, kid in P256_KEYS.items():
        key = serialization.load_pem_private_key((out / f"{name}.pem").read_bytes(), None)
        assert isinstance(key, ec.EllipticCurvePrivateKey)  # noqa: S101 - written above
        jwks = ContextAssertions(key, kid, "", "").jwks()
        (out / f"{name}-jwks.json").write_text(json.dumps(jwks), "utf-8")
    return written


IDENTITY_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")


def idp_identity(out: Path, identity: str) -> bool:
    """Own ``private_key_jwt`` key of a service identity (ADR 0057).

    Returns ``True`` when a key was written. The ``kid`` carries the RFC 7638
    thumbprint, so a rotated key gets a new ``kid``."""
    if not IDENTITY_RE.fullmatch(identity):
        raise ValueError(f"identity {identity!r}: lower case letters, digits, '.', '_', '-'")
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{identity}.pem"
    written = False
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(_p256_pem())
        written = True
    key = serialization.load_pem_private_key(path.read_bytes(), None)
    assert isinstance(key, ec.EllipticCurvePrivateKey)  # noqa: S101 - written above
    thumb = jwk_thumbprint(ContextAssertions(key, "", "", "").jwks()["keys"][0])
    jwks = ContextAssertions(key, f"{identity}-{thumb[:16]}", "", "").jwks()
    (out / f"{identity}-jwks.json").write_text(json.dumps(jwks), "utf-8")
    return written


ACCOUNT_RE = re.compile(r"svc-[a-z][a-z0-9]*-[a-z0-9]+(?:-[a-z0-9]+)*")
_ACCOUNT_KEY_MAX = 16384


def idp_account(out: Path, account: str, source: Path) -> bool:
    """The key of a service account of the core (ADR 0153), copied from the
    configuration directory of the core into ``out``.

    The core registers the public key under its RFC 7638 thumbprint, so the
    ``kid`` here is the thumbprint itself. The copy follows the file of the
    core on every start (a rotation by the core takes effect then); without
    that file no copy is left. Returns ``True`` when a key was written."""
    if not ACCOUNT_RE.fullmatch(account) or len(account) > 64:  # noqa: PLR2004
        raise ValueError(f"account {account!r}: a service account svc-<module>-<purpose>")
    pem, jwks = out / f"{account}.pem", out / f"{account}-jwks.json"
    if not source.is_file():
        pem.unlink(missing_ok=True)
        jwks.unlink(missing_ok=True)
        return False
    data = source.read_bytes()
    if len(data) > _ACCOUNT_KEY_MAX:
        raise ValueError(f"{source}: not a private key of a service account")
    key = serialization.load_pem_private_key(data, None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        raise ValueError(f"{source}: expected a P-256 private key")
    out.mkdir(parents=True, exist_ok=True)
    thumb = jwk_thumbprint(ContextAssertions(key, "", "", "").jwks()["keys"][0])
    body = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    staged = out / f".{account}.pem.new"
    staged.unlink(missing_ok=True)
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(body)
    staged.replace(pem)
    jwks.write_text(json.dumps(ContextAssertions(key, thumb, "", "").jwks()), "utf-8")
    return True


def revoke(directory: Path, serial: int) -> None:
    listing = directory / "revoked.txt"
    current = (
        {int(s, 16) for s in listing.read_text("ascii").split()} if listing.exists() else set()
    )
    pki.write_revocations(listing, current | {serial})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="flow-pki", description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_init = sub.add_parser("init")
    p_init.add_argument("dir", type=Path)
    p_issue = sub.add_parser("issue")
    p_issue.add_argument("kind", choices=["provider", "worker", "server", "client"])
    p_issue.add_argument("args", nargs="+")
    p_issue.add_argument("--dir", type=Path, required=True)
    p_issue.add_argument("--out", type=Path, required=True)
    p_issue.add_argument("--days", type=float, default=pki.LEAF_DAYS)
    p_revoke = sub.add_parser("revoke")
    p_revoke.add_argument("serial")
    p_revoke.add_argument("--dir", type=Path, required=True)
    p_keys = sub.add_parser("keys")
    p_keys.add_argument("out", type=Path)
    p_ident = sub.add_parser("idp-identity")
    p_ident.add_argument("identity")
    p_ident.add_argument("--out", type=Path, required=True)
    p_account = sub.add_parser("idp-account")
    p_account.add_argument("account")
    p_account.add_argument("--from", dest="source", type=Path, required=True)
    p_account.add_argument("--out", type=Path, required=True)
    p_check = sub.add_parser("check")
    p_check.add_argument("cert", type=Path)
    ns = parser.parse_args(argv)
    if ns.command == "init":
        init(ns.dir)
    elif ns.command == "issue":
        print(issue(ns.dir, ns.kind, ns.args, ns.out, ns.days))  # noqa: T201
    elif ns.command == "keys":
        print(" ".join(keys(ns.out)))  # noqa: T201
    elif ns.command == "idp-identity":
        print("written" if idp_identity(ns.out, ns.identity) else "kept")  # noqa: T201
    elif ns.command == "idp-account":
        print("written" if idp_account(ns.out, ns.account, ns.source) else "absent")  # noqa: T201
    elif ns.command == "revoke":
        revoke(ns.dir, int(ns.serial, 16))
    elif pki.needs_renewal(ns.cert.read_bytes()):
        print(f"{ns.cert}: renew now (P-35)")  # noqa: T201
        return 3
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
