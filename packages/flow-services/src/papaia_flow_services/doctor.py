"""``flow-doctor``: is egress enforced for every provider? (OP-86, T-68, B-15)

Runs on the Docker host against a Compose project. Errors:

* ``flow-egress`` is not running (no enforced exit at all);
* a provider container is attached to more than one network;
* a provider network is not ``internal``;
* a provider network gives the Docker host an address (gateway mode not
  ``isolated``): the host and every service listening on it is reachable;
* a provider network has members other than the provider, ``flow-egress``
  and containers labelled ``de.fidonis.flow.role`` ``worker``, ``ingress``,
  ``poller`` or ``metrics``; the first three speak only mTLS with the Flow
  CA and refuse provider certificates where a provider must not call
  (ADR 0036); ``metrics`` is flow-prometheus, which only scrapes and
  listens on its own loopback (ADR 0098). ``flow-control`` holds the
  database connection and is never a member (ADR 0038). One exception, on
  the network of Flow's own link bridge only: the core's TLS bridges of the
  search server and of the ingester, the compose services ``qdrant-mcp-tls``
  and ``qdrant-ingest-tls`` of another project, which the bridge calls
  directly with the platform CA (ADR 0198, amendments); a container that only
  carries such a name, or such a service on any other provider network, still
  counts as another member;
* the provider container has an IPv4 or IPv6 default route.

Providers of add-ons (OP-108, ADR 0101) run in compose projects of their
own. Every running container with the label ``de.fidonis.flow.provider`` is
checked the same way; only containers of Flow's own project count as
``flow-egress``, worker, ingress or poller, whatever labels another project
sets. In addition:

* a provider of another project must carry the trust label ``operator``
  (only Flow's own providers are ``platform``);
* its network must hold a Flow worker, poller or ingress (warning: Flow
  cannot reach the provider; run ``flow-provider-networks``);
* it may have one second network to the services of its own add-on, such as
  a database (ADR 0229). The label ``de.fidonis.flow.network`` of that network
  must name the provider; it must be an ``internal`` bridge with an isolated
  gateway (IPv4, and IPv6 when it is on) and no named bridge of the host.
  Every other member must be a running container of the provider's own compose
  project and no provider; Flow's containers, whatever their role, are errors
  there, and so is a member that cannot be attributed. "The provider's own
  project" keeps the core and other add-ons off only because the core refuses
  an add-on whose compose project is the core's or another add-on's
  (``papaia-ctl``, ``tools/lib/cli_addon.py``). A provider in Flow's project,
  or in the core's where the names of the networks tell it, gets no second
  network.

A container or network that vanishes while it is read is looked at once more;
then the check fails instead of reporting on half of what runs.

Warnings (no effect on the exit code): a provider container sets
``FLOW_CONTEXT_MODE`` to ``log`` or ``off``. An OIDC resource then accepts a
call without a valid context assertion (ADR 0056); the default is
``enforce``. From the second network of an add-on's provider a container of the add-on
is reached, directly or over further networks of the add-on, that also stands
on a network outside: one that misses a rule of the second network or that
other projects share. It could pass calls of the provider on, so the report
then says "network rules met" instead of "egress enforced" (ADR 0229). The
certificate of an add-on's provider ends within 14 days or has ended, cannot
be read, or was renewed after the provider started, which still serves the
old one (ADR 0231).

``--activate <provider>`` is the activation gate: a provider of trust level
``external`` is refused (exit 2) while any error concerns it or egress.

``--realm <name> --idp <url> --admin-token-file <path>`` checks the IdP
instead (``realm_doctor``: T-14, T-17, ISB-P01, PLT-16; ADR 0056, ADR 0129);
for development and the standalone delivery, never in the stack. With
``--first-admin NAME`` (a realm Flow owns: the bundled identity provider) it
also checks the person roles (``realm_doctor.check_person_roles``): the four
catalog roles exist and are in the scope of Flow's clients, and the first
administrator holds ``flow-admin``; a missing role is named.

``--services`` is the diagnosis of the connected services (FLO-12-A3): in
the environment of a Flow service, the same report as the page "Angebundene
Dienste", one line per service and the report as JSON; exit 1 when one is
disturbed (``connected_services``).

``--chain`` verifies the governance chain and its anchors in the environment
of flow-control (``chain_doctor``, SE-60, FLO-20-A1 "Prüfkette"): exit 0
intact, 1 with findings, 2 not checked.

``--directory`` is the checkpoint "Verzeichnis gefüllt" in the environment
of flow-control (``directory_doctor``, FLO-18): exit 0 when the directory
holds an active person who is not a check person, 1 when it holds none, 2
not checked.

``--secrets`` is the checkpoint "Geheimnisse wie im Vertrag" in the
environment of flow-control (``secrets_doctor``, FLOW-112): exit 0 when no
connection holds a secret its contract does not declare, 1 with the names
(never a value), 2 not checked.

``--bundle`` is the diagnosis of the installed bundle in the stack
(``bundle_doctor``, FLO-44-A2): catalog, roles, realm discovery and halt
folder, without any credential (``--admin-token-file`` is refused there).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography import x509

from papaia_flow_services import (
    bundle_doctor,
    chain_doctor,
    connected_services,
    directory_doctor,
    realm_doctor,
    secrets_doctor,
)

Docker = Callable[..., str]
PROVIDER_LABEL = "de.fidonis.flow.provider"
TRUST_LABEL = "de.fidonis.flow.trust"
SERVICE_LABEL = "com.docker.compose.service"
ROLE_LABEL = "de.fidonis.flow.role"
PROJECT_LABEL = "com.docker.compose.project"
# Flow's own link bridge and the core services on its network (ADR 0198,
# amendments): the core's fixed service names, not entries of the catalog.
LINK_PROVIDER = "link"
LINK_CORE_PEERS = frozenset({"qdrant-mcp-tls", "qdrant-ingest-tls"})
PEER_ROLES = {"worker", "ingress", "poller", "metrics"}
GATEWAY_MODE = "com.docker.network.bridge.gateway_mode_ipv"
# Flow's network with the core's proxy: ${PAPAIA_PROJECT}-papaia-flow-net.
APP_NETWORK = "-papaia-flow-net"
BRIDGE_NAME = "com.docker.network.bridge.name"
# The exceptions to "one network per provider" (ADR 0199, ADR 0200): a
# shipped provider may have one second, labelled network whose only other
# members carry one role; internal and isolated as any other. Label value:
# (provider, role of the other members). A provider an add-on brings has none
# of these; the label of its second network is its own name (ADR 0229).
NETWORK_LABEL = "de.fidonis.flow.network"
# The network the core makes for one pair of this module and an installed
# add-on whose service the link bridge calls (ADR 0198, amendment): label
# value ``<module>:<add-on>``, internal, exactly two members, the bridge and
# the service of the add-on.
LINK_LABEL = "de.fidonis.papaia.link"
LINK_PAIR = re.compile(r"[a-z0-9][a-z0-9_.-]{0,62}:[a-z0-9][a-z0-9_.-]{0,62}")
# The driver option a network of a provider needs besides ``internal``: the
# Docker host gets no address on it. ``internal: true`` alone leaves it unset.
ISOLATED_OPTION = "com.docker.network.bridge.gateway_mode_ipv4"
SECOND_NETWORKS = {
    # The relay of notifications inside the installation (ADR 0120).
    "notice": ("http", "notice-relay"),
    # The edge that forwards senders' webhooks to the receiver (ADR 0200).
    "hooks": ("webhook", "hook-edge"),
}
IPV6_ROUTE_FIELDS = 10
# One call of docker; a file in a container may be a pipe that never answers.
DOCKER_TIMEOUT_S = 30
# The certificate of an add-on's provider (ADR 0231).
CERT_VARIABLE = "FLOW_PROVIDER_CERT"
CERT_MAX = 65536
CERT_WARN = dt.timedelta(days=14)
# A certificate begins five minutes before it was issued (pki.Authority).
CERT_LEAD = dt.timedelta(minutes=5)
RENEW = "papaia-ctl addon run papaia-flow enrol-provider"


def docker(*args: str) -> str:  # pragma: no cover - needs a Docker host
    return subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        timeout=DOCKER_TIMEOUT_S,
    ).stdout


@dataclass
class Report:
    egress: list[str] = field(default_factory=list)
    providers: dict[str, list[str]] = field(default_factory=dict)
    trust: dict[str, str] = field(default_factory=dict)
    warnings: dict[str, list[str]] = field(default_factory=dict)
    # Neighbours of an add-on's provider with a leg outside: (container,
    # network). The way out of the provider then depends on them (ADR 0229).
    outside: dict[str, list[tuple[str, str]]] = field(default_factory=dict)

    @property
    def failed(self) -> bool:
        return bool(self.egress) or any(self.providers.values())


def _inspect(run: Docker, kind: str, names: list[str]) -> list[dict[str, Any]]:
    if not names:
        return []
    result: list[dict[str, Any]] = json.loads(run(kind, "inspect", *names))
    return result


def _default_routes(run: Docker, container: str) -> list[str]:
    errors = []
    routes = run("exec", container, "cat", "/proc/net/route").splitlines()[1:]
    if any(len(r.split()) > 1 and r.split()[1] == "00000000" for r in routes):
        errors.append("IPv4 default route present")
    v6 = run("exec", container, "cat", "/proc/net/ipv6_route").splitlines()
    for line in v6:
        f = line.split()
        if len(f) >= IPV6_ROUTE_FIELDS and f[0] == "0" * 32 and f[1] == "00" and f[9] != "lo":
            errors.append("IPv6 default route present")
            break
    return errors


def _core_peers(run: Docker, project: str, net: dict[str, Any], names: set[str]) -> set[str]:
    """Those of ``names`` (members of ``net``) that are a core service of
    :data:`LINK_CORE_PEERS`: the compose service label says so and the
    container belongs to a compose project other than Flow's own."""
    ids = [cid for cid, m in (net.get("Containers") or {}).items() if m["Name"] in names]
    return {
        c["Name"].lstrip("/")
        for c in _inspect(run, "container", ids)
        if c["Config"]["Labels"].get(SERVICE_LABEL) in LINK_CORE_PEERS
        and c["Config"]["Labels"].get(PROJECT_LABEL) not in (None, "", project)
    }


