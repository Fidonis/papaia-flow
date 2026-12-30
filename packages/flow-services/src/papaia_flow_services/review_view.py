"""What the review of a version shows (FL-06, FLO-07-A1; ADR 0163).

``GET /releases/{release_id}`` adds ``review``: the changes against the
version that was active before as items the console says in plain words
("Schritt hinzugefügt: …"), and a line-by-line text compare of both
definitions. Both are derived on read and never stored. An item names a kind
and the plain name of a step or trigger (its ``title``, else its id); it never
carries a value of the definition beyond that.

``model_dependent`` names the steps whose value or condition reads the answer
of a model step (FLO-45-A9, ADR 0159): the check report of the version says
which, and the review shows them, by plain name and with the model steps they
read, before a reviewer approves the version. A target never comes from a
model answer (the check refuses that version), so what is listed is what the
model decides along with the fixed definition.

``self_review`` tells the console that the caller authored the version and
that the four-eyes setting keeps them from reviewing it (E-18, ADR 0151):
the console then shows no decision buttons, only the fixed text of
``FLOW-REVIEW-SELF``. It is display only; flow-control refuses the decision
itself (403 ``review_self``).

``evaluation`` is the state of the test-set run a version with a model step
needs before its approval (ADR 0083, #262): what is missing and which cases
failed, by the names the definition gives them. An answer of the model is
never part of it; flow-control decides the gate itself.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Mapping
from typing import Any

from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import validate_text
from papaia_flow_definition.walk import iter_steps
from papaia_flow_release.evaluation import EVALUATION_STANDIN, llm_steps, refusal
from papaia_flow_services.block_catalogue import TITLES, TRIGGER_TITLES

# Bounds of what one review shows; a longer compare is cut and says so.
MAX_LINES = 4000
MAX_CHANGES = 200
NAME_MAX = 200
# A step names its block with a version (``llm@1``, ``mail/send@1``).
_STEP_TYPE = re.compile(r"^[a-z][a-z0-9._/-]{0,127}@[0-9]{1,4}$")


def _name(item: Mapping[str, Any]) -> str:
    name = item.get("title")
    text = name if isinstance(name, str) and name.strip() else str(item.get("id", ""))
    return " ".join(text.split())[:NAME_MAX]


def _by_id(items: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(items, list):
        return {}
    return {str(i["id"]): i for i in items if isinstance(i, dict) and isinstance(i.get("id"), str)}


def _spec(data: Mapping[str, Any] | None) -> Mapping[str, Any]:
    spec = (data or {}).get("spec")
    return spec if isinstance(spec, Mapping) else {}


def _listed(
    kind: str, old: dict[str, dict[str, Any]], new: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for key, item in new.items():
        if key not in old:
            out.append({"kind": f"{kind}_added", "name": _name(item)})
    for key, item in old.items():
        if key not in new:
            out.append({"kind": f"{kind}_removed", "name": _name(item)})
    for key, item in new.items():
        if key in old and old[key] != item:
            out.append({"kind": f"{kind}_changed", "name": _name(item)})
    return out


OUTLINE_MAX = 200
_NESTED = ("steps", "catch", "finally", "default")
_BRANCHED = ("branches", "cases")


def _block_title(kind: str, trigger: bool) -> dict[str, str]:
    """The title of a block in German and English; a block of a provider by its type."""
    name = kind.split("@", 1)[0]
    words = (TRIGGER_TITLES.get(name) if trigger else None) or TITLES.get(name)
    return {"de": words[0], "en": words[1]} if words else {"de": name, "en": name}


_PLACEHOLDER = re.compile(r"\$\{\s*([^}]*?)\s*\}")


def _readable(title: str) -> str:
    """A title with its values as placeholders a reviewer reads:
    ``Antrag: ${trigger.data.subject}`` becomes ``Antrag: ‹subject›``."""
    return _PLACEHOLDER.sub(lambda m: "‹" + (m.group(1).rsplit(".", 1)[-1] or "…") + "›", title)


def outline(after: Mapping[str, Any]) -> list[dict[str, Any]]:
    """What the workflow does, in order (round 2, no. 9): its triggers and
    steps with their titles and the title of their block, nested steps one
    level deeper. The review shows it above the text compare."""
    out: list[dict[str, Any]] = []

    def item(raw: Any, depth: int, trigger: bool) -> None:
        if len(out) >= OUTLINE_MAX or not isinstance(raw, Mapping):
            return
        title = raw.get("title")
        out.append(
            {
                "kind": "trigger" if trigger else "step",
                "depth": depth,
                "name": _readable(_name(raw)),
                # Without a title the review names the block only, not the id.
                "titled": isinstance(title, str) and bool(title.strip()),
                "block": _block_title(str(raw.get("type", "")), trigger),
            }
        )
        if not trigger:
            for key in _NESTED:
                for child in raw.get(key) or [] if isinstance(raw.get(key), list) else []:
                    item(child, depth + 1, False)
            for key in _BRANCHED:
                for branch in raw.get(key) or [] if isinstance(raw.get(key), list) else []:
                    if isinstance(branch, Mapping) and isinstance(branch.get("steps"), list):
                        for child in branch["steps"]:
                            item(child, depth + 1, False)

    spec = _spec(after)
    for trig in spec.get("triggers") or [] if isinstance(spec.get("triggers"), list) else []:
        item(trig, 0, True)
    for step in spec.get("steps") or [] if isinstance(spec.get("steps"), list) else []:
        item(step, 0, False)
    return out


# The folder trigger of the shipped files provider: its first poll starts
# without a position and delivers every file already in the folder.
FOLDER_TRIGGER = "files/new_file@"


def existing_files(
    before: Mapping[str, Any] | None, after: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """The folder triggers that start a run for every file already in the
    folder once the version is active (round 2, no. 8): the subscription of a
    trigger keeps its position from the version before only when that version
    had the same trigger (same id and type); every other folder trigger
    begins without one. The review names them before the activation."""
    old = _by_id(_spec(before).get("triggers"))
    out: list[dict[str, Any]] = []
    for key, trig in _by_id(_spec(after).get("triggers")).items():
        kind = str(trig.get("type", ""))
        if not kind.startswith(FOLDER_TRIGGER):
            continue
        if key in old and str(old[key].get("type", "")) == kind:
            continue
        config = trig.get("config")
        config = config if isinstance(config, Mapping) else {}
        directory = config.get("directory")
        out.append(
            {
                "directory": directory.strip("/")[:NAME_MAX] if isinstance(directory, str) else "",
                "subfolders": config.get("subfolders") is True,
            }
        )
    return out


def changes(before: Mapping[str, Any] | None, after: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The changes from ``before`` (None: the first version) to ``after``,
    by kind: ``step_added``, ``step_removed``, ``step_changed``,
    ``step_moved`` (with ``from`` and ``to``, positions counted from 1),
    ``trigger_added``, ``trigger_removed``, ``trigger_changed``,
    ``run_as_changed``, ``data_class_changed`` (with ``from`` and ``to``)
    and ``first_version``. Steps are those of the top level."""
    if before is None:
        return [{"kind": "first_version"}]
    old_spec, new_spec = _spec(before), _spec(after)
    old_steps, new_steps = _by_id(old_spec.get("steps")), _by_id(new_spec.get("steps"))
    out = _listed("step", old_steps, new_steps)
    kept_old = [k for k in old_steps if k in new_steps]
    kept_new = [k for k in new_steps if k in old_steps]
    for key in kept_new:
        if kept_old.index(key) != kept_new.index(key):
            out.append(
                {
                    "kind": "step_moved",
                    "name": _name(new_steps[key]),
                    "from": list(old_steps).index(key) + 1,
                    "to": list(new_steps).index(key) + 1,
                }
            )
    out += _listed("trigger", _by_id(old_spec.get("triggers")), _by_id(new_spec.get("triggers")))
    if old_spec.get("run_as") != new_spec.get("run_as"):
        out.append({"kind": "run_as_changed"})
    if old_spec.get("data_class") != new_spec.get("data_class"):
        out.append(
            {
                "kind": "data_class_changed",
                "from": str(old_spec.get("data_class") or ""),
                "to": str(new_spec.get("data_class") or ""),
            }
        )
    return out[:MAX_CHANGES]


