"""``flow-provider-networks``: networks for providers that add-ons bring
(OP-108, SE-96, T-68; ADR 0101).

A provider of a customer add-on runs in its own compose project. Flow must
reach it, and it must reach nothing but Flow's worker, poller, ingress and
egress proxy. Flow therefore owns the network: this tool writes

* a compose override for Flow's add-on project
  (``$PAPAIA_CONFIG_DIR/overrides/addons/docker-compose.papaia-flow-providers.override.yml``;
  ``papaia-ctl addon start papaia-flow`` applies files of that name). It
  defines one network ``<prefix>-flow-p-<name>`` per provider, the prefix
  being ``${PAPAIA_PROJECT:-papaia}`` in the platform and
  ``--project-prefix`` elsewhere (ADR 0109): ``internal``, gateway mode
  ``isolated``, a fixed subnet. It attaches ``flow-worker``, ``flow-poller``, ``flow-ingress`` and
  ``flow-egress`` (at ``.10`` of the subnet). ``flow-control``, ``flow-api``
  and the database never join it (ADR 0038);
* the egress configuration with one listener per provider network,
  starting from the bundle's ``egress.json``. The override mounts it for
  ``flow-egress``; the provider has no targets until a connection is
  approved for it (T-06).

Flow's own fixed subnets derive from ``PAPAIA_FLOW_SUBNET_BASE`` (OPS-22,
:mod:`papaia_flow_services.subnet_base`); a provider subnet is checked
against them in the base of the installation (``--subnet-base``, else the
variable of the environment, else the default). The override keeps the
compose references, so compose resolves them with the same base.

The provider's own compose file names the network as ``external``, so its
add-on starts after Flow (``requires.addons: [papaia-flow]``). Membership
and isolation are checked on the host by ``flow-doctor``.
"""

from __future__ import annotations

import argparse
import copy
import ipaddress
import json
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from papaia_flow_services import subnet_base

PEERS = ("flow-worker", "flow-poller", "flow-ingress")
EGRESS = "flow-egress"
EGRESS_HOST = 10
EGRESS_TARGET = "/etc/flow/egress.json"
NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
# Room for the gateway, the proxy at .10 and the provider containers.
PREFIX_MIN, PREFIX_MAX = 16, 28
OVERRIDE_NAME = "docker-compose.papaia-flow-providers.override.yml"
# The compose project of the platform names the networks (ADR 0101).
DEFAULT_PREFIX = "${PAPAIA_PROJECT:-papaia}"
# A project name, or a compose variable with a default project name.
_PREFIX = re.compile(
    r"[a-z0-9][a-z0-9_-]{0,62}|\$\{[A-Z][A-Z0-9_]{0,63}:-[a-z0-9][a-z0-9_-]{0,62}\}"
)


class NetworkError(ValueError):
    """A provider network that is not written."""


@dataclass(frozen=True)
class AddonProvider:
    name: str
    subnet: ipaddress.IPv4Network

    @property
    def network(self) -> str:
        return f"flow-p-{self.name}"

    @property
    def egress_address(self) -> str:
        return str(self.subnet.network_address + EGRESS_HOST)

    @classmethod
    def parse(cls, text: str) -> AddonProvider:
        """``<name>=<IPv4 subnet>``."""
        name, sep, net = text.partition("=")
        if not sep or not NAME.match(name):
            raise NetworkError(f"{text!r}: expected <provider name>=<subnet>")
        try:
            subnet = ipaddress.IPv4Network(net, strict=True)
        except ValueError as exc:
            raise NetworkError(f"{text!r}: {exc}") from exc
        if not subnet.is_private or not PREFIX_MIN <= subnet.prefixlen <= PREFIX_MAX:
            raise NetworkError(
                f"{text!r}: a private IPv4 subnet from /{PREFIX_MIN} to /{PREFIX_MAX}"
            )
        return cls(name, subnet)


def _subnets(compose: dict[str, Any], env: Mapping[str, str]) -> dict[str, ipaddress.IPv4Network]:
    found = {}
    for key, net in (compose.get("networks") or {}).items():
        for cfg in ((net or {}).get("ipam") or {}).get("config") or []:
            if "subnet" in cfg:
                found[key] = ipaddress.IPv4Network(subnet_base.interpolate(str(cfg["subnet"]), env))
    return found


def _service_networks(compose: dict[str, Any], service: str) -> dict[str, Any]:
    nets = (compose["services"][service] or {}).get("networks") or {}
    if isinstance(nets, list):
        return {n: {} for n in nets}
    return {n: (v or {}) for n, v in nets.items()}