def _second_networks(provider: str, networks: list[dict[str, Any]], addon: bool) -> dict[str, str]:
    """Networks of ``networks`` labelled as the second one of ``provider``,
    with the role their other members must carry (SECOND_NETWORKS). For the
    provider of an add-on the label is its name and the role is empty: its
    neighbours are checked by their project (:func:`_addon_network`)."""
    out: dict[str, str] = {}
    for net in networks:
        label = (net.get("Labels") or {}).get(NETWORK_LABEL)
        if addon:
            owner, role = str(label), ""
        else:
            owner, role = SECOND_NETWORKS.get(str(label), ("", ""))
        if owner == provider:
            out[net["Name"]] = role
    return out


def _link_pairs(networks: list[dict[str, Any]]) -> dict[str, str]:
    """Networks of ``networks`` that carry the label :data:`LINK_LABEL`, with
    its value. They are the core's, made for one add-on each."""
    return {
        n["Name"]: str((n.get("Labels") or {})[LINK_LABEL])
        for n in networks
        if LINK_LABEL in (n.get("Labels") or {})
    }


def _named(addon: str, value: str) -> bool:
    """Whether ``value`` (a compose project, a service or a container name)
    names the add-on: equal, or the add-on as one component of a name made of
    hyphens (``papaia-mail``, ``mail-api``)."""
    parts = value.lower().split("-")
    want = addon.lower().split("-")
    return any(parts[i : i + len(want)] == want for i in range(len(parts) - len(want) + 1))


