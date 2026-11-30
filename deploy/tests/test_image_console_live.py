"""The console in the built Flow image (FLO-01, FLO-47; ADR 0147, ADR 0148).

The check of ``console_image_check.py`` runs against a small built console
here, and against the image when one is named::

    make image-build   # or: docker build -f deploy/images/flow/Dockerfile --target services ...
    PAPAIA_FLOW_TEST_IMAGE=papaia-flow:local uv run --locked pytest \
        deploy/tests/test_image_console_live.py

The image is started without a network, from a read-only file system, as its
own user; nothing is left behind (``--rm``).
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

HERE = Path(__file__).resolve().parent


def _check_module() -> ModuleType:
    """The check as a module; it is a script piped into the image, no package."""
    spec = importlib.util.spec_from_file_location(
        "console_image_check", HERE / "console_image_check.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = _check_module()

IMAGE = os.environ.get("PAPAIA_FLOW_TEST_IMAGE", "")


def _built(directory: Path, *, entries: int = 1) -> Path:
    """A console as Vite leaves it: manifest, entry script and its stylesheet."""
    (directory / ".vite").mkdir(parents=True)
    (directory / "assets").mkdir()
    manifest = {}
    for n in range(entries):
        (directory / "assets" / f"index-{n}a1b.js").write_text("export {};\n")
        manifest[f"src/main{n}.tsx"] = {"file": f"assets/index-{n}a1b.js", "isEntry": True}
    (directory / "assets" / "index-0a1b.css").write_text("main{}\n")
    (directory / ".vite" / "manifest.json").write_text(json.dumps(manifest))
    return directory


def test_a_built_console_serves_with_the_content_policy(tmp_path: Path) -> None:
    assert check.check(_built(tmp_path / "dist")) == "assets/index-0a1b.js"


def test_a_directory_without_a_build_is_refused(tmp_path: Path) -> None:
    (tmp_path / "dist").mkdir()
    with pytest.raises(check.CheckError, match="refuses the directory"):
        check.check(tmp_path / "dist")


def test_a_manifest_with_two_entries_is_refused(tmp_path: Path) -> None:
    with pytest.raises(check.CheckError, match="one entry script"):
        check.check(_built(tmp_path / "dist", entries=2))


def test_the_command_reports_the_entry_and_its_failures(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert check.main(["check", str(_built(tmp_path / "dist"))]) == 0
    assert "console ok: assets/index-0a1b.js" in capsys.readouterr().out
    (tmp_path / "empty").mkdir()
    assert check.main(["check", str(tmp_path / "empty")]) == 1
    assert check.main(["check", str(tmp_path / "missing")]) == 2  # noqa: PLR2004


@pytest.mark.skipif(not IMAGE, reason="no image (PAPAIA_FLOW_TEST_IMAGE)")
def test_the_image_carries_the_console_and_serves_it() -> None:
    docker = shutil.which("docker")
    assert docker is not None
    # The container's own memory file system, not one of this machine.
    scratch = "/tmp:size=16m"  # noqa: S108
    done = subprocess.run(  # noqa: S603 - fixed program, image named by the tester
        [
            docker,
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            scratch,
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--entrypoint",
            "python",
            IMAGE,
            "-",
        ],
        input=(HERE / "console_image_check.py").read_text(),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("console ok: assets/index-")
