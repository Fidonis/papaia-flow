"""Release gate of language-model steps (roadmap item 15; ADR 0083).

The lock file pins, per ``llm`` step, the prompt (digest of ``system``,
``prompt``, the ``input`` template and ``output_schema``), the model route
(alias, location, highest class, digest of the route entry) and the test set
(digest, number of cases, ``min_pass``). A release with such a step is not
approved and not activated unless a run of the test set against the pinned
route passed for exactly these pins (:func:`evaluation_key`).

The checks of a case are deterministic: ``schema`` (the answer is JSON valid
against ``output_schema``), ``contains``/``excludes`` (case-insensitive
substrings of the answer text), ``equals`` (the JSON answer, else the
trimmed text) and ``fields`` (top-level fields of the JSON answer). The
answer is untrusted (TB5): it is only compared, never interpreted.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import Any

from papaia_flow_definition import closed_schema
from papaia_flow_definition.digest import canonical_json

# Fields of an ``llm`` step that make up its prompt.
PROMPT_FIELDS = ("system", "prompt", "input", "output_schema")

# Error codes of the gate (catalogue entries in flow-services).
ROUTE_UNKNOWN = "FLOW-RELEASE-LLM-ROUTE-UNKNOWN"
PROMPT_DYNAMIC = "FLOW-RELEASE-LLM-PROMPT-DYNAMIC"
TESTSET_MISSING = "FLOW-RELEASE-LLM-TESTSET-MISSING"
EVALUATION_REQUIRED = "FLOW-RELEASE-LLM-EVALUATION-REQUIRED"
EVALUATION_STANDIN = "FLOW-RELEASE-LLM-EVALUATION-STANDIN"


def _sha(data: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(data)).hexdigest()


def prompt_digest(step: Mapping[str, Any]) -> str:
    return _sha({k: step[k] for k in PROMPT_FIELDS if k in step})


def tests_digest(tests: Mapping[str, Any]) -> str:
    return _sha(dict(tests))


def dynamic_prompt(step: Mapping[str, Any]) -> bool:
    """A prompt that reads run data cannot be tested with fixed cases: run
    data goes into ``input``, which each case replaces."""
    return any("${" in str(step.get(k, "")) for k in ("system", "prompt"))


def llm_steps(lock: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    llm = (lock or {}).get("llm") or {}
    steps = llm.get("steps") if isinstance(llm, Mapping) else None
    return dict(steps) if isinstance(steps, Mapping) else {}


def evaluation_key(lock: Mapping[str, Any] | None) -> str | None:
    """What a passing test-set run stands for: environment, workflow and the
    pins of every ``llm`` step. None for a lock file without such a step. A
    cosmetic change keeps the key, so its adoption keeps the evaluation."""
    steps = llm_steps(lock)
    if not steps or lock is None:
        return None
    return _sha(
        {"environment": lock.get("environment"), "workflow": lock.get("workflow"), "llm": steps}
    )


def check(  # noqa: PLR0911 - one return per kind of check
    expect: Mapping[str, Any], answer: Mapping[str, Any], schema: Any
) -> str:
    """``""`` when ``answer`` (``{"text": ..., "data": ...}``) meets every
    check of ``expect``; else the name of the first failed check."""
    text = str(answer.get("text") or "")
    data = answer.get("data")
    folded = text.casefold()
    if expect.get("schema"):
        if data is None or not isinstance(schema, Mapping):
            return "schema"
        if not closed_schema.valid(dict(schema), data):
            return "schema"
    if any(str(s).casefold() not in folded for s in expect.get("contains") or ()):
        return "contains"
    if any(str(s).casefold() in folded for s in expect.get("excludes") or ()):
        return "excludes"
    if "equals" in expect:
        actual = data if data is not None else text.strip()
        if actual != expect["equals"]:
            return "equals"
    fields = expect.get("fields")
    if isinstance(fields, Mapping):
        if not isinstance(data, Mapping):
            return "fields"
        if any(data.get(k) != v for k, v in fields.items()):
            return "fields"
    return ""


def passed(results: Sequence[bool], min_pass: float) -> bool:
    """A step passes when the share of passed cases reaches ``min_pass``."""
    if not results:
        return False
    return sum(results) / len(results) >= min_pass


def refusal(  # noqa: PLR0911 - one return per error code
    lock: Mapping[str, Any] | None,
    evaluation: Mapping[str, Any] | None,
    *,
    accept_standin: bool = False,
) -> str:
    """Error code that keeps the release from approval and activation, or
    ``""``. ``evaluation`` is the latest test-set run of
    :func:`evaluation_key` (``state``, ``standin``)."""
    steps = llm_steps(lock)
    if not steps:
        return ""
    if any(not entry.get("route") for entry in steps.values()):
        return ROUTE_UNKNOWN
    if any(entry.get("dynamic") for entry in steps.values()):
        return PROMPT_DYNAMIC
    if any(not entry.get("tests") for entry in steps.values()):
        return TESTSET_MISSING
    if evaluation is None or evaluation.get("state") != "passed":
        return EVALUATION_REQUIRED
    if evaluation.get("standin") and not accept_standin:
        return EVALUATION_STANDIN
    return ""