def _pair(  # noqa: PLR0913 - the facts of one network
    run: Docker, net: dict[str, Any], label: str, bridge: str, project: str
) -> list[str]:
    """What a network of :func:`_link_pairs` must meet beyond
    :func:`_closed` (internal, no address of the Docker host) and
    :func:`_bridge`: a label value ``<module>:<add-on>``, exactly two
    members, the link bridge ``bridge`` and the service of the add-on, and
    that service is no container of Flow's own compose project ``project``
    and belongs to the add-on the label names (by its compose project,
    service or container name)."""
    name = net["Name"]
    errors = _bridge(net)
    if not LINK_PAIR.fullmatch(label):
        errors.append(
            f"network {name} has the label {LINK_LABEL}={label!r}; the value is <module>:<add-on>"
        )
    members = {i: m["Name"] for i, m in (net.get("Containers") or {}).items()}
    if len(members) != 2 or bridge not in members:  # noqa: PLR2004 - the bridge and one service
        errors.append(
            f"network {name} carries the label {LINK_LABEL} and must have exactly two members,"
            f" the link bridge and the service of the add-on; it has {sorted(members.values())}"
        )
        return errors
    (other,) = _inspect(run, "container", [i for i in members if i != bridge])
    labels = other["Config"]["Labels"]
    of = labels.get(PROJECT_LABEL) or ""
    if not of or of == project:
        errors.append(
            f"network {name}: its second member {other['Name'].lstrip('/')} is "
            + (
                "a container of Flow's own compose project"
                if of
                else "no container of a compose project"
            )
            + "; it must be the service of the add-on"
        )
    elif LINK_PAIR.fullmatch(label):
        addon = label.split(":", 1)[1]
        names = (of, labels.get(SERVICE_LABEL) or "", other["Name"].lstrip("/"))
        if not any(_named(addon, v) for v in names):
            errors.append(
                f"network {name}: its second member {other['Name'].lstrip('/')} (project {of})"
                f" does not name the add-on {addon!r} of the label"
            )
    return errors


