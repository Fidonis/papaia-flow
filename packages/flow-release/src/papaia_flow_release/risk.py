"""Risk level of a release (SE-13) and the approvals it needs.

G applies only when every condition holds; for T, H and K one trigger is
enough. The level is the highest level any trigger reaches; a definition that
reaches no trigger but misses a condition of G is T.

=====  ==========================================================  ==========================
Level  Triggers                                                    Approval
=====  ==========================================================  ==========================
G      private folder, ``caller``, only manual, only reading,      self approval, inventoried
       class at most ``internal``, no exit
T      shared folder, schedule, class ``partner_contact``          one reviewer
H      write or send effect, webhook or mail trigger, ``service``/  reviewer and data owner
       ``owner``/``approver``, LLM with run data, provider of
       trust ``external``, class ``personal``/``confidential``,
       author ceiling exceeded (SE-14)
K      class ``employee``/``special``/``professional_secret``,     reviewer, data owner and
       sending without an approval step                            data protection officer
=====  ==========================================================  ==========================

Inputs are the strictly parsed definition and its capability list
(:mod:`papaia_flow_release.capabilities`); facts outside the definition (the
folder is private, providers of trust ``external``, connections beyond the
author's right of use) are passed in. Each reason is a short code; the list is
shown in the release and in the diff.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from papaia_flow_definition.walk import iter_steps, iter_triggers

LEVELS = ("G", "T", "H", "K")

# Approval slots per level (SE-13). ``self`` is the self approval of G.
SLOTS: dict[str, tuple[str, ...]] = {
    "G": ("self",),
    "T": ("reviewer",),
    "H": ("reviewer", "data_owner"),
    "K": ("reviewer", "data_owner", "dpo"),
}

_CLASS_LEVEL = {
    "public": "G",
    "internal": "G",
    "partner_contact": "T",
    "personal": "H",
    "confidential": "H",
    "employee": "K",
    "special": "K",
    "professional_secret": "K",
}
_MANUAL = frozenset({"manual@1"})
_MAIL_OR_HOOK = ("webhook", "mail")
_SCHEDULE_PROVIDERS = frozenset({"schedule"})


@dataclass(frozen=True)
class Assessment:
    level: str
    reasons: tuple[str, ...]
    # Slots beyond those of the level, e.g. the works council (ADR 0073).
    extra_slots: tuple[str, ...] = ()

    @property
    def slots(self) -> tuple[str, ...]:
        return SLOTS[self.level] + tuple(s for s in self.extra_slots if s not in SLOTS[self.level])

    def to_dict(self) -> dict[str, Any]:
        return {"level": self.level, "reasons": list(self.reasons), "slots": list(self.slots)}


def higher(a: str, b: str) -> str:
    return a if LEVELS.index(a) >= LEVELS.index(b) else b


def _effects(capabilities: Iterable[str]) -> set[str]:
    out: set[str] = set()
    for cap in capabilities:
        kind, _, rest = cap.partition(":")
        if kind in {"tool", "connection"}:
            out.add(rest.rpartition(":")[2])
    return out


def _providers(capabilities: Iterable[str]) -> set[str]:
    return {
        cap.split(":", 2)[1].split("/", 1)[0] for cap in capabilities if cap.startswith("tool:")
    }


def classify(  # noqa: C901, PLR0912 - one branch per row of the table
    data: dict[str, Any],
    capabilities: Iterable[str],
    *,
    private_folder: bool,
    external_providers: Iterable[str] = (),
    beyond_ceiling: Iterable[str] = (),
) -> Assessment:
    """Risk level of ``data`` with its capability list (SE-13, SE-14)."""
    caps = sorted(capabilities)
    spec = data.get("spec", {})
    reasons: list[tuple[str, str]] = []

    def hit(level: str, reason: str) -> None:
        reasons.append((level, reason))

    data_class = str(spec.get("data_class", ""))
    class_level = _CLASS_LEVEL.get(data_class, "K")
    if class_level != "G":
        hit(class_level, f"data_class:{data_class or 'missing'}")

    mode = str(spec.get("run_as", {}).get("mode", ""))
    if mode in {"service", "owner", "approver"}:
        hit("H", f"run_as:{mode}")

    trigger_types = [str(t.get("type", "")) for t, _ in iter_triggers(data)]
    for type_name in sorted(set(trigger_types)):
        provider = type_name.split("/", 1)[0] if "/" in type_name else ""
        if any(word in type_name for word in _MAIL_OR_HOOK):
            hit("H", f"trigger:{type_name}")
        elif provider in _SCHEDULE_PROVIDERS:
            hit("T", f"trigger:{type_name}")

    effects = _effects(caps)
    for effect in sorted(effects & {"write", "send"}):
        hit("H", f"effect:{effect}")
    if "send" in effects:
        step_types = {str(ref.step.get("type", "")) for ref in iter_steps(data)}
        if "approval@1" not in step_types:
            hit("K", "send_without_approval")
    for cap in caps:
        if cap.startswith("llm:") and cap.endswith(":data"):
            hit("H", "llm_with_data")
    if any(cap.startswith("llm:") for cap in caps):
        # ADR 0083: the test-set run of a language-model step is checked by a
        # reviewer; a self approval (G) would skip that look.
        hit("T", "llm_step")
    for provider in sorted(_providers(caps) & set(external_providers)):
        hit("H", f"provider_external:{provider}")
    for name in sorted(set(beyond_ceiling)):
        hit("H", f"author_ceiling:{name}")
    if not private_folder:
        hit("T", "shared_folder")

    if not reasons:
        # G needs every condition; any miss that triggered nothing above is T.
        steps = [str(ref.step.get("type", "")) for ref in iter_steps(data)]
        misses = []
        if mode != "caller":
            misses.append(f"run_as:{mode or 'missing'}")
        if not trigger_types or set(trigger_types) - _MANUAL:
            misses.append("not_only_manual")
        if effects - {"read"}:
            misses.append("not_only_reading")
        if "notify@1" in steps:
            misses.append("exit:notify")
        if not misses:
            return Assessment("G", ())
        return Assessment("T", tuple(misses))

    level = "G"
    for lvl, _ in reasons:
        level = higher(level, lvl)
    if level == "G":  # only reasons of level G cannot occur; kept for safety
        level = "T"
    ordered = sorted(reasons, key=lambda r: (-LEVELS.index(r[0]), r[1]))
    return Assessment(level, tuple(reason for _, reason in ordered))
