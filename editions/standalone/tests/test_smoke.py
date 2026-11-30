"""The edition package installs and imports on its own."""

from __future__ import annotations

from importlib.metadata import distribution

import papaia_flow_standalone


def test_package_imports() -> None:
    assert papaia_flow_standalone.EDITION == "standalone"


def test_distribution_carries_the_edition_license() -> None:
    dist = distribution("papaia-flow-standalone")
    assert dist.metadata["License-Expression"] == "MIT"
    files = [str(f) for f in dist.files or []]
    assert any(f.endswith("LICENSE") for f in files)