def _bridge(net: dict[str, Any]) -> list[str]:
    """What a network an add-on writes itself must meet beyond :func:`_closed`;
    on a provider's first network Flow sets it."""
    name, options = net["Name"], net.get("Options") or {}
    errors: list[str] = []
    if net.get("Driver") != "bridge":
        errors.append(f"network {name} has the driver {net.get('Driver')!r}; a bridge is required")
    if BRIDGE_NAME in options:
        errors.append(
            f"network {name} uses the bridge {options[BRIDGE_NAME]!r} of the host;"
            " other interfaces may be attached to it"
        )
    mode = options.get(GATEWAY_MODE + "6")
    if net.get("EnableIPv6") and mode != "isolated":
        errors.append(
            f"network {name} gives the Docker host an address "
            f"(gateway_mode_ipv6={mode or 'nat'}); host services are reachable"
        )
    return errors


def _outside(
    run: Docker, start: list[str], mates: dict[str, dict[str, Any]], seen: set[str]
) -> list[tuple[str, str]]:
    """(container, network) of every leg outside the add-on that is reached
    from the containers ``start`` over closed networks of the add-on alone.
    ``mates`` are the running containers of its project, ``seen`` the names of
    the networks that are not followed."""
    legs: set[tuple[str, str]] = set()
    seen = set(seen)
    queue, reached = list(start), set(start)
    while queue:
        container = mates[queue.pop()]
        name = container["Name"].lstrip("/")
        for net in _inspect(run, "network", list(container["NetworkSettings"]["Networks"])):
            members = set(net.get("Containers") or {})
            if net["Name"] in seen:
                continue
            if _closed(net) or _bridge(net) or members - mates.keys():
                legs.add((name, net["Name"]))
                continue
            queue += sorted(members - reached)
            reached |= members
    return sorted(legs)


def _addon_network(
    run: Docker, container: dict[str, Any], net: dict[str, Any], platform: set[str]
) -> tuple[list[str], list[tuple[str, str]]]:
    """Errors of ``net`` as the second network of an add-on's provider
    ``container`` (ADR 0229), beyond the rules of every provider network
    (:func:`_closed`), and the legs outside its neighbours have
    (:func:`_outside`). ``platform`` are the compose projects of Flow and of
    the core, as far as they can be told."""
    name = net["Name"]
    errors = _bridge(net)
    # Members are compared by id with the running containers of the project,
    # so one that is not found (no container, no project) is refused.
    project = container["Config"]["Labels"].get(PROJECT_LABEL)
    if project in platform:
        errors.append(
            f"the provider runs in the compose project {project} of the platform;"
            f" network {name} needs a provider in a project of its add-on alone"
        )
    mates: dict[str, dict[str, Any]] = {}
    if project:
        ids = run("ps", "-q", "--filter", f"label={PROJECT_LABEL}={project}").split()
        mates = {c["Id"]: c for c in _inspect(run, "container", ids)}
    members = {i: m["Name"] for i, m in (net.get("Containers") or {}).items()}
    members.pop(container["Id"], None)
    neighbours = {
        i for i in members if i in mates and not mates[i]["Config"]["Labels"].get(PROVIDER_LABEL)
    }
    others = sorted(members[i] for i in members.keys() - neighbours)
    if others:
        errors.append(
            f"network {name} has other members {others}; only containers of the provider's"
            f" own compose project {project or '(none)'} that are no providers are allowed"
        )
    return errors, _outside(run, sorted(neighbours), mates, {name})


