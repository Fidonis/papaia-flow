"""Gate of the image and dependency scans (FLO-47-A3, PLT-36-A4, PLT-36-A9).

The scanner writes its complete report; the gate fails a "critical" or "high"
finding with a fixed version, lists one without a fixed version and passes
it, and counts the rest. A fixable finding of a third-party image is waived
only by an entry for exactly that pinned digest, package and id of at most
14 days. The seeded reports under ``fixtures/scan`` are the ones the CI self
test runs through the gate.
"""

from __future__ import annotations

import copy
import datetime
import json
from pathlib import Path
from typing import Any

import pytest
import release_images as ri
import scan_gate as sg

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "scan"
FIXABLE = FIXTURES / "fixable.json"
NO_FIX = FIXTURES / "no-fix.json"
OWN = "ghcr.io/fidonis/papaia-flow:0.1.0@sha256:" + "b" * 64
TODAY = datetime.date(2026, 11, 25)
PINNED = ri.foreign_refs(ROOT, ri.load_config(ROOT))
DELIVERIES = ri.delivery_pins(ROOT)
BUNDLE = "deploy/papaia-addon/docker-compose.yml"
# A pinned third-party image of the tree; the cases below scan it as seeded.
FOREIGN = next(ref for ref in PINNED if ref.startswith("alpine/socat:"))
UNPINNED = FOREIGN.split("@", 1)[0] + "@sha256:" + "c" * 64


def _entry(**change: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": "CVE-2026-990001",
        "image": FOREIGN,
        "package": "libseed1",
        "statement": (
            f"Debian ships the fix; {FOREIGN.split('@', 1)[0]} is not rebuilt with it"
            f" ({FOREIGN.split('@', 1)[1]}, checked 2026-11-20, linux/amd64 and linux/arm64)."
        ),
        "added": datetime.date(2026, 11, 20),
        "expires": datetime.date(2026, 12, 4),
        "countersignature": "pending",
    }
    entry.update(change)
    return {key: value for key, value in entry.items() if value is not None}


def _gate(
    tmp_path: Path,
    *scans: tuple[str, str, str, Path],
    entries: list[dict[str, Any]] | None = None,
    today: datetime.date = TODAY,
) -> tuple[int, str, Path]:
    out = tmp_path / "out"
    lines: list[str] = []
    status = sg.run(
        [sg.Scan(*scan) for scan in scans],
        out,
        exceptions={"vulnerabilities": entries or []},
        pinned=PINNED,
        deliveries=DELIVERIES,
        today=today,
        summary=None,
        echo=lines.append,
    )
    return status, "\n".join(lines), out


# --- the rule -----------------------------------------------------------------


def test_a_critical_and_a_high_finding_with_a_fix_fail(tmp_path: Path) -> None:
    status, output, out = _gate(tmp_path, ("own", OWN, "linux/amd64", FIXABLE))
    assert status == 1
    for vid, package in (("CVE-2026-990001", "libseed1"), ("CVE-2026-990002", "stdlib")):
        assert any(
            line.startswith("FAIL") and vid in line and package in line
            for line in output.splitlines()
        ), vid
    # A medium finding with a fix is counted, not gated.
    assert not any("CVE-2026-990003" in line for line in output.splitlines() if "FAIL" in line)
    assert (out / sg.NO_FIX_FILE).read_text(encoding="utf-8") == ""


def test_findings_without_a_fix_pass_and_are_listed(tmp_path: Path) -> None:
    status, output, out = _gate(tmp_path, ("own", OWN, "linux/amd64", NO_FIX))
    assert status == 0
    listed = (out / sg.NO_FIX_FILE).read_text(encoding="utf-8").splitlines()
    assert len(listed) == 2
    for vid, package, version, severity in (
        ("CVE-2026-990011", "libseed1", "1.0-1", "CRITICAL"),
        ("CVE-2026-990012", "libother1", "3.2-1", "HIGH"),
    ):
        (line,) = [line for line in listed if vid in line]
        assert line.split("\t") == [OWN, "linux/amd64", vid, package, version, severity]
        assert any(row.startswith("NO-FIX") and vid in row for row in output.splitlines())
    # Low is counted, not listed.
    assert "CVE-2026-990013" not in "\n".join(listed)


