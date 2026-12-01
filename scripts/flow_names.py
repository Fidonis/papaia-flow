"""Print Flow's registered names of one kind for ``make check-names``.

The kit checks them against the platform's naming register (PLT-12, FLO-35);
the kit is a check tool here, so the names come from the services package.
"""

from __future__ import annotations

import sys

from papaia_flow_services import names

KINDS = {
    # The resource servers of the two surface audiences are clients of the
    # register too (bearer-only), created by the core's realm sync.
    "clients": (*names.CLIENTS, names.USE, names.ME),
    "scopes": names.SCOPES,
    "audiences": names.AUDIENCES,
    "roles": names.CATALOG_ROLES,
}


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in KINDS:
        print(f"usage: flow_names.py {'|'.join(KINDS)}", file=sys.stderr)  # noqa: T201
        return 2
    print(*KINDS[argv[0]])  # noqa: T201
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