def _closed(net: dict[str, Any]) -> list[str]:
    """The rules every network of a provider follows: ``internal`` and
    without an address of the Docker host."""
    errors = []
    if not net["Internal"]:
        errors.append(f"network {net['Name']} is not internal")
    mode = (net.get("Options") or {}).get(GATEWAY_MODE + "4")
    if mode != "isolated":
        errors.append(
            f"network {net['Name']} gives the Docker host an address "
            f"(gateway_mode_ipv4={mode or 'nat'}); host services are reachable;"
            f" create it with the driver option {ISOLATED_OPTION}=isolated"
        )
    return errors


def _environment(container: dict[str, Any]) -> dict[str, str]:
    return dict(e.split("=", 1) for e in container["Config"].get("Env") or [] if "=" in e)


def _certificate(run: Docker, container: dict[str, Any], now: dt.datetime) -> list[str]:
    """Warnings about the certificate of an add-on's provider (ADR 0231). The
    file is read in its container; Flow's own providers are not looked at."""
    path = _environment(container).get(CERT_VARIABLE, "")
    if not path:
        return []
    unread = [f"its certificate {path} cannot be read; issue it with `{RENEW}`"]
    if not path.startswith("/"):
        return unread
    try:
        text = run("exec", container["Name"].lstrip("/"), "head", "-c", str(CERT_MAX), path)
        cert = x509.load_pem_x509_certificate(text.encode("utf-8"))
    except (subprocess.SubprocessError, ValueError):
        return unread
    ends = cert.not_valid_after_utc
    warnings = []
    if ends <= now:
        warnings.append(f"its certificate ended on {ends:%Y-%m-%d}; renew it with `{RENEW}`")
    elif ends - now <= CERT_WARN:
        warnings.append(f"its certificate ends on {ends:%Y-%m-%d}; renew it with `{RENEW}`")
    try:
        # Docker writes nanoseconds; seconds are enough here.
        started = dt.datetime.fromisoformat(container["State"].get("StartedAt", "")[:19] + "+00:00")
    except ValueError:
        return warnings
    if cert.not_valid_before_utc + CERT_LEAD > started:
        warnings.append(
            "its certificate is newer than the running provider, which still serves the one"
            " before; stop and start its add-on"
        )
    return warnings


def _platform_projects(
    project: str, containers: list[dict[str, Any]], provider: str, nets: list[str]
) -> set[str]:
    """Flow's compose project, and the core's as far as names tell it: the
    core's project is the prefix of Flow's app network and, by default, of the
    network Flow owns for ``provider`` (ADR 0101)."""
    own = {n for c in containers for n in c["NetworkSettings"]["Networks"]}
    found = {n.removesuffix(APP_NETWORK) for n in own if n.endswith(APP_NETWORK)}
    first = f"-flow-p-{provider}"
    return {project} | found | {n.removesuffix(first) for n in nets if n.endswith(first)}


def check(project: str, run: Docker = docker, now: dt.datetime | None = None) -> Report:
    """The report; when a container or network vanishes while it is read, one
    second look, then an error instead of a report on half of what runs."""
    failure = ""
    for _ in range(2):
        try:
            return _look(project, run, now or dt.datetime.now(dt.UTC))
        except (subprocess.SubprocessError, KeyError, ValueError) as exc:
            detail = str(getattr(exc, "stderr", None) or "").strip().splitlines()
            failure = detail[0] if detail else f"{type(exc).__name__}: {exc}"
    return Report(egress=[f"Docker could not be read, nothing is checked: {failure}"])


