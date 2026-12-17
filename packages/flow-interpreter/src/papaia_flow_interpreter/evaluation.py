"""Evaluation cases of a workflow and the comparison of two versions (ADR 0191).

A workflow keeps its cases in ``spec.ui.evaluations``, outside its
behaviour like test data (ADR 0185)::

    evaluations:
      - name: a small offer is approved at once
        input: {sum: 120}                  # the data of the trigger event
        trigger: start                     # optional, default: the first one
        results:                           # scripted results by step id or path
          classify: {output: {category: small}}
        checks:
          - {kind: exact, target: output, value: {approved: true}}
          - {kind: contains, target: steps.mail, value: "120"}
          - {kind: schema, target: config.mail, schema: {type: object, required: [to]}}
          - {kind: judged, target: output, criterion: "polite and names the sum", model: local-chat}

A case runs as a regression replay (ADR 0093): no system is called, every
step that is planned takes its scripted result. ``target`` is ``output``
(the output of the run), ``steps.<id>`` (the result output of the last plan
of that step) or ``config.<id>`` (its rendered configuration). ``judged``
grades with the model route ``model`` in the worker: this module takes the
verdicts the worker gave before, keyed by model, criterion and the judged
value, and reports a check without one as not run (``pending``).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from jsonschema.exceptions import SchemaError

from papaia_flow_definition import closed_schema
from papaia_flow_interpreter import regression
from papaia_flow_interpreter.planner import Interpreter

CASES_MAX = 50
CHECKS_MAX = 20
KINDS = ("exact", "contains", "schema", "judged")
NAME_MAX = 120
# Characters of a value named in the reason of a failed check.
SHOWN_MAX = 200
# Bytes of a value a model judges (canonical JSON).
JUDGED_MAX_BYTES = 8 * 1024
MODEL_MAX = 120


class EvaluationFormatError(ValueError):
    """The cases do not follow the format of ADR 0191."""


@dataclass
class CheckResult:
    kind: str
    target: str
    # None: not run (a model judge without a verdict yet).
    passed: bool | None
    reason: str = ""
    # A judged check without a verdict: what the worker is to judge.
    pending: dict[str, Any] | None = None

    def report(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "target": self.target,
            "passed": self.passed,
            "reason": self.reason,
            **({"pending": True} if self.pending is not None else {}),
        }


@dataclass
class CaseOutcome:
    name: str
    outcome: str | None = None
    problems: list[str] = field(default_factory=list)
    checks: list[CheckResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """Every check that ran passed, and the replay itself had no problem."""
        return not self.problems and all(c.passed is not False for c in self.checks)

    def report(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "passed": self.passed,
            "outcome": self.outcome,
            "problems": self.problems,
            "checks": [c.report() for c in self.checks],
        }


def cases_of(data: Any) -> list[dict[str, Any]]:
    """The evaluation cases of a definition, checked; empty without any."""
    spec = data.get("spec") if isinstance(data, Mapping) else None
    ui = spec.get("ui") if isinstance(spec, Mapping) else None
    cases = ui.get("evaluations") if isinstance(ui, Mapping) else None
    if cases is None:
        return []
    if not isinstance(cases, list) or len(cases) > CASES_MAX:
        raise EvaluationFormatError(f"evaluations is a list of at most {CASES_MAX} cases")
    names: set[str] = set()
    for case in cases:
        _check_case(case, names)
    return cases


def _check_case(case: Any, names: set[str]) -> None:
    if not isinstance(case, Mapping):
        raise EvaluationFormatError("a case is a mapping")
    name = case.get("name")
    if not isinstance(name, str) or not 0 < len(name) <= NAME_MAX or name in names:
        raise EvaluationFormatError(f"a case needs a unique name of 1 to {NAME_MAX} characters")
    names.add(name)
    checks = case.get("checks")
    if not isinstance(checks, list) or not 0 < len(checks) <= CHECKS_MAX:
        raise EvaluationFormatError(f"case {name}: checks is a list of 1 to {CHECKS_MAX}")
    for check in checks:
        if not isinstance(check, Mapping) or check.get("kind") not in KINDS:
            raise EvaluationFormatError(f"case {name}: a check has a kind of {', '.join(KINDS)}")
        if not isinstance(check.get("target"), str):
            raise EvaluationFormatError(f"case {name}: a check names its target")
        needed = {"exact": "value", "contains": "value", "schema": "schema", "judged": "criterion"}
        if needed[check["kind"]] not in check:
            raise EvaluationFormatError(
                f"case {name}: {check['kind']} needs {needed[check['kind']]}"
            )
        if check["kind"] == "judged":
            _check_judged(name, check)


def _check_judged(name: str, check: Mapping[str, Any]) -> None:
    criterion, model = check.get("criterion"), check.get("model")
    if not isinstance(criterion, str) or not criterion.strip():
        raise EvaluationFormatError(f"case {name}: judged needs a criterion text")
    if model is not None and (not isinstance(model, str) or not 0 < len(model) <= MODEL_MAX):
        raise EvaluationFormatError(f"case {name}: model is a route alias")


def judged_key(model: str, criterion: str, value: Any) -> str:
    """The key of one verdict: the same model on the same criterion and
    value gives the same verdict, whichever case or version asked."""
    text = json.dumps(
        [model, criterion, value],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def _named(path: str, step: str) -> bool:
    """Whether the step path ``path`` ends in the step ``step``."""
    return path.rsplit("/", 1)[-1].split("[", maxsplit=1)[0] == step


def _target(result: regression.CaseResult, target: str) -> tuple[bool, Any]:
    """The value a check looks at; False when the run has none."""
    if target == "output":
        return result.outcome is not None, result.output
    kind, _, step = target.partition(".")
    if kind == "config":
        found = [v for k, v in result.configs.items() if _named(k, step)]
        return bool(found), found[-1] if found else None
    if kind == "steps":
        for entry in reversed(result.trace):
            if _named(entry["step"], step) and "result" in entry:
                return True, entry["result"].get("output")
        # A step the planner computes itself (set, transform, data) has its
        # value among the values of the walk, not in the trace.
        for kept in reversed(result.values):
            if _named(kept["step"], step):
                return True, kept["value"]
        return False, None
    raise EvaluationFormatError(f"unknown target {target}")


def _contains(value: Any, part: Any) -> bool:
    if isinstance(value, str):
        return isinstance(part, str) and part in value
    if isinstance(value, list):
        return part in value
    if isinstance(value, Mapping):
        return isinstance(part, Mapping) and all(value.get(k) == v for k, v in part.items())
    return False


def _judged(
    check: Mapping[str, Any], target: str, value: Any, verdicts: Mapping[str, bool]
) -> CheckResult:
    model = check.get("model")
    if not model:
        return CheckResult("judged", target, None, "names no model")
    if len(json.dumps(value, ensure_ascii=False, default=str).encode()) > JUDGED_MAX_BYTES:
        return CheckResult("judged", target, None, "value too large to judge")
    key = judged_key(str(model), str(check["criterion"]), value)
    if key in verdicts:
        met = verdicts[key]
        return CheckResult("judged", target, met, "" if met else "judged as not met")
    pending = {"key": key, "model": model, "criterion": check["criterion"], "value": value}
    return CheckResult("judged", target, None, "not judged yet", pending)


def _check(
    check: Mapping[str, Any], result: regression.CaseResult, verdicts: Mapping[str, bool]
) -> CheckResult:
    kind, target = str(check["kind"]), str(check["target"])
    there, value = _target(result, target)
    if not there:
        return CheckResult(kind, target, False, f"{target} was not reached")
    if kind == "judged":
        return _judged(check, target, value, verdicts)
    if kind == "exact":
        same = value == check["value"]
        return CheckResult(kind, target, same, "" if same else f"got {_short(value)}")
    if kind == "contains":
        found = _contains(value, check["value"])
        return CheckResult(kind, target, found, "" if found else f"got {_short(value)}")
    try:
        # The schema is foreign data: nothing outside it is fetched.
        errors = closed_schema.errors(check["schema"], value)
    except SchemaError as exc:
        raise EvaluationFormatError(f"schema of a check: {exc.message}") from exc
    return CheckResult(kind, target, not errors, errors[0].message if errors else "")


def _short(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= SHOWN_MAX else text[: SHOWN_MAX - 1] + "…"


def run(
    interpreter: Interpreter,
    text: str,
    cases: list[dict[str, Any]],
    verdicts: Mapping[str, bool] | None = None,
) -> list[CaseOutcome]:
    """Every case against the definition ``text``; ``verdicts`` are the
    model judgements given before, by :func:`judged_key`."""
    workflow = interpreter.load(text)
    out = []
    for case in cases:
        replayed = regression.replay(
            interpreter,
            workflow,
            {
                "name": case["name"],
                "trigger": case.get("trigger"),
                "event": {"id": "evaluation", "data": case.get("input") or {}},
                "results": case.get("results") or {},
                "settings": case.get("settings") or {},
            },
        )
        outcome = CaseOutcome(str(case["name"]), replayed.outcome, list(replayed.problems))
        outcome.checks = [_check(c, replayed, verdicts or {}) for c in case["checks"]]
        out.append(outcome)
    return out


def compare(before: list[CaseOutcome], after: list[CaseOutcome]) -> list[dict[str, Any]]:
    """Per case of ``after``: both results and whether it got better, worse
    or stayed; a case the other version lacks is new."""
    old = {c.name: c for c in before}
    rows = []
    for case in after:
        was = old.get(case.name)
        if was is None:
            change = "new"
        elif was.passed == case.passed:
            change = "same"
        else:
            change = "better" if case.passed else "worse"
        rows.append(
            {
                "name": case.name,
                "change": change,
                "before": None if was is None else was.report(),
                "after": case.report(),
            }
        )
    return rows


def pending(*runs: list[CaseOutcome]) -> list[dict[str, Any]]:
    """The judged checks of ``runs`` without a verdict, each key once."""
    seen: dict[str, dict[str, Any]] = {}
    for outcomes in runs:
        for case in outcomes:
            for check in case.checks:
                if check.pending is not None:
                    seen.setdefault(check.pending["key"], check.pending)
    return list(seen.values())
