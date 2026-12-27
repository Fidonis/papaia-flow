#!/usr/bin/env python3
"""Which released capability hashes a live workflow may keep (issue 206).

A release pins the hash of every capability it uses (AR-42), and a step halts
when the approved capability has another hash (SE-11, ADR 0066). A new release
of Flow changes hashes of shipped providers also where nothing a released
workflow relies on has changed: a new optional input, a new field in the
result, a corrected text. This script compares the capabilities of every
release (``deploy/released-capabilities/<version>.json``) with the shipped
ones and writes the hashes that stay valid to
``papaia_flow_services/compatible_capabilities.json``; flow-control reads
that file at the claim.

    capability_compat.py dump FILE     the shipped capabilities, for a release
    capability_compat.py write         renew the file of compatible hashes
    capability_compat.py check         status 1 when that file is out of date
    capability_compat.py report        every released capability that halts
    capability_compat.py released [V]  status 1 unless the capabilities of
                                       release V (default: this version) are
                                       recorded as shipped now

The rule is conservative: what it cannot tell to be compatible halts. A
change the rule cannot judge and a person has checked stands in
``deploy/released-capabilities/accepted.json`` with its reason.
"""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
RELEASED = ROOT / "deploy" / "released-capabilities"
TARGET = (
    ROOT
    / "packages"
    / "flow-services"
    / "src"
    / "papaia_flow_services"
    / "compatible_capabilities.json"
)

# Words for a person only: they change nothing a step sends or gets.
# The ``x-`` keys are how the editor shows a field (label, help, order, level,
# widget, suggestions); every other ``x-`` key counts as content.
TEXTS = frozenset(
    {
        "title",
        "description",
        "examples",
        "$comment",
        "x-title",
        "x-description",
        "x-order",
        "x-level",
        "x-widget",
        "x-suggestions",
        "x-enum-titles",
    }
)
# May grow, never shrink, in what a step may send (input, configuration).
UPPER = frozenset({"maximum", "exclusiveMaximum", "maxLength", "maxItems", "maxProperties"})
LOWER = frozenset({"minimum", "exclusiveMinimum", "minLength", "minItems", "minProperties"})


def shipped() -> dict[str, dict[str, Any]]:
    """Hash and covered content of every shipped capability."""
    from papaia_flow_release.registry import (  # noqa: PLC0415
        capability_hash,
        descriptors_from_manifest,
    )
    from papaia_flow_services.provider_host import SHIPPED  # noqa: PLC0415

    out: dict[str, dict[str, Any]] = {}
    for name, manifest in SHIPPED.items():
        if str(manifest["metadata"]["name"]) != name:
            continue  # a stand-in registered under another name
        for d in descriptors_from_manifest(manifest):
            out[d.type_name] = {
                "hash": capability_hash(d),
                "effect": d.effect,
                "repeatability": d.repeatability,
                "egress": sorted(d.egress),
                "input_schema": d.input_schema,
                "output_schema": d.output_schema,
                "config_schema": d.config_schema,
            }
    return out


def _plain(schema: Any) -> Any:
    """``schema`` without the words for a person."""
    if isinstance(schema, dict):
        return {k: _plain(v) for k, v in schema.items() if k not in TEXTS}
    if isinstance(schema, list):
        return [_plain(v) for v in schema]
    return schema


