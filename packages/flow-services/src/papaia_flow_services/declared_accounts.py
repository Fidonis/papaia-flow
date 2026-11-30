"""Service accounts Flow declares in its manifest (PLT-15, FLO-28-A5; ADR 0169).

In the platform a service account exists because a manifest declares it:
the realm sync of the core creates exactly the accounts of
``exposes[].service_accounts`` (sicherheit 1.9, PLT-15-A1). Flow reads its
own manifest (``FLOW_MANIFEST``, mounted read-only) and accepts as the
identity of a workflow only an account declared there:

* ``GET /service-accounts`` offers only declared accounts;
* a draft, a submission or an activation naming another account is 403
  ``FLOW-SERVICE-ACCOUNT-UNDECLARED``;
* flow-control hands no token to a step of an undeclared account.

The account of the notifications (``svc-flow-notify``) reads preferences for
Flow itself; no workflow acts as it (ADR 0153), so it is never offered.

Outside the platform (the standalone edition) there is no manifest: the
edition's own set-up of the identity provider declares the accounts, and
:func:`from_env` gives None. With ``PAPAIA_MODE=suite`` the manifest is
required. The add-on sets ``FLOW_MANIFEST`` in every mode, so it always
enforces declared accounts.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

from papaia_flow_engine.run_identity import is_service_account
from papaia_flow_services.platform_audit import stack_mode
from papaia_flow_services.service_accounts import ServiceAccountError

MANIFEST_ENV = "FLOW_MANIFEST"
UNDECLARED = "FLOW-SERVICE-ACCOUNT-UNDECLARED"
# Accounts of Flow's own functions; no workflow acts as one of them.
RESERVED = frozenset({"svc-flow-notify"})
MANIFEST_MAX_BYTES = 1024 * 1024


@dataclass(frozen=True)
class DeclaredAccounts:
    accounts: frozenset[str]

    @classmethod
    def read(cls, path: Path) -> DeclaredAccounts:
        """The accounts of ``exposes[].service_accounts[].id`` of the manifest
        at ``path``; a manifest of another form is refused."""
        raw = path.read_bytes()
        if len(raw) > MANIFEST_MAX_BYTES:
            raise ValueError(f"{path}: manifest above {MANIFEST_MAX_BYTES} bytes")
        try:
            data = yaml.safe_load(raw)
        except yaml.YAMLError as exc:
            raise ValueError(f"{path}: manifest is no YAML") from exc
        entries = data.get("exposes", []) if isinstance(data, Mapping) else None
        if not isinstance(entries, list):
            raise ValueError(f"{path}: manifest without a list exposes")
        found: set[str] = set()
        for entry in entries:
            accounts = entry.get("service_accounts", []) if isinstance(entry, Mapping) else None
            if not isinstance(accounts, list):
                raise ValueError(f"{path}: manifest with service_accounts that is no list")
            for account in accounts:
                name = account.get("id") if isinstance(account, Mapping) else None
                if is_service_account(name) and name not in RESERVED:
                    found.add(str(name))
        return cls(frozenset(found))

    def check(self, account: str | None) -> None:
        """403 ``FLOW-SERVICE-ACCOUNT-UNDECLARED`` for an account the
        manifest does not declare; None (no account) passes."""
        if account is not None and account not in self.accounts:
            raise ServiceAccountError(UNDECLARED)

    def usable(self, accounts: Iterable[str]) -> frozenset[str]:
        """The declared ones of ``accounts``."""
        return frozenset(accounts) & self.accounts


def from_env(env: Mapping[str, str]) -> DeclaredAccounts | None:
    """The declaration of ``FLOW_MANIFEST``; None outside the platform. In
    the stack a missing manifest stops the start of the process."""
    path = env.get(MANIFEST_ENV, "").strip()
    if not path:
        if stack_mode(env):
            raise ValueError(f"in the stack {MANIFEST_ENV} names Flow's manifest (PLT-15)")
        return None
    return DeclaredAccounts.read(Path(path))
