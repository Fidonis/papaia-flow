"""Submit-time check for caller sections (SE-39 b, AR-06, T-74).

A caller section must end within the remaining lifetime of the person's token,
at most P-05 (600 s). With Keycloak's default access token lifespan of 300 s a
section whose step time limits add up to more than that can exceed it even if
the token is handed over fresh; such sections get a hint at submission.
"""

from __future__ import annotations

from dataclasses import dataclass

P05_MAX_SECTION_S = 600
DEFAULT_SUBJECT_LIFETIME_S = 300


@dataclass(frozen=True)
class Step:
    name: str
    mode: str  # caller | approver | service | owner
    timeout_s: int
    waits: bool = False


def caller_section_hints(
    steps: list[Step], usual_remaining_s: int = DEFAULT_SUBJECT_LIFETIME_S
) -> list[str]:
    hints: list[str] = []
    section: list[Step] = []
    for step in [*steps, Step("<end>", "service", 0)]:
        if step.mode == "caller":
            if step.waits:
                hints.append(f"error: caller step {step.name} waits; caller sections cannot wait")
            section.append(step)
            continue
        if section:
            total = sum(s.timeout_s for s in section)
            names = ", ".join(s.name for s in section)
            if total > P05_MAX_SECTION_S:
                hints.append(
                    f"error: caller section [{names}] may run {total} s "
                    f"> P-05 {P05_MAX_SECTION_S} s"
                )
            elif total > usual_remaining_s:
                hints.append(
                    f"hint: caller section [{names}] may run {total} s, longer than the usual "
                    f"remaining token lifetime of {usual_remaining_s} s; runs will end in "
                    "needs_reauth; declare a short caller section followed by service"
                )
            section = []
    return hints
