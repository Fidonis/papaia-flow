"""Identity sections of a run (AR-06, ADR 0092).

A ``caller`` run is one short section as the person who started it. It may
go on as declared ``service``: top-level ``block`` steps with ``as: service``
after the caller steps, under the identity of ``run_as.identity``. There is
no way back to the person and no silent switch: the split is part of the
definition, the validator shows it and the release carries it.
"""

from __future__ import annotations

from typing import Any


def _spec(data: dict[str, Any]) -> dict[str, Any]:
    spec = data.get("spec")
    return spec if isinstance(spec, dict) else {}


def _run_as(data: dict[str, Any]) -> dict[str, Any]:
    run_as = _spec(data).get("run_as")
    return run_as if isinstance(run_as, dict) else {}


def is_service_block(step: Any) -> bool:
    return (
        isinstance(step, dict)
        and str(step.get("type", "")).split("@", 1)[0] == "block"
        and step.get("as") == "service"
    )


def service_blocks(data: dict[str, Any]) -> frozenset[str]:
    """Ids of the top-level service blocks of a ``caller`` run; empty otherwise."""
    if _run_as(data).get("mode") != "caller":
        return frozenset()
    steps = _spec(data).get("steps")
    if not isinstance(steps, list):
        return frozenset()
    return frozenset(str(s.get("id")) for s in steps if is_service_block(s))


def _service(data: dict[str, Any]) -> dict[str, Any]:
    return {"mode": "service", "identity": _run_as(data).get("identity")}


def step_mode(data: dict[str, Any], path: str) -> dict[str, Any]:
    """The identity a step at plan ``path`` runs under."""
    run_as = _run_as(data)
    if run_as.get("mode") != "caller":
        return dict(run_as)
    head, _, rest = path.partition("/")
    if rest and head in service_blocks(data):
        return _service(data)
    return {"mode": "caller"}


def sections(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The sections in order, each with the ids of its top-level steps (the
    steps of a service block by their own ids)."""
    steps = [s for s in _spec(data).get("steps") or [] if isinstance(s, dict)]
    run_as = _run_as(data)
    if run_as.get("mode") != "caller":
        whole = dict(run_as)
        whole["steps"] = [str(s.get("id")) for s in steps]
        return [whole]
    out: list[dict[str, Any]] = []
    for step in steps:
        if is_service_block(step):
            ids = [str(s.get("id")) for s in step.get("steps") or [] if isinstance(s, dict)]
            section = _service(data)
        else:
            ids = [str(step.get("id"))]
            section = {"mode": "caller"}
        if out and {k: v for k, v in out[-1].items() if k != "steps"} == section:
            out[-1]["steps"].extend(ids)
        else:
            out.append({**section, "steps": ids})
    return out
