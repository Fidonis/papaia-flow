"""Compliance rules of a workflow (ADR 0073).

Two kinds of findings, one set of codes:

* a contradiction is always an error;
* a missing statement is a warning while the author edits and an error at
  release (``release=True``); the editor shows what a release will need.

The works-council categories follow papaia Studio's preset block
``works_council`` and its routing, so both modules decide the same purpose
the same way. The rules check that the controller has stated and documented
what the law asks for; whether a statement is right is for the approvers.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from papaia_flow_definition.schema import DATA_CLASSES, MODEL_TYPES, PURPOSE_CATEGORY_PATTERN

# Studio's floor (papaia_studio_core.presets.MANDATORY_FORBIDDEN_PURPOSES):
# forbidden in every installation, with or without a works council.
MANDATORY_FORBIDDEN_PURPOSES = frozenset(
    {
        "employee_ranking",
        "employee_scoring",
        "llm_employee_evaluation",
        "emotion_inference",
        "recruitment_screening",
    }
)
EMPLOYEE_SUBJECTS = frozenset({"employees", "applicants"})
# Art. 9 (2) conditions that need a provision of Union or member-state law.
CONDITIONS_WITH_LAW = frozenset(
    {
        "employment_social_security",
        "substantial_public_interest",
        "health_care",
        "public_health",
        "archiving_research",
    }
)
ROUTES = ("not_required", "info", "approval", "forbidden")
# § 26 (1) sentence 1 BDSG cited as the basis (CJEU C-34/21).
_BDSG26 = re.compile(r"§\s*26\s*(Abs\.\s*)?\(?1\)?\s*(S\.|Satz)\s*1\s*BDSG", re.IGNORECASE)


class PolicyError(ValueError):
    """An installation's co-determination policy is refused."""


@dataclass(frozen=True)
class Codetermination:
    """Purpose categories of the installation, in the form of the
    ``works_council`` block of a Studio preset. Without a works council
    (``enabled = False``) no slot is added; forbidden purposes stay blocked."""

    enabled: bool = False
    allowed: frozenset[str] = frozenset()
    case_by_case: frozenset[str] = frozenset()
    forbidden: frozenset[str] = field(default=MANDATORY_FORBIDDEN_PURPOSES)

    def __post_init__(self) -> None:
        groups = (self.allowed, self.case_by_case, self.forbidden)
        if (groups[0] & groups[1]) or (groups[0] & groups[2]) or (groups[1] & groups[2]):
            raise PolicyError("a purpose may appear in only one category")
        missing = MANDATORY_FORBIDDEN_PURPOSES - self.forbidden
        if missing:
            raise PolicyError("forbidden purposes must include: " + ", ".join(sorted(missing)))
        pattern = re.compile(PURPOSE_CATEGORY_PATTERN)
        bad = sorted(p for g in groups for p in g if not pattern.match(p))
        if bad:
            raise PolicyError("not a purpose label: " + ", ".join(bad))

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> Codetermination:
        unknown = set(raw) - {"enabled", "allowed", "case_by_case", "forbidden"}
        if unknown:
            raise PolicyError("unknown keys: " + ", ".join(sorted(unknown)))
        enabled = raw.get("enabled", False)
        if not isinstance(enabled, bool):
            raise PolicyError("enabled must be true or false")

        def labels(key: str) -> frozenset[str]:
            value = raw.get(key, [])
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise PolicyError(f"{key} must be a list of purpose labels")
            return frozenset(value)

        return cls(enabled, labels("allowed"), labels("case_by_case"), labels("forbidden"))

    def category_of(self, purpose: str | None) -> str:
        """Unknown or missing purposes are case by case (as in Studio)."""
        if purpose in self.forbidden:
            return "forbidden"
        if purpose in self.allowed:
            return "allowed"
        return "case_by_case"


def _class_at_least(data_class: Any, floor: str) -> bool:
    return data_class in DATA_CLASSES and DATA_CLASSES.index(data_class) >= DATA_CLASSES.index(
        floor
    )


def _compliance(spec: Mapping[str, Any]) -> Mapping[str, Any]:
    raw = spec.get("compliance")
    return raw if isinstance(raw, dict) else {}


