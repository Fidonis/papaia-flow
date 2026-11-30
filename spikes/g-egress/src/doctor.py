"""Spike (g) `doctor`: is egress enforced for every provider? (OP-86, T-68, B-15)

Runs on the Docker host against a Compose project. Errors, never warnings:

* `flow-egress` is not running (no enforced exit at all);
* a provider container is attached to more than one network;
* a provider network is not `internal`;
* a provider network gives the Docker host an address (gateway mode not
  `isolated`): the host and every service listening on it is reachable;
* a provider network has members other than the provider and `flow-egress`;
* the provider container has an IPv4 or IPv6 default route.

`--activate <provider>` is the activation gate: a provider of trust level
`external` is refused (exit 2) while any error concerns it or egress itself.

Usage: python doctor.py [--project flow-spike-g] [--activate gamma]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from typing import Any


def docker(*args: str) -> str:
    return subprocess.run(
        ["docker", *args], check=True, capture_output=True, text=True
    ).stdout


def inspect(kind: str, names: list[str]) -> list[dict[str, Any]]:
    if not names:
        return []
    result: list[dict[str, Any]] = json.loads(docker(kind, "inspect", *names))
    return result


def check(project: str) -> tuple[list[str], dict[str, list[str]], dict[str, str]]:
    ids = docker(
        "ps", "-q", "--filter", f"label=com.docker.compose.project={project}"
    ).split()
    containers = inspect("container", ids)
    global_errors: list[str] = []
    per_provider: dict[str, list[str]] = {}
    trust: dict[str, str] = {}

    egress = [
        c for c in containers
        if c["Config"]["Labels"].get("com.docker.compose.service") == "flow-egress"
        and c["State"]["Running"]
    ]
    if not egress:
        global_errors.append("flow-egress is not running: no enforced exit")
    egress_names = {c["Name"].lstrip("/") for c in egress}

    for c in containers:
        labels = c["Config"]["Labels"]
        provider = labels.get("de.fidonis.flow.provider")
        if not provider:
            continue
        trust[provider] = labels.get("de.fidonis.flow.trust", "unknown")
        errors = per_provider.setdefault(provider, [])
        cname = c["Name"].lstrip("/")
        nets = list(c["NetworkSettings"]["Networks"])
        if len(nets) != 1:
            errors.append(f"attached to {len(nets)} networks {sorted(nets)}; exactly one allowed")
        for net in inspect("network", nets):
            name = net["Name"]
            if not net["Internal"]:
                errors.append(f"network {name} is not internal")
            mode = net.get("Options", {}).get("com.docker.network.bridge.gateway_mode_ipv4")
            if mode != "isolated":
                errors.append(
                    f"network {name} gives the Docker host an address "
                    f"(gateway_mode_ipv4={mode or 'nat'}); host services are reachable"
                )
            members = {m["Name"] for m in net.get("Containers", {}).values()}
            others = members - {cname} - egress_names
            if others:
                errors.append(f"network {name} has other members {sorted(others)}")
        routes = docker("exec", cname, "cat", "/proc/net/route").splitlines()[1:]
        if any(r.split()[1] == "00000000" for r in routes):
            errors.append("IPv4 default route present")
        v6 = docker("exec", cname, "cat", "/proc/net/ipv6_route").splitlines()
        if any(r.split()[0] == "0" * 32 and r.split()[1] == "00" and r.split()[9] != "lo"
               for r in v6 if len(r.split()) >= 10):
            errors.append("IPv6 default route present")
    return global_errors, per_provider, trust


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", default="flow-spike-g")
    parser.add_argument("--activate")
    args = parser.parse_args(argv)

    global_errors, per_provider, trust = check(args.project)
    for err in global_errors:
        print(f"ERROR egress: {err}")
    for provider, errors in sorted(per_provider.items()):
        if errors:
            for err in errors:
                print(f"ERROR provider {provider} ({trust[provider]}): {err}")
        else:
            print(f"OK    provider {provider} ({trust[provider]}): egress enforced")
    failed = bool(global_errors) or any(per_provider.values())

    if args.activate:
        p = args.activate
        if p not in per_provider:
            print(f"REFUSED: provider {p} is not running")
            return 2
        blocked = global_errors + per_provider[p]
        if trust[p] == "external" and blocked:
            print(f"REFUSED: provider {p} (external) is not activated: egress not enforced")
            return 2
        print(f"ACTIVATED: provider {p} ({trust[p]})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
