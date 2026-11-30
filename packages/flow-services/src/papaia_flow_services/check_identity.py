"""Check persons and check accounts of the smoke test (FLO-20, BE-33).

The smoke test signs in three persons who exist for it only. With the
bundled identity provider they are created for the run in the realm group
``flow-check`` and removed at its end; with an external issuer they are
three accounts of the operator, named in ``FLOW_CHECK_ACCOUNTS`` (user
names, comma separated; written by ``flowctl check-accounts``). Either way
they get the check grant only: the group :data:`CHECK_GROUP` and nothing
else, no realm role, no binding of their own, no share, no right of use. The
access migration gives that group the check grant (``flow_access.check_grants``)
in every environment: it opens the check folder and nothing else (ADR 0176);
no binding names the check folder. Nobody else carries the group, whatever a
token says.

A submits, B takes the reviewer slot. The third, C (:func:`owner_of`), holds
the one designation the check folder allows: ``data_owner`` on the check
folder, written and revoked by the reconciliation of flow-control (ADR 0176,
addendum of 2026-11-24), so the example workflow of level H passes four eyes
and the data owner slot without any rule of separation of duties relaxed.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

CHECK_GROUP = "/flow-check"
ACCOUNTS_ENV = "FLOW_CHECK_ACCOUNTS"
ACCOUNTS = 3
# The user name of the third check person of the bundled identity provider.
BUNDLED_OWNER = "flow-check-3"
_ACCOUNT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$")


def _accounts(env: Mapping[str, str]) -> list[str]:
    text = env.get(ACCOUNTS_ENV, "").strip()
    if not text:
        return []
    names = text.split(",")
    if (
        len(names) != ACCOUNTS
        or len(set(names)) != len(names)
        or not all(_ACCOUNT.fullmatch(n) for n in names)
    ):
        raise ValueError(
            f"{ACCOUNTS_ENV} names exactly {ACCOUNTS} different user names, comma separated"
        )
    return names


def accounts_in_order(env: Mapping[str, str]) -> list[str]:
    """The user names of the check accounts as A, B and C; empty when none is
    named. A malformed list raises ``ValueError``."""
    return _accounts(env)


def accounts_of(env: Mapping[str, str]) -> frozenset[str]:
    """The user names of the check accounts; a malformed list refuses the start."""
    return frozenset(_accounts(env))


def owner_of(env: Mapping[str, str]) -> str:
    """The user name of check identity C, the data owner of the check folder:
    the third check account with an external issuer, else ``flow-check-3``
    of the bundled identity provider."""
    names = _accounts(env)
    return names[-1] if names else BUNDLED_OWNER
