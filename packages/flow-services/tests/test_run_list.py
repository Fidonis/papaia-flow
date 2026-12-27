"""The answer of ``GET /runs`` that the run list of the console reads
(FLOW-052, FLO-08): every run names who it ran as in the shape of the run
view, ``{kind, subject, name}``, never the D-06 record. The console's tests
read the same answer from ``apps/console/test/fixtures/run-list.json``, so
the page and flow-api agree on one shape. No database."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from papaia_flow_engine.interface import RunSummary
from papaia_flow_services import run_view
from papaia_flow_services.api import run_list_body
from papaia_flow_services.versions import run_key

FIXTURE = Path(__file__).resolve().parents[3] / "apps/console/test/fixtures/run-list.json"
ANNA = "5f0c1e2a-1111-4222-8333-944455556666"
BEN = "7d1e2f3a-2222-4333-8444-a55566667777"
INVOICE = "sha256:" + "a" * 64
LEAVE = "sha256:" + "b" * 64
EXPORT = "sha256:" + "c" * 64


def _record(kind: str, subject: str, sub: str) -> dict[str, Any]:
    """The D-06 identity record as the execution layer keeps it."""
    return {
        "trigger": "manual",
        "identity_kind": kind,
        "subject": subject,
        "initiator": {"module_azp": "flow-console", "sub": sub},
    }


def _runs() -> list[RunSummary]:
    utc = dt.UTC
    return [
        RunSummary(
            9,
            "invoice-check",
            "/finance",
            INVOICE,
            "paused",
            "approval",
            dt.datetime(2026, 11, 21, 7, 30, tzinfo=utc),
            False,
            started_by=ANNA,
            identity=_record("service", "svc-flow-accounting", ANNA),
            at_step="ablegen",
        ),
        RunSummary(
            7,
            "leave-request",
            "/personal",
            LEAVE,
            "failed",
            None,
            dt.datetime(2026, 11, 20, 8, 0, tzinfo=utc),
            True,
            started_by=ANNA,
            run_mode="caller",
            failed_step="notify",
            error_class="target_unreachable",
            identity=_record("person", ANNA, ANNA),
            finished_at=dt.datetime(2026, 11, 20, 8, 0, 14, tzinfo=utc),
        ),
        # Started before runs carried an identity: as the caller, so the
        # person who started it; the directory knows no name for Ben.
        RunSummary(
            6,
            "leave-request",
            "/personal",
            LEAVE,
            "succeeded",
            None,
            dt.datetime(2026, 11, 19, 10, 15, tzinfo=utc),
            True,
            started_by=BEN,
            run_mode="caller",
            finished_at=dt.datetime(2026, 11, 19, 10, 19, 30, tzinfo=utc),
        ),
        # Started before runs carried an identity, as a service: unknown.
        RunSummary(
            5,
            "nightly-export",
            "/finance",
            EXPORT,
            "succeeded",
            None,
            dt.datetime(2026, 11, 18, 2, 0, tzinfo=utc),
            True,
            finished_at=dt.datetime(2026, 11, 18, 2, 0, 42, tzinfo=utc),
        ),
    ]


def test_the_list_names_who_each_run_ran_as_like_the_run_view() -> None:
    runs = _runs()
    # By digest and start: a restore of the same content does not renumber
    # the runs that started before it (ADR 0170).
    numbers = {INVOICE: "1.2.0", LEAVE: "0.3.0"}
    body = run_list_body(
        runs,
        next_before=4,
        names={ANNA: "Anna Albrecht"},
        versions={
            run_key(r.deployment_digest, r.started_at): numbers[r.deployment_digest]
            for r in runs
            if r.deployment_digest in numbers
        },
        titles={INVOICE: "Rechnungsprüfung", LEAVE: "Urlaubsantrag"},
        step_titles={(INVOICE, "ablegen"): "Im Archiv ablegen"},
    )
    assert [r["at_step_title"] for r in body["runs"]] == ["Im Archiv ablegen", None, None, None]
    assert [r["identity"] for r in body["runs"]] == [
        {"kind": "service", "subject": "svc-flow-accounting", "name": "svc-flow-accounting"},
        {"kind": "person", "subject": ANNA, "name": "Anna Albrecht"},
        {"kind": "person", "subject": BEN, "name": "Person 7d1e2f3a"},
        None,
    ]
    # The D-06 record with the initiator's token subject stays in the run view.
    assert all("initiator" not in json.dumps(r) for r in body["runs"])
    assert body == json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_the_list_asks_the_directory_only_for_persons() -> None:
    assert run_view.persons_of(_runs()) == {ANNA, BEN}
    assert run_view.persons_of([]) == set()


def test_next_before_is_the_last_run_scanned_and_stays_as_given() -> None:
    body = run_list_body([], next_before=12, names={}, versions={}, titles={})
    assert body == {"runs": [], "next_before": 12}
    last = run_list_body([], next_before=None, names={}, versions={}, titles={})
    assert last["next_before"] is None