def test_titles_and_descriptions_are_never_printed(tmp_path: Path) -> None:
    for report in (FIXABLE, NO_FIX):
        _, output, out = _gate(tmp_path, ("own", OWN, "linux/amd64", report))
        written = "".join(path.read_text(encoding="utf-8") for path in out.iterdir())
        for text in (output, written):
            assert "SEEDED-TITLE-TEXT" not in text
            assert "SEEDED-DESCRIPTION-TEXT" not in text


def test_the_summary_counts_per_image_and_platform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    step = tmp_path / "step-summary.md"
    step.write_text("earlier step\n", encoding="utf-8")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(step))
    out = tmp_path / "out"
    code = sg.main(
        [
            "--out",
            str(out),
            "--scan",
            "own",
            OWN,
            "linux/amd64",
            str(FIXABLE),
            "--scan",
            "own",
            OWN,
            "linux/arm64",
            str(NO_FIX),
        ]
    )
    assert code == 1
    summary = step.read_text(encoding="utf-8")
    assert summary.startswith("earlier step\n")
    assert f"| {OWN} | linux/amd64 | 2 | 0 | 0 | 1 |" in summary
    assert f"| {OWN} | linux/arm64 | 0 | 0 | 2 | 1 |" in summary
    assert summary.count("|") == (out / sg.SUMMARY_FILE).read_text(encoding="utf-8").count("|")


def test_one_finding_reported_twice_is_one_line(tmp_path: Path) -> None:
    data = json.loads(NO_FIX.read_text(encoding="utf-8"))
    data["Results"].append(copy.deepcopy(data["Results"][0]))
    report = tmp_path / "twice.json"
    report.write_text(json.dumps(data), encoding="utf-8")
    status, _, out = _gate(tmp_path, ("own", OWN, "linux/amd64", report))
    assert status == 0
    assert len((out / sg.NO_FIX_FILE).read_text(encoding="utf-8").splitlines()) == 2


def test_a_clean_report_passes(tmp_path: Path) -> None:
    report = tmp_path / "clean.json"
    report.write_text(json.dumps({"SchemaVersion": 2, "ArtifactName": "x"}), encoding="utf-8")
    status, _, out = _gate(tmp_path, ("own", OWN, "linux/amd64", report))
    assert status == 0
    assert (out / sg.NO_FIX_FILE).read_text(encoding="utf-8") == ""


# --- exceptions -------------------------------------------------------------


def test_a_14_day_entry_for_the_scanned_digest_waives_exactly_that_finding(tmp_path: Path) -> None:
    status, output, _ = _gate(
        tmp_path, ("foreign", FOREIGN, "linux/amd64", FIXABLE), entries=[_entry()]
    )
    assert status == 1
    lines = output.splitlines()
    assert any(line.startswith("EXCEPTED") and "CVE-2026-990001" in line for line in lines)
    assert any(line.startswith("FAIL") and "CVE-2026-990002" in line for line in lines)
    assert not any(line.startswith("FAIL") and "CVE-2026-990001" in line for line in lines)

    both = [_entry(), _entry(id="CVE-2026-990002", package="stdlib")]
    status, _, _ = _gate(tmp_path, ("foreign", FOREIGN, "linux/arm64", FIXABLE), entries=both)
    assert status == 0


@pytest.mark.parametrize(
    ("change", "word"),
    [
        ({"expires": datetime.date(2026, 12, 5)}, "14 days"),
        ({"image": FOREIGN.split("@", 1)[0]}, "digest"),
        ({"image": UNPINNED}, "not pinned"),
        ({"countersignature": None}, "countersignature"),
        ({"package": None}, "package"),
    ],
)
def test_a_wider_or_foreign_entry_is_refused(
    tmp_path: Path, change: dict[str, Any], word: str
) -> None:
    status, output, _ = _gate(
        tmp_path,
        ("foreign", FOREIGN, "linux/amd64", FIXABLE),
        entries=[_entry(**change), _entry(id="CVE-2026-990002", package="stdlib")],
    )
    assert status == 1
    assert word in output
    assert any(
        line.startswith("FAIL") and "CVE-2026-990001" in line for line in output.splitlines()
    )


