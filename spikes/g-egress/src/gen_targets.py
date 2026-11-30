"""Generate the egress target lists from manifests and approved connections."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import yaml


def generate(manifest_dir: Path) -> tuple[dict[str, Any], list[str]]:
    conns = yaml.safe_load((manifest_dir / "connections.yaml").read_text())
    subnets = conns["subnets"]
    manifests = {}
    for path in sorted(manifest_dir.glob("*.yaml")):
        if path.name == "connections.yaml":
            continue
        m = yaml.safe_load(path.read_text())
        manifests[m["provider"]] = m
    providers: dict[str, Any] = {}
    rejected = []
    for name, m in manifests.items():
        providers[name] = {
            "listen": subnets[m["network"]]["egress_ip"],
            "connect": [],
            "forwards": [],
        }
    for c in conns["connections"]:
        m = manifests.get(c["provider"])
        declared = m and any(
            e["protocol"] == c["protocol"] and e["port"] == c["port"] for e in m["egress"]
        )
        if not declared:
            rejected.append(f"{c['name']}: not declared by manifest of {c['provider']}")
            continue
        spec = providers[c["provider"]]
        if c["protocol"] == "https-connect":
            spec["connect"].append({"host": c["host"], "port": c["port"]})
        else:
            spec["forwards"].append(
                {
                    "connection": c["name"],
                    "host": c["host"],
                    "port": c["port"],
                    "listen_port": c["listen_port"],
                }
            )
    config = {
        "providers": providers,
        "provider_subnets": [s["subnet"] for s in subnets.values()],
    }
    return config, rejected


def main() -> int:
    config, rejected = generate(Path(sys.argv[1]))
    Path(sys.argv[2]).write_text(json.dumps(config, indent=2))
    for r in rejected:
        print(f"rejected: {r}", file=sys.stderr)
    print(json.dumps(config, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