def subjects(c: Mapping[str, Any]) -> set[str]:
    raw = c.get("data_subjects")
    return {s for s in raw if isinstance(s, str)} if isinstance(raw, list) else set()


def employee_data(spec: Mapping[str, Any]) -> bool:
    """Data class ``employee`` or employees or applicants among the subjects."""
    c = _compliance(spec)
    return spec.get("data_class") == "employee" or bool(subjects(c) & EMPLOYEE_SUBJECTS)


def route(spec: Mapping[str, Any], policy: Codetermination, *, llm: bool) -> str:
    """The works-council route, as papaia Studio's ``_works_council_route``:
    ``forbidden`` for a forbidden purpose, ``not_required`` without employee
    data or without a works council, ``info`` for an allowed purpose without a
    language model, otherwise ``approval``. A high-risk use in employment
    always needs the works council (Art. 26 (7) Regulation (EU) 2024/1689)."""
    if not employee_data(spec):
        return "not_required"
    c = _compliance(spec)
    category = policy.category_of(c.get("purpose_category"))
    if category == "forbidden":
        return "forbidden"
    if not policy.enabled:
        return "not_required"
    high_risk_employment = (
        c.get("ai_act") == "high_risk" and c.get("annex_iii_area") == "employment"
    )
    if category == "allowed" and not llm and not high_risk_employment:
        return "info"
    return "approval"


Report = Callable[[str, str, str], None]


