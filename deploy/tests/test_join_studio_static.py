"""flow-api joins the network papaia Studio offers, optionally (#129).

Flow reads the person's open tasks of Studio and the apps of an approval step
at the catalog entry ``studio.api`` (Studio's gateway). The gateway is the
only member of ``${PAPAIA_PROJECT:-papaia}-papaia-studio-modules``; flow-api
reaches it only when the manifest joins it there through the core key
``networks.join_addons``, and only optionally: without Studio, Flow starts as
before (generation 22, optional docking).

No containers needed.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ADDON = Path(__file__).resolve().parents[1] / "papaia-addon"
MANIFEST = yaml.safe_load((ADDON / "papaia-app.yaml").read_text("utf-8"))


def test_flow_api_joins_the_network_of_studio_optionally() -> None:
    entries = MANIFEST["networks"]["join_addons"]
    studio = [e for e in entries if e["addon"] == "papaia-studio"]
    assert studio == [
        {
            "addon": "papaia-studio",
            "services": ["flow-api"],
            "network": "${PAPAIA_PROJECT:-papaia}-papaia-studio-modules",
            "optional": True,
        }
    ]


def test_optional_docking_is_within_the_required_generation() -> None:
    # Optional docking came with generation 22; the manifest requires a later one.
    assert min(MANIFEST["requires"]["addon_api"]) >= 22


def test_studio_is_no_hard_requirement() -> None:
    addons = MANIFEST["requires"].get("addons", [])
    names = [a["name"] if isinstance(a, dict) else a for a in addons]
    assert "papaia-studio" not in names