def check(
    compose: dict[str, Any],
    providers: list[AddonProvider],
    env: Mapping[str, str] | None = None,
) -> None:
    """Refuse names and subnets that collide with Flow's networks (in the
    subnet base of ``env``) or each other, and a compose file without the
    services to attach."""
    for service in (*PEERS, EGRESS):
        if service not in (compose.get("services") or {}):
            raise NetworkError(f"Flow's compose file has no service {service}")
    taken = _subnets(compose, env or {})
    names = set(compose.get("networks") or {})
    seen: dict[str, ipaddress.IPv4Network] = {}
    for p in providers:
        if p.network in names or p.name in seen:
            raise NetworkError(f"provider {p.name}: network {p.network} exists already")
        for other, subnet in {**taken, **{f"flow-p-{k}": v for k, v in seen.items()}}.items():
            if p.subnet.overlaps(subnet):
                raise NetworkError(f"provider {p.name}: {p.subnet} overlaps {other} ({subnet})")
        seen[p.name] = p.subnet


def override(
    compose: dict[str, Any],
    providers: list[AddonProvider],
    egress_file: str,
    prefix: str = DEFAULT_PREFIX,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """The compose override for Flow's add-on project."""
    if not _PREFIX.fullmatch(prefix):
        raise NetworkError(f"project prefix {prefix!r}: a project name or ${{VAR:-name}}")
    check(compose, providers, env)
    services: dict[str, Any] = {}
    # A compose override replaces a service's network list, so the
    # networks the service already has are repeated.
    for service in PEERS:
        nets = _service_networks(compose, service)
        nets.update({p.network: {} for p in providers})
        services[service] = {"networks": nets}
    egress = _service_networks(compose, EGRESS)
    egress.update({p.network: {"ipv4_address": p.egress_address} for p in providers})
    services[EGRESS] = {
        "networks": egress,
        "volumes": [
            {"type": "bind", "source": egress_file, "target": EGRESS_TARGET, "read_only": True}
        ],
    }
    networks = {
        p.network: {
            "name": f"{prefix}-{p.network}",
            "internal": True,
            "driver_opts": {
                "com.docker.network.bridge.gateway_mode_ipv4": "isolated",
                "com.docker.network.bridge.gateway_mode_ipv6": "isolated",
            },
            "ipam": {"config": [{"subnet": str(p.subnet)}]},
            "labels": {"de.fidonis.flow.provider": p.name, "de.fidonis.flow.trust": "operator"},
        }
        for p in providers
    }
    return {"services": services, "networks": networks}


def egress_config(base: dict[str, Any], providers: list[AddonProvider]) -> dict[str, Any]:
    """The bundle's egress configuration plus one listener per provider
    network, with no static target (targets come from approved connections)."""
    out = copy.deepcopy(base)
    out.setdefault("provider_subnets", [])
    out.setdefault("providers", {})
    for p in providers:
        if p.name in out["providers"]:
            raise NetworkError(f"provider {p.name} is in the egress configuration already")
        out["provider_subnets"].append(str(p.subnet))
        out["providers"][p.name] = {"listen": p.egress_address, "connect": [], "forwards": []}
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="flow-provider-networks", description=__doc__)
    parser.add_argument("--compose", type=Path, required=True, help="Flow's docker-compose.yml")
    parser.add_argument("--egress", type=Path, required=True, help="the bundle's egress.json")
    parser.add_argument(
        "--provider", action="append", default=[], help="<name>=<subnet>, once per provider"
    )
    parser.add_argument("--override-out", type=Path, required=True)
    parser.add_argument(
        "--project-prefix",
        default=DEFAULT_PREFIX,
        help="prefix of the network names: the compose project (default: the platform's)",
    )
    parser.add_argument(
        "--subnet-base",
        default=os.environ.get(subnet_base.VARIABLE),
        help=f"{subnet_base.VARIABLE} of the installation, e.g. 10.231 (default: the"
        " environment, else the bundle's default)",
    )
    parser.add_argument("--egress-out", type=Path, required=True)
    parser.add_argument(
        "--egress-source",
        default="${PAPAIA_CONFIG_DIR:?set in .env}/addons/papaia-flow/egress.json",
        help="path of the egress file as flow-egress mounts it",
    )
    args = parser.parse_args(argv)
    try:
        providers = [AddonProvider.parse(t) for t in args.provider]
        compose = yaml.safe_load(args.compose.read_text("utf-8"))
        base = json.loads(args.egress.read_text("utf-8"))
        env = {} if args.subnet_base is None else {subnet_base.VARIABLE: args.subnet_base}
        doc = override(compose, providers, args.egress_source, args.project_prefix, env)
        egress = egress_config(base, providers)
    except (NetworkError, OSError, ValueError) as exc:
        print(f"ERROR {exc}", file=sys.stderr)  # noqa: T201
        return 2
    if not providers:
        args.override_out.unlink(missing_ok=True)
        print("no provider: override removed")  # noqa: T201
        return 0
    args.override_out.write_text(
        "# Written by flow-provider-networks (ADR 0101); do not edit.\n"
        + yaml.safe_dump(doc, sort_keys=False),
        "utf-8",
    )
    args.egress_out.write_text(json.dumps(egress, indent=2) + "\n", "utf-8")
    for p in providers:
        print(f"OK    {p.name}: {p.network} {p.subnet}, flow-egress at {p.egress_address}")  # noqa: T201
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