def compare(before: str | None, after: str) -> dict[str, Any]:
    """Line-by-line compare of two definitions: each line with ``op`` ``=``
    (both), ``-`` (only before) or ``+`` (only after)."""
    old = (before or "").splitlines()
    new = after.splitlines()
    lines: list[dict[str, str]] = []
    matcher = difflib.SequenceMatcher(a=old, b=new, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            lines += [{"op": "=", "text": t} for t in old[i1:i2]]
            continue
        lines += [{"op": "-", "text": t} for t in old[i1:i2]]
        lines += [{"op": "+", "text": t} for t in new[j1:j2]]
    return {"lines": lines[:MAX_LINES], "cut": len(lines) > MAX_LINES}


def _step_names(steps: Any, out: dict[str, str]) -> dict[str, str]:
    """The plain name of every step by id, nested steps included."""
    if isinstance(steps, list):
        for item in steps:
            _step_names(item, out)
    elif isinstance(steps, Mapping):
        kind = steps.get("type")
        if isinstance(steps.get("id"), str) and isinstance(kind, str) and _STEP_TYPE.match(kind):
            out.setdefault(steps["id"], _name(steps))
        for value in steps.values():
            if isinstance(value, list | Mapping):
                _step_names(value, out)
    return out


def model_dependent(text: str) -> list[dict[str, Any]]:
    """The steps of the definition ``text`` whose value or condition reads a
    model answer, in order: ``step`` and the ``models`` it reads, by plain
    name. A text that is no definition names none."""
    try:
        data = load(text).data
    except DefinitionError:
        return []
    names = _step_names(_spec(data).get("steps"), {})
    out: list[dict[str, Any]] = []
    for item in validate_text(text).model_dependent[:MAX_CHANGES]:
        step = str(item["step"])
        models = [names.get(str(m), str(m)) for m in item["models"]]
        out.append({"step": names.get(step, step), "models": models[:MAX_CHANGES]})
    return out


def self_review(release: Mapping[str, Any], person: str, needs: list[str]) -> bool:
    """Whether ``person`` authored ``release`` and may not review it while
    ``needs`` (the reasons for a second person) is not empty."""
    authors = {*release.get("authors", []), release.get("submitter", "")} - {""}
    return bool(person) and person in authors and bool(needs)


def evaluation(
    text: str,
    lock: Mapping[str, Any] | None,
    newest: Mapping[str, Any] | None,
    finished: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """The test-set run of a version with a model step, None without one.

    ``newest`` is the latest run of the pins of ``lock`` in any state,
    ``finished`` the latest one with a verdict: a run that is still open does
    not withdraw an earlier pass, so the gate reads ``finished``. ``state`` is
    ``impossible`` when no run can help (``code`` says why), ``missing``
    without a run, else the state of the newest one. ``open`` says that
    nothing of the gate keeps the version from approval; the result of a
    stand-in counts in a development stack only, which flow-control knows."""
    if not llm_steps(lock):
        return None
    never = refusal(lock, {"state": "passed"}, accept_standin=True)
    code = refusal(lock, finished)
    out: dict[str, Any] = {
        "state": "impossible" if never else "missing" if newest is None else newest["state"],
        "code": code or None,
        "open": code in {"", EVALUATION_STANDIN},
        "finished_at": None if newest is None else newest.get("finished_at"),
        "cases": 0,
        "failed": [],
    }
    steps = {ref.pointer: ref.step for ref in iter_steps(load(text).data)}
    pinned = [steps[pointer] for pointer in llm_steps(lock) if pointer in steps]
    out["cases"] = sum(len((step.get("tests") or {}).get("cases") or []) for step in pinned)
    for result in (newest or {}).get("results") or []:
        if not result.get("failed") or len(out["failed"]) >= MAX_CHANGES:
            continue
        step = steps.get(str(result["step"])) or {}
        cases = (step.get("tests") or {}).get("cases") or []
        index = int(result["case"])
        name = cases[index].get("name") if index < len(cases) else None
        out["failed"].append(
            {
                "step": _name(step),
                "case": index + 1,
                "name": " ".join(str(name or "").split())[:NAME_MAX],
                # ``contains``, ``schema`` …, or ``call:<reason>`` when the model gave no answer.
                "check": str(result["failed"])[:NAME_MAX],
            }
        )
    return out
