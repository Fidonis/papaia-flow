"""Records of processing and the works-council feed (ADR 0073 points 4, 5).

Both are read from active or submitted releases. They use the shapes of papaia
Studio, so the DPO and the works council can merge them with Studio's:

* a record has Studio's ``VVT_COLUMNS`` (``services/reporting.py`` there), in
  the same order, followed by the statements only Flow has;
* a feed item names the release, the purpose category, the stated purpose and
  a summary without technical identifiers or personal data.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from papaia_flow_definition.schema import DATA_CLASSES

RECORDS_FORMAT = "papaia.records-of-processing/1"
FEED_FORMAT = "papaia.works-council-item/1"

# papaia Studio's VVT_COLUMNS, same names and order.
STUDIO_COLUMNS = (
    "record_id",
    "kind",
    "name",
    "purpose",
    "controller_unit",
    "accountable",
    "data_class",
    "data_subject_categories",
    "personal_data_categories",
    "data_sources",
    "recipients",
    "processors_and_locations",
    "third_country_transfer",
    "retention_days",
    "technical_measures",
    "legal_basis",
)
FLOW_COLUMNS = (
    "legal_reference",
    "special_condition",
    "automated_decision",
    "dpia",
    "retention",
    "ai_act",
    "review",
)
COLUMNS = STUDIO_COLUMNS + FLOW_COLUMNS


def _spec(data: Mapping[str, Any]) -> Mapping[str, Any]:
    spec = data.get("spec")
    return spec if isinstance(spec, dict) else {}


def _compliance(spec: Mapping[str, Any]) -> Mapping[str, Any]:
    c = spec.get("compliance")
    return c if isinstance(c, dict) else {}


def _part(c: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    value = c.get(name)
    return value if isinstance(value, dict) else {}


def in_records(data: Mapping[str, Any]) -> bool:
    """From ``partner_contact`` up, as in Studio."""
    data_class = _spec(data).get("data_class")
    return data_class in DATA_CLASSES and DATA_CLASSES.index(data_class) >= DATA_CLASSES.index(
        "partner_contact"
    )


def _targets(capabilities: Iterable[str]) -> tuple[list[str], list[str], list[str]]:
    """(read sources, write or send recipients, language models)."""
    sources: set[str] = set()
    recipients: set[str] = set()
    models: set[str] = set()
    for cap in capabilities:
        kind, _, rest = cap.partition(":")
        if kind in {"tool", "connection"}:
            target, _, effect = rest.rpartition(":")
            (sources if effect == "read" else recipients).add(target)
        elif kind == "llm":
            models.add(rest.split(":", 1)[0])
    return sorted(sources), sorted(recipients), sorted(models)


def _retention_days(retention: Mapping[str, Any]) -> int | None:
    years = retention.get("years")
    return int(years) * 365 if retention.get("class") == "custom" and years else None


def record(release: Mapping[str, Any], data: Mapping[str, Any]) -> dict[str, Any]:
    """One record per released workflow. Approvers stay unnamed (slots only);
    the legal basis comes from the definition, Studio leaves it to the DPO."""
    spec = _spec(data)
    c = _compliance(spec)
    sources, recipients, models = _targets(release.get("capabilities") or [])
    transfers = _part(c, "transfers")
    retention = _part(c, "retention")
    third = transfers.get("third_country") is True
    row = {
        "record_id": f"workflow:{release['workflow']}",
        "kind": "workflow",
        "name": release["workflow"],
        "purpose": c.get("purpose") or "",
        "controller_unit": release.get("folder"),
        "accountable": None,
        "data_class": spec.get("data_class"),
        "data_subject_categories": list(c.get("data_subjects") or []),
        "personal_data_categories": [],
        "data_sources": sources,
        "recipients": recipients,
        "processors_and_locations": [f"llm {m}" for m in models],
        "third_country_transfer": (
            f"yes ({transfers.get('mechanism') or 'no mechanism'};"
            f" {', '.join(transfers.get('countries') or []) or 'countries not stated'})"
            if third
            else "no"
        ),
        "retention_days": _retention_days(retention),
        "technical_measures": "see the operations manual of papaia Flow",
        "legal_basis": c.get("legal_basis") or "not stated",
        "legal_reference": c.get("legal_reference"),
        "special_condition": c.get("special_condition"),
        "automated_decision": c.get("automated_decision"),
        "dpia": c.get("dpia"),
        "retention": retention or None,
        "ai_act": c.get("ai_act"),
        "review": {
            "release_id": release["id"],
            "risk_level": release.get("risk_level"),
            "slots": list(release.get("slots") or []),
            "state": release.get("state"),
            "since": release.get("activated_at") or release.get("created_at"),
        },
    }
    return {k: row[k] for k in COLUMNS}


def route_of(release: Mapping[str, Any]) -> str | None:
    """``info`` or ``approval`` from the reasons of the release."""
    for reason in release.get("risk_reasons") or []:
        head, _, arg = str(reason).partition(":")
        if head == "codetermination" and arg in {"info", "approval"}:
            return arg
    return None


def feed_item(
    release: Mapping[str, Any], data: Mapping[str, Any], decisions: Iterable[Mapping[str, Any]]
) -> dict[str, Any]:
    """A works-council item: what the workflow is for and does, the route
    and, for ``approval``, the state of the works council's slot."""
    route = route_of(release)
    spec = _spec(data)
    c = _compliance(spec)
    sources, recipients, models = _targets(release.get("capabilities") or [])
    taken = {d["slot"]: d["decision"] for d in decisions}
    if route == "approval":
        status = {"approve": "agreed", "reject": "objected"}.get(
            str(taken.get("works_council")), "awaiting_decision"
        )
    else:
        status = "information"
    return {
        "format": FEED_FORMAT,
        "id": f"flow:release:{release['id']}",
        "source": "flow",
        "workflow": release["workflow"],
        "folder": release.get("folder"),
        "environment": release.get("environment"),
        "category": "case_by_case" if route == "approval" else "allowed",
        "purpose_category": c.get("purpose_category") or "",
        "purpose": c.get("purpose") or "",
        "summary": {
            "data_class": spec.get("data_class"),
            "data_subjects": list(c.get("data_subjects") or []),
            "reads": sources,
            "writes_or_sends": recipients,
            "language_models": models,
            "run_as": (spec.get("run_as") or {}).get("mode"),
        },
        "status": status,
        "release_state": release.get("state"),
        "published_at": release.get("created_at"),
        "href": f"/tasks/releases/{release['id']}?slot=works_council",
    }