@dataclass
class _Rules:
    spec: Mapping[str, Any]
    step_types: list[str]
    policy: Codetermination
    error: Report
    need: Report
    advise: Report

    @property
    def c(self) -> Mapping[str, Any]:
        raw = self.spec.get("compliance")
        return raw if isinstance(raw, dict) else {}

    def at(self, name: str | None = None) -> str:
        if "compliance" not in self.spec:
            return "/spec"
        return f"/spec/compliance/{name}" if name and name in self.c else "/spec/compliance"

    @property
    def llm(self) -> bool:
        return any(t.split("@", 1)[0] in MODEL_TYPES for t in self.step_types)

    @property
    def approval(self) -> bool:
        return any(t.split("@", 1)[0] == "approval" for t in self.step_types)

    def run(self) -> None:
        self.personal_data()
        self.special_categories()
        self.automated_decision()
        self.dpia()
        self.transfers()
        self.ai_act()
        self.retention()
        self.codetermination()

    # -- GDPR Art. 5, 6, 7, 30 --------------------------------------------------------
    def personal_data(self) -> None:
        c, data_class = self.c, self.spec.get("data_class")
        personal = _class_at_least(data_class, "personal")
        basis = c.get("legal_basis")
        if personal and basis == "not_personal":
            self.error(
                "FLOW-COMPLIANCE-BASIS-CONFLICT",
                self.at("legal_basis"),
                f"data class {data_class!r} holds personal data; 'not_personal' is no legal basis",
            )
        elif personal:
            missing = [
                name
                for name in ("purpose", "legal_basis", "data_subjects", "retention")
                if not c.get(name)
            ]
            if missing:
                self.need(
                    "FLOW-COMPLIANCE-MISSING",
                    self.at(),
                    f"data class {data_class!r} holds personal data; state " + ", ".join(missing),
                )
        who = subjects(c)
        if who & EMPLOYEE_SUBJECTS and not _class_at_least(data_class, "employee"):
            self.error(
                "FLOW-COMPLIANCE-SUBJECTS-CLASS",
                "/spec/data_class",
                "employees or applicants among the data subjects need data class 'employee'"
                " or higher",
            )
        refs = {
            "legal_obligation": ("legal_reference", "Art. 6 (3) GDPR: name the provision"),
            "public_task": ("legal_reference", "Art. 6 (3) GDPR: name the provision"),
            "legitimate_interests": (
                "balancing_reference",
                "Art. 6 (1) (f) GDPR: name where the balancing test is documented",
            ),
            "consent": ("consent_reference", "Art. 7 (1) GDPR: name where consents are recorded"),
        }
        if basis in refs and not c.get(refs[basis][0]):
            self.need("FLOW-COMPLIANCE-REFERENCE-MISSING", self.at("legal_basis"), refs[basis][1])
        if basis == "consent" and who & EMPLOYEE_SUBJECTS:
            self.advise(
                "FLOW-COMPLIANCE-CONSENT-EMPLOYMENT",
                self.at("legal_basis"),
                "consent of employees is voluntary only in exceptional cases"
                " (Recital 43 GDPR, § 26 (2) BDSG); check another basis",
            )
        reference = c.get("legal_reference")
        if isinstance(reference, str) and _BDSG26.search(reference):
            self.advise(
                "FLOW-COMPLIANCE-BDSG26",
                self.at("legal_reference"),
                "§ 26 (1) sentence 1 BDSG is no basis on its own since CJEU C-34/21;"
                " state the basis under Art. 6 GDPR",
            )

    # -- GDPR Art. 9 ------------------------------------------------------------------
    def special_categories(self) -> None:
        c, data_class = self.c, self.spec.get("data_class")
        condition = c.get("special_condition")
        if condition and data_class != "special":
            self.error(
                "FLOW-COMPLIANCE-SPECIAL-CONDITION",
                self.at("special_condition"),
                "a condition of Art. 9 (2) GDPR goes with data class 'special'",
            )
            return
        if data_class != "special":
            return
        if not condition:
            self.need(
                "FLOW-COMPLIANCE-SPECIAL-CONDITION",
                self.at(),
                "data class 'special' needs a condition of Art. 9 (2) GDPR",
            )
        elif condition in CONDITIONS_WITH_LAW and not c.get("legal_reference"):
            self.need(
                "FLOW-COMPLIANCE-REFERENCE-MISSING",
                self.at("special_condition"),
                f"the condition {condition!r} of Art. 9 (2) GDPR needs the provision of law",
            )
        elif condition == "explicit_consent" and not c.get("consent_reference"):
            self.need(
                "FLOW-COMPLIANCE-REFERENCE-MISSING",
                self.at("special_condition"),
                "Art. 7 (1) GDPR: name where the explicit consents are recorded",
            )

    # -- GDPR Art. 22, § 35a VwVfG ------------------------------------------------------
    def automated_decision(self) -> None:
        raw = self.c.get("automated_decision")
        if not isinstance(raw, dict) or raw.get("legal_effect") is not True:
            return
        path = self.at("automated_decision")
        exception = raw.get("exception")
        if exception and self.spec.get("data_class") == "special" and exception == "contract":
            self.error(
                "FLOW-COMPLIANCE-AUTOMATED-DECISION",
                path,
                "with special categories only explicit consent or a law allow an automated"
                " decision (Art. 22 (4) GDPR)",
            )
        if self.approval:
            return
        if not exception:
            self.need(
                "FLOW-COMPLIANCE-AUTOMATED-DECISION",
                path,
                "a decision with legal effect and no person step needs an exception of"
                " Art. 22 (2) GDPR, or an approval step",
            )
        elif exception == "law" and not raw.get("reference"):
            self.need(
                "FLOW-COMPLIANCE-REFERENCE-MISSING",
                path,
                "name the provision that permits the automated decision"
                " (for an administrative act: § 35a VwVfG and the special provision)",
            )

    # -- GDPR Art. 35 ------------------------------------------------------------------
    def dpia_triggers(self) -> list[str]:
        c = self.c
        out = []
        if self.spec.get("data_class") in ("special", "professional_secret"):
            out.append(f"data class {self.spec.get('data_class')!r}")
        if "children" in subjects(c):
            out.append("data of children")
        ad = c.get("automated_decision")
        if isinstance(ad, dict) and ad.get("legal_effect") is True:
            out.append("automated decision with legal effect")
        if c.get("ai_act") == "high_risk":
            out.append("high-risk use under Regulation (EU) 2024/1689")
        if self.llm and employee_data(self.spec):
            out.append("a language model processes employee data")
        return out

    def dpia(self) -> None:
        triggers = self.dpia_triggers()
        if not triggers:
            return
        raw = self.c.get("dpia")
        if not isinstance(raw, dict) or not raw.get("reference"):
            self.need(
                "FLOW-COMPLIANCE-DPIA-MISSING",
                self.at("dpia"),
                "Art. 35 GDPR: reference the impact assessment or the documented threshold"
                " assessment (" + "; ".join(triggers) + ")",
            )

    # -- GDPR Art. 44 to 49 -------------------------------------------------------------
    def transfers(self) -> None:
        raw = self.c.get("transfers")
        if isinstance(raw, dict) and raw.get("third_country") is True and not raw.get("mechanism"):
            self.need(
                "FLOW-COMPLIANCE-TRANSFER-MECHANISM",
                self.at("transfers"),
                "a transfer to a third country needs its mechanism (Art. 44 to 49 GDPR)",
            )

    # -- Regulation (EU) 2024/1689 -------------------------------------------------------
    def ai_act(self) -> None:
        c = self.c
        category = c.get("ai_act")
        if category == "prohibited":
            self.error(
                "FLOW-COMPLIANCE-PROHIBITED",
                self.at("ai_act"),
                "a prohibited practice under Art. 5 of Regulation (EU) 2024/1689 is never released",
            )
        if category is not None and (category == "high_risk") != ("annex_iii_area" in c):
            self.error(
                "FLOW-COMPLIANCE-ANNEX-AREA",
                self.at("ai_act"),
                "'high_risk' needs annex_iii_area, and annex_iii_area needs 'high_risk'",
            )
        elif category is None and "annex_iii_area" in c:
            self.error(
                "FLOW-COMPLIANCE-ANNEX-AREA",
                self.at("annex_iii_area"),
                "annex_iii_area needs 'high_risk'",
            )
        if self.llm and category == "not_ai":
            self.error(
                "FLOW-COMPLIANCE-CATEGORY-CONFLICT",
                self.at("ai_act"),
                "the workflow has language-model steps; 'not_ai' does not apply",
            )
        elif self.llm and category is None:
            self.need(
                "FLOW-COMPLIANCE-CATEGORY-MISSING",
                self.at("ai_act"),
                "the workflow has language-model steps;"
                " state its category under Regulation (EU) 2024/1689",
            )
        if category == "high_risk" and not self.approval:
            self.error(
                "FLOW-COMPLIANCE-HUMAN-OVERSIGHT",
                self.at("ai_act"),
                "a high-risk use needs a person step (approval) for human oversight"
                " (Art. 14, 26 Regulation (EU) 2024/1689)",
            )
        if category == "transparency" and c.get("ai_disclosure") is not True:
            self.need(
                "FLOW-COMPLIANCE-DISCLOSURE",
                self.at("ai_disclosure"),
                "state ai_disclosure: the people concerned are told (Art. 50 Regulation (EU)"
                " 2024/1689)",
            )

    # -- retention ----------------------------------------------------------------------
    def retention(self) -> None:
        retention = self.c.get("retention")
        if not isinstance(retention, dict):
            return
        path = self.at("retention")
        cls = retention.get("class")
        if (cls == "custom") != ("years" in retention):
            self.error(
                "FLOW-COMPLIANCE-RETENTION",
                path,
                "retention class 'custom' needs years, and years need 'custom'",
            )
        elif cls == "aktenplan" and not retention.get("reference"):
            self.error(
                "FLOW-COMPLIANCE-RETENTION",
                path,
                "retention class 'aktenplan' needs the reference of the filing plan",
            )

    # -- co-determination (§ 87 (1) no. 6 BetrVG) -------------------------------------
    def codetermination(self) -> None:
        purpose = self.c.get("purpose_category")
        if isinstance(purpose, str) and self.policy.category_of(purpose) == "forbidden":
            self.error(
                "FLOW-COMPLIANCE-PURPOSE-FORBIDDEN",
                self.at("purpose_category"),
                f"the purpose {purpose!r} is forbidden in this installation",
            )
        elif employee_data(self.spec) and not purpose:
            self.need(
                "FLOW-COMPLIANCE-PURPOSE-CATEGORY",
                self.at(),
                "employee data needs a purpose category; it decides the works-council route",
            )


def check(  # noqa: PLR0913 - the three report channels are the interface
    spec: Mapping[str, Any],
    step_types: Iterable[str],
    policy: Codetermination,
    *,
    error: Report,
    warn: Report,
    release: bool,
) -> None:
    """Run every rule; a missing statement is an error only at release."""
    _Rules(dict(spec), list(step_types), policy, error, error if release else warn, warn).run()