def _look(project: str, run: Docker, now: dt.datetime) -> Report:  # noqa: PLR0915 - one pass over the containers
    ids = run("ps", "-q", "--filter", f"label=com.docker.compose.project={project}").split()
    containers = _inspect(run, "container", ids)
    own = {c["Id"] for c in containers}
    # Providers that add-ons bring run in projects of their own (OP-108).
    foreign_ids = [
        i for i in run("ps", "-q", "--filter", f"label={PROVIDER_LABEL}").split() if i not in own
    ]
    foreign = [c for c in _inspect(run, "container", foreign_ids) if c["Id"] not in own]
    report = Report()
    egress = [
        c
        for c in containers
        if c["Config"]["Labels"].get(SERVICE_LABEL) == "flow-egress" and c["State"]["Running"]
    ]
    if not egress:
        report.egress.append("flow-egress is not running: no enforced exit")
    egress_names = {c["Name"].lstrip("/") for c in egress}
    peers = {
        c["Name"].lstrip("/")
        for c in containers
        if c["Config"]["Labels"].get(ROLE_LABEL) in PEER_ROLES
    }
    by_role = {
        role: {
            c["Name"].lstrip("/")
            for c in containers
            if c["Config"]["Labels"].get(ROLE_LABEL) == role
        }
        for _, role in SECOND_NETWORKS.values()
    }
    for c in [*containers, *foreign]:
        labels = c["Config"]["Labels"]
        provider = labels.get(PROVIDER_LABEL)
        if not provider:
            continue
        report.trust[provider] = labels.get(TRUST_LABEL, "unknown")
        errors = report.providers.setdefault(provider, [])
        cname = c["Name"].lstrip("/")
        addon = c["Id"] not in own
        if addon and report.trust[provider] != "operator":
            errors.append(
                f"provider of another project labelled {report.trust[provider]!r};"
                " a provider an add-on brings is 'operator'"
            )
        nets = list(c["NetworkSettings"]["Networks"])
        inspected = _inspect(run, "network", nets)
        second = _second_networks(provider, inspected, addon)
        pairs = _link_pairs(inspected) if not addon and provider == LINK_PROVIDER else {}
        if len(nets) - len(second) - len(pairs) != 1 or len(second) > 1:
            hint = f", and one more labelled {NETWORK_LABEL}={provider} (ADR 0229)" if addon else ""
            errors.append(
                f"attached to {len(nets)} networks {sorted(nets)}; exactly one allowed{hint}"
            )
        for net in inspected:
            name = net["Name"]
            errors.extend(_closed(net))
            if name in pairs:
                errors += _pair(run, net, pairs[name], c["Id"], project)
                continue
            if addon and name in second:
                found, legs = _addon_network(
                    run, c, net, _platform_projects(project, containers, provider, nets)
                )
                errors += found
                report.outside.setdefault(provider, []).extend(legs)
                continue
            members = {m["Name"] for m in (net.get("Containers") or {}).values()}
            allowed = by_role.get(second[name], set()) if name in second else egress_names | peers
            others = members - {cname} - allowed
            if others and not addon and provider == LINK_PROVIDER:
                others -= _core_peers(run, project, net, others)
            if others:
                errors.append(f"network {name} has other members {sorted(others)}")
            if addon and not members & peers:
                report.warnings.setdefault(provider, []).append(
                    f"no Flow worker, poller or ingress on network {name}: Flow cannot reach"
                    " the provider (flow-provider-networks, ADR 0101)"
                )
        report.warnings.setdefault(provider, []).extend(
            f"provider {provider} can reach {neighbour} over the networks of its add-on, and"
            f" {neighbour} also stands on network {leg}, which leads outside the add-on. If it"
            " forwards requests, the provider can reach targets that flow-egress does not allow."
            f" Check that this service is no proxy, or take it off {leg} (ADR 0229)."
            for neighbour, leg in report.outside.get(provider, [])
        )
        errors.extend(_default_routes(run, cname))
        report.warnings[provider] += _certificate(run, c, now) if addon else []
        mode = _environment(c).get("FLOW_CONTEXT_MODE", "enforce")
        if mode != "enforce":
            report.warnings.setdefault(provider, []).append(
                f"FLOW_CONTEXT_MODE={mode}: context assertion not enforced; "
                "an OIDC resource must run in enforce (ADR 0056)"
            )
    return report