def _differs(old: Any, new: Any, sent: bool, where: str) -> list[str]:  # noqa: PLR0912
    """Why a step written against ``old`` may not rely on ``new``. ``sent``:
    the schema of what the step sends (input, configuration); else of what it
    gets (result, event)."""
    if old == new:
        return []
    if not isinstance(old, dict) or not isinstance(new, dict):
        return [f"{where}: changed"]
    out: list[str] = []
    for key in sorted(set(old) | set(new)):
        a, b = old.get(key), new.get(key)
        here = f"{where}.{key}"
        if a == b:
            continue
        if key == "properties":
            a, b = a or {}, b or {}
            if not isinstance(a, dict) or not isinstance(b, dict):
                out.append(f"{here}: changed")
                continue
            out += [f"{here}.{name}: removed" for name in sorted(set(a) - set(b))]
            for name in sorted(set(a) & set(b)):
                out += _differs(a[name], b[name], sent, f"{here}.{name}")
        elif key == "required":
            a, b = set(a or []), set(b or [])
            # More may be asked of nobody; less may be promised to nobody.
            gone = sorted(b - a) if sent else sorted(a - b)
            out += [
                f"{here}: {name} {'newly required' if sent else 'no longer promised'}"
                for name in gone
            ]
        elif key == "items" and isinstance(a, dict) and isinstance(b, dict):
            out += _differs(a, b, sent, here)
        elif key == "enum" and isinstance(a, list) and isinstance(b, list):
            wider = all(v in b for v in a)
            narrower = all(v in a for v in b)
            if not (wider if sent else narrower):
                out.append(f"{here}: values changed")
        elif (
            sent
            and key in UPPER
            and _number(a)
            and (b is None or (_number(b) and b >= a))
            or sent
            and key in LOWER
            and _number(a)
            and (b is None or (_number(b) and b <= a))
        ):
            continue
        elif (
            key in ("anyOf", "oneOf")
            and isinstance(a, list)
            and isinstance(b, list)
            and len(a) == len(b)
        ):
            for index, (x, y) in enumerate(zip(a, b, strict=True)):
                out += _differs(x, y, sent, f"{here}[{index}]")
        else:
            out.append(f"{here}: changed")
    return out


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def reasons(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Why a release with capability ``old`` halts at ``new``; empty when the
    change is compatible."""
    out = [
        f"{key}: changed" for key in ("effect", "repeatability", "egress") if old[key] != new[key]
    ]
    for key, sent in (("input_schema", True), ("config_schema", True), ("output_schema", False)):
        out += _differs(_plain(old[key]), _plain(new[key]), sent, key)
    return out


def releases() -> dict[str, dict[str, dict[str, Any]]]:
    return {p.stem: json.loads(p.read_text("utf-8")) for p in sorted(RELEASED.glob("[0-9]*.json"))}


def accepted() -> dict[str, set[str]]:
    """Per capability the changes a person has checked and accepted."""
    path = RELEASED / "accepted.json"
    if not path.is_file():
        return {}
    return {
        name: set(entry["accept"])
        for name, entry in json.loads(path.read_text("utf-8")).items()
        if str(entry.get("reason", "")).strip()
    }


def compatible(now: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """The file of compatible hashes and one line per capability that halts."""
    table: dict[str, Any] = {}
    halts: list[str] = []
    checked = accepted()
    for version, capabilities in releases().items():
        for name, old in sorted(capabilities.items()):
            new = now.get(name)
            if new is None:
                halts.append(f"{version} {name}: no longer shipped")
                continue
            if old["hash"] == new["hash"]:
                continue
            why = [w for w in reasons(old, new) if w not in checked.get(name, set())]
            if why:
                halts.append(f"{version} {name}: " + "; ".join(why))
                continue
            entry = table.setdefault(name, {"current": new["hash"], "earlier": []})
            if old["hash"] not in entry["earlier"]:
                entry["earlier"].append(old["hash"])
    for entry in table.values():
        entry["earlier"].sort()
    return dict(sorted(table.items())), halts


def _version() -> str:
    """The version of this checkout (the root project)."""
    return str(tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"])


def _text(table: dict[str, Any]) -> str:
    return json.dumps(table, indent=1, sort_keys=True) + "\n"


def _dump(args: list[str]) -> int:
    if len(args) != 1:
        return _usage(args)
    Path(args[0]).write_text(json.dumps(shipped(), indent=1, sort_keys=True) + "\n", "utf-8")
    return 0


def _released(args: list[str]) -> int:
    version = args[0] if args else _version()
    path = RELEASED / f"{version}.json"
    if path.is_file() and json.loads(path.read_text("utf-8")) == shipped():
        return 0
    print(
        f"{path.relative_to(ROOT)} is missing or not the shipped capabilities:"
        f" make capability-release VERSION={version}",
        file=sys.stderr,
    )
    return 1


def _report(_: list[str]) -> int:
    halts = compatible(shipped())[1]
    print("\n".join(halts) if halts else "no released capability halts")
    return 0


def _write(_: list[str]) -> int:
    TARGET.write_text(_text(compatible(shipped())[0]), "utf-8")
    return 0


def _check(_: list[str]) -> int:
    if TARGET.is_file() and TARGET.read_text("utf-8") == _text(compatible(shipped())[0]):
        return 0
    print("compatible_capabilities.json is out of date: make capability-compat", file=sys.stderr)
    return 1


def _usage(_: list[str]) -> int:
    print(__doc__, file=sys.stderr)
    return 2


COMMANDS = {
    "dump": _dump,
    "released": _released,
    "report": _report,
    "write": _write,
    "check": _check,
}


def main(argv: list[str]) -> int:
    return COMMANDS.get(argv[1] if len(argv) > 1 else "", _usage)(argv[2:])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