def test_an_entry_that_names_its_compose_waives_exactly_as_before(tmp_path: Path) -> None:
    # FLOW-120: `compose` names the delivery file that pins the image.
    assert FOREIGN in DELIVERIES.pins[BUNDLE]
    for entries in (
        [_entry(compose=BUNDLE), _entry(id="CVE-2026-990002", package="stdlib")],
        [_entry(), _entry(id="CVE-2026-990002", package="stdlib", compose=BUNDLE)],
    ):
        status, output, _ = _gate(
            tmp_path, ("foreign", FOREIGN, "linux/amd64", FIXABLE), entries=entries
        )
        assert status == 0, output
        lines = output.splitlines()
        assert any(line.startswith("EXCEPTED") and "CVE-2026-990001" in line for line in lines)
        assert any(line.startswith("EXCEPTED") and "CVE-2026-990002" in line for line in lines)
        assert not any(line.startswith(("FAIL", "EXCEPTION")) for line in lines)


@pytest.mark.parametrize(
    ("compose", "word"),
    [
        ("README.md", "not a compose file of a delivery"),
        ("../docker-compose.yml", "not a compose file of a delivery"),
        ("editions/standalone/.env.example", "not a compose file of a delivery"),
    ],
)
def test_an_entry_with_a_compose_that_does_not_own_the_image_waives_nothing(
    tmp_path: Path, compose: str, word: str
) -> None:
    status, output, _ = _gate(
        tmp_path,
        ("foreign", FOREIGN, "linux/amd64", FIXABLE),
        entries=[_entry(compose=compose), _entry(id="CVE-2026-990002", package="stdlib")],
    )
    assert status == 1
    assert word in output
    assert any(
        line.startswith("FAIL") and "CVE-2026-990001" in line for line in output.splitlines()
    )


# The Flow image the bundle pins: it is built here, never a third-party image.
FLOW = next(ref for ref in DELIVERIES.pins[BUNDLE] if ref.startswith("ghcr.io/fidonis/"))


def _flow_entry(**change: Any) -> dict[str, Any]:
    name, digest = FLOW.split("@", 1)
    statement = (
        f"The distribution ships the fix; {name} is not rebuilt with it ({digest},"
        " checked 2026-11-20, linux/amd64 and linux/arm64)."
    )
    return _entry(image=FLOW, statement=statement, compose=BUNDLE, **change)


@pytest.mark.parametrize("kind", ["own", "foreign"])
def test_an_entry_for_the_image_built_here_is_refused_although_its_compose_pins_it(
    tmp_path: Path, kind: str
) -> None:
    # FLOW-120: the owner check adds to the rule, it never replaces it.
    assert FLOW not in PINNED
    status, output, _ = _gate(
        tmp_path,
        (kind, FLOW, "linux/amd64", FIXABLE),
        entries=[_flow_entry(), _flow_entry(id="CVE-2026-990002", package="stdlib")],
    )
    assert status == 1
    assert f"image {FLOW} is not pinned by a delivery" in output
    lines = output.splitlines()
    assert not any(line.startswith("EXCEPTED") for line in lines)
    for vid in ("CVE-2026-990001", "CVE-2026-990002"):
        assert any(line.startswith("FAIL") and vid in line for line in lines), vid


def test_an_entry_for_another_digest_waives_nothing(tmp_path: Path) -> None:
    status, output, _ = _gate(
        tmp_path,
        ("foreign", UNPINNED, "linux/amd64", FIXABLE),
        entries=[_entry(), _entry(id="CVE-2026-990002", package="stdlib")],
    )
    assert status == 1
    assert "EXCEPTED" not in output


def test_an_expired_entry_fails_the_run(tmp_path: Path) -> None:
    entries = [_entry(), _entry(id="CVE-2026-990002", package="stdlib")]
    status, output, _ = _gate(
        tmp_path,
        ("foreign", FOREIGN, "linux/amd64", FIXABLE),
        entries=entries,
        today=datetime.date(2026, 12, 5),
    )
    assert status == 1
    assert "expired" in output