def _bundle(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    """The diagnosis of the installed bundle (``bundle_doctor``), no credential."""
    if args.admin_token_file is not None:
        parser.error("--bundle reads no token (the realm belongs to the core)")
    realm = args.realm or "papaia"
    results = bundle_doctor.check(
        catalog=args.catalog,
        halt_dir=args.halt_dir,
        discovery=bundle_doctor.fetch_discovery(args.idp, realm),
        directory_state=args.directory_state,
        realm=realm,
    )
    lines, code = bundle_doctor.report(results)
    for line in lines:
        print(line)  # noqa: T201
    return code


def _realm(
    parser: argparse.ArgumentParser, args: argparse.Namespace
) -> int:  # pragma: no cover - needs an IdP
    if args.admin_token_file is None:
        parser.error("--realm needs --admin-token-file")
    token = args.admin_token_file.read_text("utf-8").strip()
    get = realm_doctor.http_get(args.idp, token)
    problems = realm_doctor.check_realm(get, args.realm)
    problems += realm_doctor.check_decision_scope(get, args.realm)
    if args.first_admin is not None:
        problems += realm_doctor.check_person_roles(get, args.realm, args.first_admin)
    for err in problems:
        print(f"ERROR realm {args.realm}: {err}")  # noqa: T201
    if not problems:
        print(f"OK    realm {args.realm}: clients, exchange and roles as required")  # noqa: T201
    return 1 if problems else 0


def main(argv: list[str] | None = None, run: Docker = docker) -> int:  # noqa: PLR0911, PLR0912 - one return per mode
    parser = argparse.ArgumentParser(prog="flow-doctor")
    parser.add_argument("--project", default="papaia-flow-dev")
    parser.add_argument("--activate")
    parser.add_argument("--realm")
    parser.add_argument("--idp", default="http://localhost:8080")
    parser.add_argument("--admin-token-file", type=Path)
    parser.add_argument("--first-admin", help="with --realm: also check the person roles")
    parser.add_argument("--bundle", action="store_true")
    parser.add_argument("--catalog", type=Path, default=Path("/etc/flow/platform/services.json"))
    parser.add_argument("--halt-dir", type=Path, default=Path("/run/papaia-halt"))
    parser.add_argument(
        "--directory-state", type=Path, default=Path("/run/flow-status/directory.json")
    )
    parser.add_argument("--services", action="store_true")
    parser.add_argument("--chain", action="store_true")
    parser.add_argument("--directory", action="store_true")
    parser.add_argument("--secrets", action="store_true")
    args = parser.parse_args(argv)
    if args.chain:
        return chain_doctor.main(os.environ)
    if args.directory:
        return directory_doctor.main()
    if args.secrets:
        return secrets_doctor.main()
    if args.services:
        return connected_services.services_main()
    if args.bundle:
        return _bundle(parser, args)
    if args.realm:  # pragma: no cover - needs an IdP
        return _realm(parser, args)
    report = check(args.project, run)
    for err in report.egress:
        print(f"ERROR egress: {err}")  # noqa: T201
    for provider, errors in sorted(report.providers.items()):
        trust = report.trust[provider]
        for err in errors:
            print(f"ERROR provider {provider} ({trust}): {err}")  # noqa: T201
        if not errors:
            met = "egress enforced"
            if report.outside.get(provider):
                met = "network rules met; egress depends on the neighbours named below"
            print(f"OK    provider {provider} ({trust}): {met}")  # noqa: T201
        for warning in report.warnings.get(provider, []):
            print(f"WARN  provider {provider} ({trust}): {warning}")  # noqa: T201
    if args.activate:
        p = args.activate
        if p not in report.providers:
            print(f"REFUSED: provider {p} is not running")  # noqa: T201
            return 2
        blocked = report.egress + report.providers[p]
        if report.trust[p] == "external" and blocked:
            print(f"REFUSED: provider {p} (external) is not activated: egress not enforced")  # noqa: T201
            return 2
        depends = "; egress depends on the neighbours named above" if report.outside.get(p) else ""
        print(f"ACTIVATED: provider {p} ({report.trust[p]}){depends}")  # noqa: T201
    return 1 if report.failed else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
