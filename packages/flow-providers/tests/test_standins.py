"""Stand-in ``sql`` provider of the M1 reference workflow R3 (recording sink)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from papaia_flow_providers import standins
from papaia_flow_sdk import ActionFailure


def test_query_records_once_per_key_and_answers_fixed_rows(tmp_path: Path) -> None:
    sink = standins.RecordingSink(tmp_path)
    data = {"statement": "SELECT 1", "params": {"a": 1}}
    first = sink.query(data, "k1")
    assert first == {"rows": standins.DEFAULT_ROWS, "row_count": len(standins.DEFAULT_ROWS)}
    assert standins.RecordingSink(tmp_path).query(data, "k1") == first
    records = [json.loads(p.read_text()) for p in sorted((tmp_path / "calls").iterdir())]
    assert len(records) == 1
    assert records[0]["key"] == "k1"
    assert records[0]["statement"] == "SELECT 1"
    assert records[0]["calls"] == 2  # repeats are counted, never recorded twice


def test_query_rows_from_a_file_and_input_errors(tmp_path: Path) -> None:
    (tmp_path / "rows.json").write_text(json.dumps([{"id": 7}]))
    sink = standins.RecordingSink(tmp_path, rows_file=tmp_path / "rows.json")
    assert sink.query({"statement": "x"}, "k")["rows"] == [{"id": 7}]
    for i, bad in enumerate([{}, {"statement": 1}, {"statement": "x", "params": []}, None]):
        with pytest.raises(ActionFailure) as err:
            sink.query(bad, f"e{i}")
        assert err.value.error_class == "invalid_input"


def test_manifest_names_the_stand_in() -> None:
    assert standins.MANIFEST["metadata"]["name"] == "sql"
    action = standins.MANIFEST["spec"]["actions"][0]
    assert (action["name"], action["effect"], action["retry"]) == ("query", "read", "safe")
    assert "stand-in" in action["title"]["en"]
