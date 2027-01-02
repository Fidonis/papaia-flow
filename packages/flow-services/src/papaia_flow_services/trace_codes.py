"""What Flow says in a trace about a result: ``papaia.outcome`` and
``error.type`` (ADR 0237).

``error.type`` comes from a list: a code of the error catalogue, else a class
Flow or the provider contract names, else ``other``. A provider can put any
text into its answer, so nothing else leaves Flow.

Three refusals are ``refused`` whatever the class of the error says: by the
halt of the platform, because of the data class and because of a budget.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from papaia_flow_contract import link
from papaia_flow_contract.tracing import (
    ERROR_CLASSES,
    FAILED,
    OK,
    OTHER,
    REFUSED,
    STOPPED,
    outcome_of,
)
from papaia_flow_engine.interface import RunEnding
from papaia_flow_services import connection_use
from papaia_flow_services.language_model import CLASS_INVALID, REFUSAL_CODES, ROUTE_CLASS_UNKNOWN
from papaia_flow_services.problems import catalogue

HALTED = "platform_halt"
CLASSES = (
    ERROR_CLASSES
    | frozenset(REFUSAL_CODES)
    | frozenset(link.REFUSAL_CODES)
    | frozenset(connection_use.CODES)
    | frozenset(
        {
            "answer_class_too_high",
            "answer_failed",
            "answer_invalid",
            "answer_off",
            "artifact_failed",
            "artifact_not_of_run",
            "artifact_not_text",
            "artifact_too_large",
            "artifact_unavailable",
            "batch_failed",
            "batch_frame_too_large",
            "batch_inline_limit",
            "batch_mode",
            "batch_start_failed",
            "batch_too_large",
            "batch_unavailable",
            "batch_unknown",
            "class_exceeded",
            "connection",
            "emit_failed",
            "ended_failed",
            "event_too_large",
            "events_stopped",
            "expression",
            "failed",
            "gateway_refused",
            "identity",
            "invalid_output",
            "no_endpoint",
            "notify_failed",
            "notify_undeliverable",
            "provider_unavailable",
            "read_only",
            "repeat_limit",
            "run_context",
            "run_timeout",
            "state_limit",
            "state_unavailable",
            "subflow_data_class",
            "subflow_failed",
            "subflow_identity",
            "subflow_mode",
            "subflow_start_unknown",
            "subflow_unavailable",
            "subflow_unresolved",
            "timeout",
            "token",
            "token_unavailable",
            "tools_limit",
            "unapproved",
            "unexpected_state",
            "unknown_provider",
            "unsupported_step_type",
            "upstream_unavailable",
        }
    )
)
# Refused because of the data class or a budget, by class and by code.
_REFUSED_CLASSES = frozenset(
    {
        "answer_class_too_high",
        "class_exceeded",
        "link_data_class",
        "llm_budget",
        "model_class",
        # The routing of the installation keeps the class from this location.
        "model_route_forbidden",
        "subflow_data_class",
    }
)
_REFUSED_CODES = frozenset(
    {
        CLASS_INVALID,
        ROUTE_CLASS_UNKNOWN,
        REFUSAL_CODES["llm_budget"],
        REFUSAL_CODES["model_class"],
        link.REFUSAL_CODES["link_data_class"],
    }
)


def _named(value: object, known: Any) -> str:
    return value if isinstance(value, str) and value in known else ""


def _error(code: object, *classes: object) -> tuple[str, bool]:
    """``error.type`` from a code and classes, the most exact first, and
    whether it is a refusal because of the data class or a budget."""
    named = [_named(c, CLASSES) for c in classes]
    listed = _named(code, catalogue("en")) if str(code).startswith("FLOW-") else ""
    refused = listed in _REFUSED_CODES or any(c in _REFUSED_CLASSES for c in named)
    return listed or next((c for c in named if c), OTHER), refused


def listed(word: str) -> bool:
    """Whether ``word`` is a class or a code from a list, and so no word of a
    provider."""
    return bool(_named(word, CLASSES) or _named(word, catalogue("en")))


def words_of(error: Any) -> dict[str, str]:
    """Class and code of the error of a step, from the lists alone."""
    outer = error if isinstance(error, Mapping) else {}
    detail = outer.get("detail")
    inner = detail if isinstance(detail, Mapping) else {}
    code = next((c for c in (inner.get("code"), outer.get("code")) if c), None)
    named = _named(inner.get("class"), CLASSES) or _named(outer.get("class"), CLASSES)
    out = {"class": named or OTHER}
    return {**out, "code": str(code)} if _named(code, catalogue("en")) else out


def of_step(outcome: str, output: Any, *, halted: bool = False) -> tuple[str, str]:
    """Of an attempt of a step, a model call or a tool call. ``halted``: the
    halt of the platform ended it."""
    if outcome_of(outcome) == OK:
        return OK, ""
    if halted:
        return REFUSED, HALTED
    error = output if isinstance(output, Mapping) else {}
    found, refused = _error(error.get("code"), error.get("class"), outcome)
    return REFUSED if refused else outcome_of(outcome), found


def of_run(ending: RunEnding) -> tuple[str, str]:
    """Of a finished run. A compensated run failed before, or was cancelled."""
    if ending.state == "succeeded":
        return OK, ""
    if ending.state in ("timed_out", "compensation_failed"):
        return FAILED, ending.state
    if not ending.failed:
        return STOPPED, "cancelled"
    found, refused = _error(ending.error_code, ending.step_class, ending.error_class)
    return REFUSED if refused or ending.budget else FAILED, found