def test_an_entry_that_covers_only_findings_without_a_fix_fails_the_run(tmp_path: Path) -> None:
    status, output, _ = _gate(
        tmp_path,
        ("foreign", FOREIGN, "linux/amd64", NO_FIX),
        entries=[_entry(id="CVE-2026-990011")],
    )
    assert status == 1
    assert "without a fix" in output


def test_the_own_image_has_no_waiver_for_a_finding_with_a_fix(tmp_path: Path) -> None:
    own_entries = [
        {
            "id": vid,
            "purls": ["pkg:deb/debian/libseed1", "pkg:golang/stdlib"],
            "statement": "an entry of the own image in the form with a scope",
            "expired_at": datetime.date(2027, 1, 31),
        }
        for vid in ("CVE-2026-990001", "CVE-2026-990002")
    ]
    status, output, _ = _gate(tmp_path, ("own", OWN, "linux/amd64", FIXABLE), entries=own_entries)
    assert status == 1
    assert "EXCEPTED" not in output
    # Neither does a third-party entry hold for the own image.
    status, output, _ = _gate(
        tmp_path,
        ("own", OWN, "linux/amd64", FIXABLE),
        entries=[_entry(image=OWN), _entry(id="CVE-2026-990002", package="stdlib", image=OWN)],
    )
    assert status == 1
    assert "EXCEPTED" not in output


# --- inputs -------------------------------------------------------------------


@pytest.mark.parametrize(
    "mutate",
    [
        lambda data: data.update({"SchemaVersion": 1}),
        lambda data: data.update({"Results": {}}),
        lambda data: data["Results"][0]["Vulnerabilities"][0].update({"Severity": "SEVERE"}),
        lambda data: data["Results"][0]["Vulnerabilities"][0].update({"PkgName": "a b"}),
        lambda data: data["Results"][0]["Vulnerabilities"][0].update({"VulnerabilityID": ""}),
        lambda data: data["Results"][0]["Vulnerabilities"][0].update({"FixedVersion": 3}),
        lambda data: data["Results"][0]["Vulnerabilities"][0].update({"InstalledVersion": "1\n2"}),
    ],
)
def test_a_broken_report_cannot_be_decided(tmp_path: Path, mutate: Any) -> None:
    data = json.loads(FIXABLE.read_text(encoding="utf-8"))
    mutate(data)
    report = tmp_path / "broken.json"
    report.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(sg.GateError):
        _gate(tmp_path, ("own", OWN, "linux/amd64", report))


@pytest.mark.parametrize(
    "scan",
    [
        ["other", OWN, "linux/amd64", str(FIXABLE)],
        ["own", OWN, "windows/amd64", str(FIXABLE)],
        ["own", "not an image", "linux/amd64", str(FIXABLE)],
        ["own", OWN, "linux/amd64", "missing.json"],
    ],
)
def test_a_broken_scan_exits_2(tmp_path: Path, scan: list[str]) -> None:
    assert sg.main(["--out", str(tmp_path / "out"), "--scan", *scan]) == 2


def test_no_scan_exits_2(tmp_path: Path) -> None:
    assert sg.main(["--out", str(tmp_path / "out")]) == 2


def test_the_lock_files_are_scanned_as_the_repository(tmp_path: Path) -> None:
    status, output, out = _gate(tmp_path, ("own", "lock-files", "source", NO_FIX))
    assert status == 0
    assert "lock-files\tsource\tCVE-2026-990011" in (out / sg.NO_FIX_FILE).read_text(
        encoding="utf-8"
    )
    assert "NO-FIX lock-files source CVE-2026-990011" in output


def test_the_exception_file_of_the_tree_is_accepted_by_the_gate() -> None:
    problems = sg.entry_problems(
        sg.load_exceptions(ROOT / ri.EXCEPTIONS_PATH),
        PINNED,
        datetime.datetime.now(tz=datetime.UTC).date(),
        DELIVERIES,
    )
    assert problems == []
