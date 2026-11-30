"""ADR 0109: nothing outside ``editions/`` depends on an edition.

Edition names are put together at run time so that this file does not name an
edition package itself.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import check_edition_boundary

PKG = "papaia_flow_" + "standalone"
DIST = "papaia-flow-" + "standalone"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "packages" / "flow-x" / "src" / "x").mkdir(parents=True)
    (tmp_path / "packages" / "flow-x" / "src" / "x" / "__init__.py").write_text("import os\n")
    (tmp_path / "packages" / "flow-x" / "pyproject.toml").write_text(
        '[project]\nname = "flow-x"\ndependencies = ["httpx>=0.28"]\n'
    )
    edition = tmp_path / "editions" / "standalone"
    (edition / "src" / PKG).mkdir(parents=True)
    (edition / "src" / PKG / "__init__.py").write_text("from x import os\n")
    (edition / "pyproject.toml").write_text(f'[project]\nname = "{DIST}"\n')
    return tmp_path


def _write(repo: Path, rel: str, text: str) -> None:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


def test_clean_tree_passes(repo: Path) -> None:
    assert check_edition_boundary.scan(repo) == []


def test_edition_may_import_the_core_and_itself(repo: Path) -> None:
    _write(repo, f"editions/standalone/src/{PKG}/cli.py", f"import {PKG}.x\nimport x\n")
    assert check_edition_boundary.scan(repo) == []


def test_tree_without_editions_passes(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    _write(tmp_path, "packages/flow-x/src/x/a.py", "import os\n")
    assert check_edition_boundary.scan(tmp_path) == []


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("packages/flow-x/src/x/a.py", f"import {PKG}\n"),
        ("packages/flow-x/src/x/a.py", f"import {PKG}.installer as inst\n"),
        ("packages/flow-x/src/x/a.py", f"from {PKG} import installer\n"),
        ("packages/flow-x/src/x/a.py", f"from {PKG}.backup import run\n"),
        ("packages/flow-x/src/x/a.py", f"import importlib\nimportlib.import_module('{PKG}')\n"),
        ("packages/flow-x/src/x/a.py", f"m = __import__('{PKG}.backup')\n"),
        ("scripts/tool.py", f"def f() -> None:\n    import {PKG}\n"),
        ("deploy/tests/test_y.py", f"from {PKG} import x\n"),
    ],
)
def test_core_import_of_an_edition_fails(repo: Path, rel: str, text: str) -> None:
    _write(repo, rel, text)
    report = check_edition_boundary.scan(repo)
    assert report, rel
    assert rel in report[0]


@pytest.mark.parametrize(
    "text",
    [
        "from importlib.metadata import entry_points\n"
        "eps = entry_points(group='papaia_flow.adapters', name='standalone')\n",
        "from importlib.metadata import entry_points\n"
        "eps = entry_points().select(group='papaia_flow.adapters', name='standalone')\n",
        "from importlib.metadata import entry_points\n"
        f"eps = entry_points(group='papaia_flow.adapters', name='{PKG}')\n",
        f"from importlib.metadata import EntryPoint\nEntryPoint('x', '{PKG}.a:b', 'g').load()\n",
    ],
)
def test_core_entry_point_by_an_edition_name_fails(repo: Path, text: str) -> None:
    _write(repo, "packages/flow-x/src/x/load.py", text)
    assert check_edition_boundary.scan(repo)


def test_entry_point_by_a_kind_passes(repo: Path) -> None:
    # Selection by kind, never by edition (ADR 0109, decision 2).
    _write(
        repo,
        "packages/flow-x/src/x/load.py",
        "from importlib.metadata import entry_points\n"
        "def load(kind: str) -> object:\n"
        "    return entry_points(group='papaia_flow.adapters', name=kind)\n",
    )
    assert check_edition_boundary.scan(repo) == []


@pytest.mark.parametrize(
    "section",
    [
        f'[project]\nname = "flow-x"\ndependencies = ["{DIST}>=0.1"]\n',
        f'[project]\nname = "flow-x"\n[project.optional-dependencies]\nfull = ["{DIST}"]\n',
        f'[project]\nname = "flow-x"\n[dependency-groups]\ndev = ["{DIST.upper()}"]\n',
        f'[project]\nname = "flow-x"\n[tool.uv.sources]\n'
        f'{DIST} = {{ path = "../../editions/standalone" }}\n',
        f'[project]\nname = "flow-x"\n[project.entry-points."papaia_flow.adapters"]\n'
        f'x = "{PKG}.a:B"\n',
    ],
)
def test_core_manifest_naming_an_edition_fails(repo: Path, section: str) -> None:
    _write(repo, "packages/flow-x/pyproject.toml", section)
    report = check_edition_boundary.scan(repo)
    assert report
    assert "pyproject.toml" in report[0]


def test_root_workspace_with_an_edition_member_fails(repo: Path) -> None:
    _write(
        repo,
        "pyproject.toml",
        '[project]\nname = "repo"\n[tool.uv.workspace]\nmembers = ["packages/*", "editions/*"]\n',
    )
    assert check_edition_boundary.scan(repo)


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        (
            "deploy/images/flow/Dockerfile",
            "FROM python:3.12 AS services\nCOPY editions/standalone/idp/a.py /opt/a/\n",
        ),
        ("deploy/images/flow/Dockerfile", "FROM python:3.12\nADD ./editions/standalone/x /opt/x\n"),
        (
            "deploy/images/flow/Dockerfile",
            "FROM python:3.12\nCOPY --chmod=0444 deploy/a.py \\\n"
            "    editions/standalone/b.py /opt/\n",
        ),
        ("deploy/images/other.Dockerfile", 'FROM python:3.12\nCOPY ["editions/x", "/opt/x"]\n'),
        (".dockerignore", "**\n!packages/\n!editions/standalone/idp/sign_in.py\n"),
        (
            "Makefile",
            "image:\n\tdocker build -f deploy/images/flow/Dockerfile editions/standalone\n",
        ),
        (
            "packages/flow-x/tests/test_a.py",
            "from pathlib import Path\nP = Path(__file__).parents[2] / 'editions' / 'standalone'\n",
        ),
        (
            "deploy/tests/test_b.py",
            "from pathlib import Path\nP = Path('.') / 'editions/standalone/idp' / 'a.py'\n",
        ),
        ("scripts/c.py", "from pathlib import Path\nP = Path('editions/standalone/VERSION')\n"),
        ("scripts/d.py", "TEXT = open('editions/standalone/VERSION').read()\n"),
    ],
)
def test_core_file_copying_or_reading_from_editions_fails(repo: Path, rel: str, text: str) -> None:
    """The core image and the core tests take nothing from ``editions/``
    (ADR 0109): a Dockerfile, the build context, a Makefile build or a
    core file that reads a path under ``editions/``."""
    _write(repo, rel, text)
    report = check_edition_boundary.scan(repo)
    assert report, rel
    assert rel in report[0]


@pytest.mark.parametrize(
    ("rel", "text"),
    [
        (
            "deploy/images/flow/Dockerfile",
            "FROM python:3.12 AS build\nCOPY packages/ /src/\n"
            "FROM python:3.12\nCOPY --from=build /src/editions /opt/e\n"
            "COPY deploy/flow-smoke/sign_in.py /opt/flow-smoke/\n",
        ),
        (".dockerignore", "**\n!packages/\n# !editions/ stays out\n"),
        ("Makefile", "smoke:\n\tdocker build -f deploy/images/flow/Dockerfile .\n"),
        ("scripts/e.py", "import subprocess\nsubprocess.run(['git', 'ls-files', 'editions'])\n"),
        ("scripts/f.py", "EDITIONS = 'editions'\nGLOBS = ('editions/**/docker-compose*.yml',)\n"),
        (
            "scripts/g.py",
            "from pathlib import Path\nABSENT = not (Path('.') / 'editions').exists()\n",
        ),
        (
            "scripts/tests/test_h.py",
            "from pathlib import Path\ndef test_x(tmp_path: Path) -> None:\n"
            "    (tmp_path / 'editions' / 'standalone').mkdir(parents=True)\n",
        ),
    ],
)
def test_core_file_naming_editions_without_reading_passes(repo: Path, rel: str, text: str) -> None:
    _write(repo, rel, text)
    assert check_edition_boundary.scan(repo) == []


def test_syntax_error_is_reported_not_skipped(repo: Path) -> None:
    _write(repo, "packages/flow-x/src/x/broken.py", "def (:\n")
    assert check_edition_boundary.scan(repo)


def test_ignored_files_are_out_of_scope(repo: Path) -> None:
    _write(repo, ".gitignore", "build/\n")
    _write(repo, "build/a.py", f"import {PKG}\n")
    assert check_edition_boundary.scan(repo) == []


def test_main_exit_codes(repo: Path) -> None:
    assert check_edition_boundary.main(["--root", str(repo)]) == 0
    _write(repo, "packages/flow-x/src/x/a.py", f"import {PKG}\n")
    assert check_edition_boundary.main(["--root", str(repo)]) == 1


def test_repository_passes() -> None:
    assert check_edition_boundary.scan(check_edition_boundary.REPO_ROOT) == []


def test_core_tree_without_editions_passes(tmp_path: Path) -> None:
    """What ``make core-isolated`` builds: the committed tree minus ``editions/``."""
    root = check_edition_boundary.REPO_ROOT
    head = subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=root, check=False)
    if head.returncode != 0:
        pytest.skip("no commit to archive (inside the isolated tree itself)")
    archive = subprocess.run(
        ["git", "archive", "HEAD", "--", ".", ":!editions"],
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout
    subprocess.run(["tar", "-x", "-C", str(tmp_path)], input=archive, check=True)
    assert not (tmp_path / "editions").exists()
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    assert check_edition_boundary.scan(tmp_path) == []
    assert "editions" not in (tmp_path / "pyproject.toml").read_text("utf-8")
    assert "core-isolated:" in (tmp_path / "Makefile").read_text("utf-8")
