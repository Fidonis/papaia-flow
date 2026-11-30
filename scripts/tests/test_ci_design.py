"""The CI job `design` runs the kit's design check from the vendored package (PLT-83).

`pk-conform` comes from `vendor/papaia-kit/js/papaia-kit-<version>.tgz` (digest
in `kit-js.lock`), its contract files from the installed wheel; the job needs
no checkout of the kit repository and no repository secret.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _job() -> dict[str, Any]:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
    job = workflow["jobs"]["design"]
    assert isinstance(job, dict)
    return job


def test_design_job_installs_the_vendored_tools_and_runs_the_check() -> None:
    job = _job()
    runs = "\n".join(str(step.get("run", "")) for step in job["steps"])
    assert "uv sync --locked" in runs
    assert "scripts/design-tools.sh" in runs
    assert "scripts/design-check.sh" in runs
    uses = [str(step.get("uses", "")) for step in job["steps"]]
    assert all(re.fullmatch(r"[a-z0-9-]+/[a-z0-9-]+@[0-9a-f]{40}", u) for u in uses if u)
    assert job.get("timeout-minutes")


def test_design_job_needs_no_secret_and_no_kit_checkout() -> None:
    text = json.dumps(_job())
    assert "secrets." not in text
    assert "PAPAIA_KIT_READ_TOKEN" not in text
    assert "papaia-kit" not in text.replace("vendor/papaia-kit", "")
    for step in _job()["steps"]:
        if str(step.get("uses", "")).startswith("actions/checkout@"):
            assert step.get("with", {}).get("persist-credentials") is False
            assert "repository" not in step.get("with", {})


def test_design_tools_check_the_digest_and_unpack_outside_node_modules() -> None:
    script = (ROOT / "scripts" / "design-tools.sh").read_text("utf-8")
    assert "kit-js.lock" in script
    assert "sha256" in script
    assert "node_modules/@papaia" not in script
    design = json.loads((ROOT / "scripts" / "design" / "package.json").read_text("utf-8"))
    specimen = yaml.safe_load((_kit_contract() / "specimen.yaml").read_text("utf-8"))
    pinned = json.dumps(specimen)
    for name, version in design["devDependencies"].items():
        assert name in ("playwright-core", "axe-core")
        assert version in pinned, name
    lock = json.loads((ROOT / "scripts" / "design" / "package-lock.json").read_text("utf-8"))
    for name, version in design["devDependencies"].items():
        assert lock["packages"][f"node_modules/{name}"]["version"] == version


def test_design_check_reads_the_contract_of_the_installed_wheel() -> None:
    script = (ROOT / "scripts" / "design-check.sh").read_text("utf-8")
    assert "--kit-dir" in script
    assert "_data" in script
    assert "--design" in script
    assert "--themes light,dark" in script
    assert "ui/a11y-known.yaml" in script
    assert "scripts/check_design.py" in script
    assert "127.0.0.1" in script


def _kit_contract() -> Path:
    from papaia_kit import contract_dir  # noqa: PLC0415 - the installed kit

    return Path(str(contract_dir()))
