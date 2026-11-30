"""Plain-language explanation of a release (review panel item 7)."""

from __future__ import annotations

from typing import Any

from papaia_flow_release.explain import REASON, explain

DATA: dict[str, Any] = {
    "spec": {
        "data_class": "personal",
        "compliance": {
            "purpose": "Eingangsrechnungen prüfen und buchen",
            "legal_basis": "legal_obligation",
            "legal_reference": "§ 147 AO",
            "retention": {"class": "buchungsbeleg"},
            "ai_act": "minimal",
        },
        "run_as": {"mode": "service", "identity": "svc-flow-invoices"},
        "triggers": [{"id": "start", "type": "manual@1"}],
        "steps": [
            {"id": "ok", "type": "approval@1"},
            {"id": "book", "type": "erp/book@1"},
        ],
    }
}
CAPS = ["tool:erp/book:write", "tool:dms/read:read"]
REASONS = ["data_class:personal", "run_as:service", "effect:write", "shared_folder"]


def _explain(data: dict[str, Any] = DATA) -> dict[str, list[str]]:
    return explain(data, risk_level="H", risk_reasons=REASONS, capabilities=CAPS)


def test_german_sentences_name_purpose_basis_targets_and_risk() -> None:
    de = _explain()["de"]
    assert de[0] == "Zweck: „Eingangsrechnungen prüfen und buchen“."
    assert "Rechtsgrundlage: rechtliche Verpflichtung (Art. 6 Abs. 1 lit. c DSGVO), § 147 AO." in de
    assert "Aufbewahrung: Buchungsbeleg." in de
    assert "Er liest: dms/read." in de and "Er schreibt: erp/book." in de
    assert "Freigabeschritte im Ablauf: 1." in de
    assert de[-1] == (
        "Risikostufe H, weil die Datenklasse ist personenbezogen; er läuft unter einer eigenen"
        " Dienst-Identität; er schreibt in Zielsysteme; er liegt in einem geteilten Ordner."
    )


def test_english_has_the_same_number_of_sentences() -> None:
    out = _explain()
    assert len(out["de"]) == len(out["en"])
    assert out["en"][0] == "Purpose: “Eingangsrechnungen prüfen und buchen”."


def test_same_release_gives_the_same_text() -> None:
    assert _explain() == _explain()


def test_missing_fields_are_named_as_missing() -> None:
    bare = {"spec": {"data_class": "internal", "run_as": {"mode": "caller"}}}
    de = explain(bare, risk_level="T", risk_reasons=[], capabilities=[])["de"]
    assert de[:3] == [
        "Zweck: nicht angegeben.",
        "Datenklasse: intern.",
        "Rechtsgrundlage: nicht angegeben.",
    ]
    assert de[-1] == "Risikostufe T."


def test_every_reason_code_of_the_risk_assessment_has_a_sentence() -> None:
    codes = {
        "data_class",
        "run_as",
        "trigger",
        "effect",
        "send_without_approval",
        "llm_with_data",
        "llm_step",
        "provider_external",
        "author_ceiling",
        "shared_folder",
        "not_only_manual",
        "not_only_reading",
        "exit",
    }
    assert codes <= set(REASON)


def test_high_risk_names_its_annex_iii_area() -> None:
    data = {"spec": {"compliance": {"ai_act": "high_risk", "annex_iii_area": "employment"}}}
    de = explain(data, risk_level="H", risk_reasons=[], capabilities=[])["de"]
    assert "KI-Verordnung: Hochrisiko nach Anhang III, Beschäftigung und Personalmanagement." in de


def test_gdpr_statements_and_the_works_council_route_are_explained() -> None:
    data = {
        "spec": {
            "data_class": "special",
            "compliance": {
                "purpose": "Wiedereingliederung",
                "legal_basis": "legal_obligation",
                "legal_reference": "§ 167 SGB IX",
                "data_subjects": ["employees"],
                "special_condition": "employment_social_security",
                "purpose_category": "reintegration",
                "automated_decision": {"legal_effect": False},
                "dpia": {"status": "done", "reference": "DSFA-2026-04"},
                "transfers": {"third_country": True, "mechanism": "adequacy", "countries": ["CH"]},
            },
        }
    }
    out = explain(
        data,
        risk_level="K",
        risk_reasons=["data_class:special", "codetermination:approval"],
        capabilities=[],
    )
    de, en = out["de"], out["en"]
    assert "Betroffene: Beschäftigte." in de
    assert (
        "Besondere Kategorien nach Art. 9 Abs. 2 DSGVO:"
        " Arbeitsrecht und soziale Sicherheit (lit. b)." in de
    )
    assert "Zweckkategorie: reintegration." in de
    assert "Datenschutz-Folgenabschätzung: DSFA-2026-04." in de
    assert "Übermittlung in Drittländer: Angemessenheitsbeschluss (CH)." in de
    assert de[-1].endswith("Betriebsrat: Zustimmung nötig.")
    assert en[-1].endswith("works council: consent needed.")
    assert not any("rechtlicher Wirkung" in s for s in de)


def test_automated_decision_names_its_exception() -> None:
    data = {
        "spec": {
            "compliance": {
                "automated_decision": {
                    "legal_effect": True,
                    "exception": "law",
                    "reference": "§ 35a VwVfG",
                }
            }
        }
    }
    de = explain(data, risk_level="H", risk_reasons=[], capabilities=[])["de"]
    assert (
        "Der Ablauf trifft Entscheidungen mit rechtlicher Wirkung,"
        " durch Rechtsvorschrift zugelassen, § 35a VwVfG." in de
    )


def test_the_switch_to_the_service_section_is_named() -> None:
    """AR-06: section changes are part of the release (A11, ADR 0092)."""
    data = {
        "spec": {
            "data_class": "internal",
            "run_as": {"mode": "caller", "identity": "svc-flow-buy"},
            "steps": [
                {"id": "look", "type": "set@1"},
                {"id": "later", "type": "block@1", "as": "service", "steps": []},
            ],
        }
    }
    out = explain(data, risk_level="T", risk_reasons=[], capabilities=[])
    assert (
        "Ab dem Abschnitt later läuft er unter der Dienst-Identität svc-flow-buy;"
        " das Token der Person wird dann verworfen."
    ) in out["de"]
    assert (
        "From section later on it runs under the service identity svc-flow-buy;"
        " the person's token is then dropped."
    ) in out["en"]
