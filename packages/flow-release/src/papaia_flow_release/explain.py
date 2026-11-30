"""Plain-language explanation of a release (review panel item 7).

Approvers read what a workflow does, why, on which legal basis and why it has
its risk level. The text is built from fixed sentences only: the same release
gives the same text. No language model and no free text from the release
reaches the sentences, apart from the purpose, which is quoted as the authors
wrote it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from papaia_flow_definition.sections import service_blocks
from papaia_flow_definition.walk import iter_steps

LANGS = ("de", "en")

DATA_CLASS = {
    "public": ("öffentlich", "public"),
    "internal": ("intern", "internal"),
    "partner_contact": ("Kontaktdaten von Partnern", "partner contact data"),
    "personal": ("personenbezogen", "personal"),
    "employee": ("Beschäftigtendaten", "employee data"),
    "confidential": ("vertraulich", "confidential"),
    "special": ("besondere Kategorien (Art. 9 DSGVO)", "special categories (Art. 9 GDPR)"),
    "professional_secret": ("Berufsgeheimnis", "professional secret"),
}
LEGAL_BASIS = {
    "consent": ("Einwilligung (Art. 6 Abs. 1 lit. a DSGVO)", "consent (Art. 6 (1) (a) GDPR)"),
    "contract": ("Vertrag (Art. 6 Abs. 1 lit. b DSGVO)", "contract (Art. 6 (1) (b) GDPR)"),
    "legal_obligation": (
        "rechtliche Verpflichtung (Art. 6 Abs. 1 lit. c DSGVO)",
        "legal obligation (Art. 6 (1) (c) GDPR)",
    ),
    "vital_interests": (
        "lebenswichtige Interessen (Art. 6 Abs. 1 lit. d DSGVO)",
        "vital interests (Art. 6 (1) (d) GDPR)",
    ),
    "public_task": (
        "öffentliche Aufgabe (Art. 6 Abs. 1 lit. e DSGVO)",
        "public task (Art. 6 (1) (e) GDPR)",
    ),
    "legitimate_interests": (
        "berechtigtes Interesse (Art. 6 Abs. 1 lit. f DSGVO)",
        "legitimate interests (Art. 6 (1) (f) GDPR)",
    ),
    "not_personal": ("keine personenbezogenen Daten", "no personal data"),
}
RETENTION = {
    "default": ("Standardfristen der Installation", "the installation's default periods"),
    "buchungsbeleg": ("Buchungsbeleg", "accounting voucher (Buchungsbeleg)"),
    "handelsbrief": ("Handelsbrief", "commercial letter (Handelsbrief)"),
    "aktenplan": ("nach Aktenplan", "per filing plan"),
    "custom": ("eigene Frist", "custom period"),
}
AI_ACT = {
    "not_ai": ("kein KI-System", "no system under Regulation (EU) 2024/1689"),
    "minimal": ("minimales Risiko", "minimal risk"),
    "transparency": ("Transparenzpflicht (Art. 50)", "transparency duty (Art. 50)"),
    "high_risk": ("Hochrisiko nach Anhang III", "high risk under Annex III"),
    "prohibited": ("verbotene Praktik (Art. 5)", "prohibited practice (Art. 5)"),
}
ANNEX_III = {
    "biometrics": ("Biometrie", "biometrics"),
    "critical_infrastructure": ("kritische Infrastruktur", "critical infrastructure"),
    "education": ("Bildung", "education"),
    "employment": ("Beschäftigung und Personalmanagement", "employment and workers management"),
    "essential_services": ("wesentliche Dienste und Leistungen", "essential services and benefits"),
    "law_enforcement": ("Strafverfolgung", "law enforcement"),
    "migration": ("Migration, Asyl und Grenzkontrolle", "migration, asylum and border control"),
    "justice": ("Justiz und demokratische Prozesse", "justice and democratic processes"),
}
SUBJECTS = {
    "employees": ("Beschäftigte", "employees"),
    "applicants": ("Bewerbende", "applicants"),
    "customers": ("Kundschaft", "customers"),
    "prospects": ("Interessenten", "prospects"),
    "suppliers": ("Lieferanten", "suppliers"),
    "members": ("Mitglieder", "members"),
    "citizens": ("Bürgerinnen und Bürger", "citizens"),
    "patients": ("Patientinnen und Patienten", "patients"),
    "students": ("Lernende", "students"),
    "children": ("Kinder", "children"),
    "other": ("weitere", "others"),
}
SPECIAL = {
    "explicit_consent": ("ausdrückliche Einwilligung (lit. a)", "explicit consent (a)"),
    "employment_social_security": (
        "Arbeitsrecht und soziale Sicherheit (lit. b)",
        "employment and social security (b)",
    ),
    "vital_interests": ("lebenswichtige Interessen (lit. c)", "vital interests (c)"),
    "foundation_members": ("Mitglieder einer Organisation (lit. d)", "members of a body (d)"),
    "made_public": ("offensichtlich öffentlich gemacht (lit. e)", "made public (e)"),
    "legal_claims": ("Rechtsansprüche (lit. f)", "legal claims (f)"),
    "substantial_public_interest": (
        "erhebliches öffentliches Interesse (lit. g)",
        "substantial public interest (g)",
    ),
    "health_care": ("Gesundheitsversorgung (lit. h)", "health care (h)"),
    "public_health": ("öffentliche Gesundheit (lit. i)", "public health (i)"),
    "archiving_research": ("Archiv und Forschung (lit. j)", "archiving and research (j)"),
}
EXCEPTION = {
    "contract": ("für einen Vertrag erforderlich", "necessary for a contract"),
    "law": ("durch Rechtsvorschrift zugelassen", "authorised by law"),
    "explicit_consent": ("ausdrückliche Einwilligung", "explicit consent"),
}
MECHANISM = {
    "adequacy": ("Angemessenheitsbeschluss", "adequacy decision"),
    "standard_clauses": ("Standardvertragsklauseln", "standard contractual clauses"),
    "binding_rules": ("verbindliche interne Vorschriften", "binding corporate rules"),
    "derogation": ("Ausnahme nach Art. 49", "derogation under Art. 49"),
}
RUN_AS = {
    "caller": (
        "mit den Rechten der Person, die ihn startet",
        "with the rights of the person who starts it",
    ),
    "service": ("unter einer eigenen Dienst-Identität", "under its own service identity"),
    "approver": (
        "mit den Rechten der freigebenden Person",
        "with the rights of the approving person",
    ),
    "owner": ("mit den Rechten der verantwortlichen Person", "with the rights of the owner"),
}
EFFECT = {
    "read": ("liest", "reads"),
    "write": ("schreibt", "writes"),
    "send": ("sendet", "sends"),
}
# Fixed sentence per reason code of the risk assessment (prefix before ':').
REASON = {
    "data_class": ("die Datenklasse ist {0}", "the data class is {0}"),
    "run_as": ("er läuft {0}", "it runs {0}"),
    "trigger": ("er wird durch {0} ausgelöst", "it is started by {0}"),
    "effect": ("er {0} in Zielsysteme", "it {0} to target systems"),
    "send_without_approval": (
        "er sendet nach außen ohne Freigabeschritt",
        "it sends out without an approval step",
    ),
    "llm_with_data": (
        "ein Sprachmodell erhält Daten des Laufs",
        "a language model receives run data",
    ),
    "llm_step": (
        "er ruft ein Sprachmodell auf; sein Prüfsatz muss bestanden sein",
        "it calls a language model; its test set must have passed",
    ),
    "provider_external": (
        "er nutzt den externen Anbieter {0}",
        "it uses the external provider {0}",
    ),
    "author_ceiling": (
        "er nutzt die Verbindung {0}, die die Autorin oder der Autor selbst nicht nutzen darf",
        "it uses the connection {0}, which the author may not use",
    ),
    "shared_folder": ("er liegt in einem geteilten Ordner", "it lies in a shared folder"),
    "not_only_manual": ("er startet nicht nur von Hand", "it does not only start by hand"),
    "not_only_reading": ("er liest nicht nur", "it does not only read"),
    "exit": ("er benachrichtigt Personen", "it notifies people"),
    "codetermination": ("Betriebsrat: {0}", "works council: {0}"),
}
CODETERMINATION = {
    "info": ("Information mit Widerspruchsfrist", "information with objection period"),
    "approval": ("Zustimmung nötig", "consent needed"),
}


def _pick(table: Mapping[str, tuple[str, str]], key: Any, lang: int) -> str:
    value = table.get(str(key))
    return value[lang] if value else str(key)


def _reason(code: str, lang: int) -> str:
    head, _, arg = code.partition(":")
    template = REASON.get(head)
    if template is None:
        return code
    if head == "data_class":
        arg = _pick(DATA_CLASS, arg, lang)
    elif head == "run_as":
        arg = _pick(RUN_AS, arg, lang)
    elif head == "effect":
        arg = _pick(EFFECT, arg, lang)
    elif head == "codetermination":
        arg = _pick(CODETERMINATION, arg, lang)
    return template[lang].format(arg)


def _targets(capabilities: Iterable[str]) -> dict[str, list[str]]:
    """``tool:<provider>/<action>:<effect>`` grouped by effect."""
    out: dict[str, list[str]] = {}
    for cap in sorted(capabilities):
        kind, _, rest = cap.partition(":")
        if kind != "tool":
            continue
        target, _, effect = rest.rpartition(":")
        out.setdefault(effect or "write", []).append(target)
    return out


def _compliance(c: Mapping[str, Any], i: int) -> list[str]:
    """Purpose, legal basis, retention and category under Regulation (EU) 2024/1689."""
    de = i == 0
    none = "nicht angegeben" if de else "not stated"
    purpose = c.get("purpose")
    quoted = (f"„{purpose}“" if de else f"“{purpose}”") if purpose else none
    basis = _pick(LEGAL_BASIS, c["legal_basis"], i) if c.get("legal_basis") else none
    if c.get("legal_reference"):
        basis += f", {c['legal_reference']}"
    s = [f"Zweck: {quoted}." if de else f"Purpose: {quoted}."]
    s.append(f"Rechtsgrundlage: {basis}." if de else f"Legal basis: {basis}.")
    retention = c.get("retention") if isinstance(c.get("retention"), dict) else None
    if retention:
        text = _pick(RETENTION, retention.get("class"), i)
        if retention.get("years"):
            text += f", {retention['years']} " + ("Jahre" if de else "years")
        if retention.get("reference"):
            text += f", {retention['reference']}"
        s.append(f"Aufbewahrung: {text}." if de else f"Retention: {text}.")
    s += _gdpr(c, i)
    if c.get("ai_act"):
        text = _pick(AI_ACT, c["ai_act"], i)
        if c.get("annex_iii_area"):
            text += ", " + _pick(ANNEX_III, c["annex_iii_area"], i)
        s.append(f"KI-Verordnung: {text}." if de else f"Regulation (EU) 2024/1689: {text}.")
    if c.get("ai_disclosure") is True:
        s.append(
            "Betroffene erfahren, dass Inhalte erzeugt sind."
            if de
            else "The people concerned are told that content is generated."
        )
    return s


def _gdpr(c: Mapping[str, Any], i: int) -> list[str]:
    """Data subjects, Art. 9 condition, purpose category, automated decision,
    impact assessment and transfers, each only when stated."""
    de = i == 0
    s = []
    who = c.get("data_subjects")
    if isinstance(who, list) and who:
        names = ", ".join(_pick(SUBJECTS, w, i) for w in who)
        s.append(f"Betroffene: {names}." if de else f"Data subjects: {names}.")
    if c.get("special_condition"):
        text = _pick(SPECIAL, c["special_condition"], i)
        s.append(
            f"Besondere Kategorien nach Art. 9 Abs. 2 DSGVO: {text}."
            if de
            else f"Special categories under Art. 9 (2) GDPR: {text}."
        )
    if c.get("purpose_category"):
        s.append(
            f"Zweckkategorie: {c['purpose_category']}."
            if de
            else f"Purpose category: {c['purpose_category']}."
        )
    ad = c.get("automated_decision")
    if isinstance(ad, dict) and ad.get("legal_effect") is True:
        text = (
            "trifft Entscheidungen mit rechtlicher Wirkung"
            if de
            else "takes decisions with legal effect"
        )
        if ad.get("exception"):
            text += ", " + _pick(EXCEPTION, ad["exception"], i)
        if ad.get("reference"):
            text += f", {ad['reference']}"
        s.append(f"Der Ablauf {text}." if de else f"The workflow {text}.")
    dpia = c.get("dpia")
    if isinstance(dpia, dict) and dpia.get("reference"):
        kind = (
            ("Folgenabschätzung", "impact assessment")
            if dpia.get("status") == "done"
            else ("Schwellwertprüfung", "threshold assessment")
        )
        s.append(
            f"Datenschutz-{kind[0]}: {dpia['reference']}."
            if de
            else f"Data protection {kind[1]}: {dpia['reference']}."
        )
    transfers = c.get("transfers")
    if isinstance(transfers, dict) and transfers.get("third_country") is True:
        text = (
            _pick(MECHANISM, transfers.get("mechanism"), i)
            if transfers.get("mechanism")
            else ("ohne Grundlage" if de else "without a basis")
        )
        countries = ", ".join(transfers.get("countries") or [])
        if countries:
            text += f" ({countries})"
        s.append(
            f"Übermittlung in Drittländer: {text}." if de else f"Third-country transfer: {text}."
        )
    return s


def _behaviour(
    spec: Mapping[str, Any], targets: Mapping[str, list[str]], approvals: int, i: int
) -> list[str]:
    """Identity, targets per effect and approval steps."""
    de = i == 0
    s = []
    mode = (spec.get("run_as") or {}).get("mode")
    if mode:
        run = _pick(RUN_AS, mode, i)
        s.append(f"Der Ablauf läuft {run}." if de else f"The workflow runs {run}.")
    blocks = sorted(service_blocks({"spec": dict(spec)}))
    if blocks:
        names = ", ".join(blocks)
        who = (spec.get("run_as") or {}).get("identity")
        s.append(
            f"Ab dem Abschnitt {names} läuft er unter der Dienst-Identität {who};"
            " das Token der Person wird dann verworfen."
            if de
            else f"From section {names} on it runs under the service identity {who};"
            " the person's token is then dropped."
        )
    for effect in ("read", "write", "send"):
        if effect in targets:
            verb = _pick(EFFECT, effect, i)
            names = ", ".join(targets[effect])
            s.append(f"Er {verb}: {names}." if de else f"It {verb}: {names}.")
    if approvals:
        s.append(
            f"Freigabeschritte im Ablauf: {approvals}."
            if de
            else f"Approval steps in the workflow: {approvals}."
        )
    return s


def explain(
    data: Mapping[str, Any],
    *,
    risk_level: str,
    risk_reasons: Iterable[str],
    capabilities: Iterable[str],
) -> dict[str, list[str]]:
    """Sentences per language (``de``, ``en``) for the approval screen."""
    spec = data.get("spec", {}) if isinstance(data.get("spec"), dict) else {}
    raw = spec.get("compliance")
    c: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
    reasons = list(risk_reasons)
    targets = _targets(capabilities)
    approvals = sum(1 for ref in iter_steps(dict(data)) if ref.type.startswith("approval@"))
    out: dict[str, list[str]] = {}
    for i, lang in enumerate(LANGS):
        de = i == 0
        s = _compliance(c, i)
        data_class = _pick(DATA_CLASS, spec.get("data_class"), i)
        s.insert(1, f"Datenklasse: {data_class}." if de else f"Data class: {data_class}.")
        s += _behaviour(spec, targets, approvals, i)
        why = "; ".join(_reason(r, i) for r in reasons)
        level = f"Risikostufe {risk_level}" if de else f"Risk level {risk_level}"
        if why:
            level += (", weil " if de else ", because ") + why
        s.append(level + ".")
        out[lang] = s
    return out
