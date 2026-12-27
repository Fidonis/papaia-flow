"""Validation of a definition text (FA-14): one function for API and CLI.

Order: strict YAML (AR-10) → type names (AR-27, FA-05) → JSON Schema (AR-11,
FA-04, FA-22, FA-32) → expressions (AR-07, AR-08, AR-46) → references between
steps → fixed SQL statement text (PLT-63) → host names and secrets (AR-12) →
identity modes (AR-06 with the
fallback of ADR 0011) → synchronous time limit (AR-49).
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from papaia_flow_definition import compliance, conversation
from papaia_flow_definition import settings as setting_rules
from papaia_flow_definition.digest import behaviour_digest, definition_digest
from papaia_flow_definition.errors import DefinitionError, Issue
from papaia_flow_definition.expressions import ExpressionError, check
from papaia_flow_definition.interpolation import InterpolationError, parse
from papaia_flow_definition.mcp import provider_name
from papaia_flow_definition.schema import (
    ANSWER_BODY_MAX_BYTES,
    ANSWER_CLASSES,
    ANSWER_TRIGGER_TYPE,
    BUILTIN_STEP_TYPES,
    BUILTIN_TRIGGER_TYPES,
    DATA_CLASSES,
    MODEL_TYPES,
    PROVIDER_TYPE_PATTERN,
    SERVICE_ACCOUNT_PATTERN,
    WAITING_TYPES,
    build_schema,
)
from papaia_flow_definition.sections import is_service_block, sections
from papaia_flow_definition.strict_yaml import Document, escape, load
from papaia_flow_definition.walk import StepRef, iter_steps, iter_triggers

_PROVIDER_TYPE = re.compile(PROVIDER_TYPE_PATTERN)
_SERVICE_ACCOUNT = re.compile(SERVICE_ACCOUNT_PATTERN)
# An approval lends no rights (FL-15, RE-58): nothing acts with the rights of
# the approving person.
_NO_APPROVER = (
    "run identity 'approver' does not exist: an approval lends no rights; a step that"
    " needs rights after an approval runs as 'service' with svc-flow-<purpose>"
)
# The plain text of FL-14 (FLO-28-A2; guided start in part 1 of the module).
SCHEDULE_NO_SA_TEXT = "Zeitgesteuerte Abläufe brauchen ein Dienstkonto"
EVENT_NO_SA_TEXT = "Abläufe, die von selbst starten, laufen unter einem Dienstkonto"
_SYNC_TYPES = frozenset(
    {"mcp", "llm", "notify", "set", "transform", "data", "validate"}
    | {"artifact.put", "artifact.get", "state.get", "state.set", "emit", "answer"}
)
_LOOP_TYPES = frozenset({"for", "batch"})
# Steps whose output is computed from what they read: an answer of a model
# stays one through them (PLT-60, ADR 0159).
_DERIVING_TYPES = frozenset({"set", "transform", "data", "validate", "artifact.get"})
# Steps whose output may be the answer of a model: a model step, and a
# subflow, whose child definition the check does not read (ADR 0159).
_ANSWER_TYPES = MODEL_TYPES | {"subflow"}
# Fields that name where a step acts or who acts on it. Their value never
# comes from the answer of a model (PLT-60 (1)(2), LLM06). ``connection``,
# ``channel``, ``event_type``, subflows and identities are literals by the
# schema already.
_TARGET_FIELDS: dict[str, tuple[str, ...]] = {
    "mcp": ("server", "tool"),
    "notify": ("to",),
    "approval": ("assignees", "escalation"),
    "validate": ("review",),
    "state.get": ("key",),
    "state.set": ("key",),
}
# Inputs of the shipped providers that name a recipient, an address or an
# operation: targets as well. The paths of ``files`` stay values: the
# connection fixes the share and the provider confines every path to it.
# ``test_provider_targets`` in flow-services keeps every name here an input
# of the action's manifest.
PROVIDER_TARGETS: dict[str, tuple[str, ...]] = {
    "mail/send": ("to", "cc", "bcc", "reply_to"),
    "mail/move": ("message", "folder"),
    "http/get": ("path",),
    "http/request": ("method", "path"),
    "http/event": ("path",),
    "soap/call": ("operation", "soap_action", "namespace"),
    "mqtt/publish": ("topic",),
    "modbus/write": ("table", "address"),
}
# Steps of the shipped provider ``sql``: their statement is text of the
# released definition, never assembled from run data (PLT-63-A1).
_SQL_PROVIDER = "sql/"
# Inputs of a soap step that name XML, not a target: a namespace or a SOAP
# action is a URI by convention (urn:…, http://tempuri.org/), and the provider
# connects only to the endpoint of the connection (AR-12, SE-33).
_SOAP_PROVIDER = "soap/"
_SOAP_NAME_INPUTS = ("namespace", "soap_action")
_SOAP_LOOKUP = "soap/lookup@"
# Triggers whose runs a person starts through the API: their start event
# names the person as ``trigger.started_by`` (ADR 0104).
PERSON_TRIGGERS = frozenset({"manual@1", "api@1", "mcp@1", "form@1", "webhook@1"})
# A webhook called with a person's token (ADR 0169).
PERSON_WEBHOOK = "webhook@1"
STARTED_BY = "trigger.started_by"
# Expressions of the reply into the conversation (ADR 0150).
REPLY_POINTER = "/spec/conversation/reply/"
NOTES_POINTER = "/spec/notes/"
# A pinned source of a dynamic MCP step: literal ``<server>/<tool>`` (C7).
_PINNED = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9_.-]+$")
# Tools of the map a run must not call: feedback reaches the map offline (C4).
_MAP_FEEDBACK = frozenset({"report_outcome"})
# A 'caller' run is one section of at most 600 s (P-05, ADR 0055); a step
# without a timeout counts with the default step timeout (GW-21).
CALLER_SECTION_MAX_S = 600
# Above this a section can outlast a fresh access token of the IdP (T-74).
CALLER_SECTION_HINT_S = 300
DEFAULT_STEP_TIMEOUT_S = 300
# Kinds the planner works out itself, without a step plan (planner.py,
# ``Interpreter._step_body``): they take no time of their own in a section
# and their time limit has no effect. A container counts by its steps.
UNPLANNED_KINDS = frozenset(
    {"switch", "for", "repeat", "parallel", "try", "block", "set", "transform", "data", "end"}
)
_UNIT_SECONDS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "bh": 3600, "bd": 86400}
_DURATION = re.compile(r"^([1-9][0-9]*)(ms|s|m|h|d|bh|bd)$")

_SCHEME = re.compile(r"\b[a-z][a-z0-9+.-]*://", re.IGNORECASE)
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_DOMAIN = re.compile(
    r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"(?:com|net|org|de|eu|at|ch|io|info|biz|local|lan|internal|intranet|corp|home|localdomain)\b",
    re.IGNORECASE,
)
_HOST_PATTERNS = (_SCHEME, _IPV4, _DOMAIN)
# A mail address names a mailbox, not a server the step dials: the mail
# provider sends through its connection alone. Its domain is no host of
# AR-12, so a recipient or an address in a text is not refused for it.
_MAIL_ADDRESS = re.compile(r"[A-Za-z0-9._%+-]{1,64}@(?:[A-Za-z0-9-]{1,63}\.)+[A-Za-z]{2,63}\b")
# In the statement of a sql step a dotted name is schema.table or table.column
# (``billing.info``, ``orders.de``), not a host: the provider dials only the
# connection and refuses calls that reach another server (T-48). A URL or an
# IP address in the statement is still refused.
_SQL_HOST_PATTERNS = (_SCHEME, _IPV4)
_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"),
    re.compile(
        r"\b(?:password|passwd|pwd|secret|api[_-]?key|token)\s*[:=]\s*\S{4,}", re.IGNORECASE
    ),
)
_SECRET_KEY = re.compile(
    r"^(?:password|passwd|secret|client_secret|api[_-]?key|token|access_token|private_key)$",
    re.IGNORECASE,
)

_SCHEMA_CODES = {
    "required": "FLOW-SCHEMA-REQUIRED",
    "type": "FLOW-SCHEMA-TYPE",
    "enum": "FLOW-SCHEMA-VALUE",
    "const": "FLOW-SCHEMA-VALUE",
    "pattern": "FLOW-SCHEMA-PATTERN",
    "minimum": "FLOW-SCHEMA-RANGE",
    "maximum": "FLOW-SCHEMA-RANGE",
    "minItems": "FLOW-SCHEMA-RANGE",
    "maxItems": "FLOW-SCHEMA-RANGE",
    "minProperties": "FLOW-SCHEMA-RANGE",
    "oneOf": "FLOW-SCHEMA-ONE-OF",
}
_QUOTED = re.compile(r"'([^']*)'")


@dataclass(frozen=True)
class ValidatorSettings:
    """Installation limits used by the validator (part 2)."""

    sync_timeout_limit_s: int = 5 * 60  # GW-21 default
    # MCP server names under which the installation reaches the knowledge map
    # (ADR 0072).
    knowledge_servers: frozenset[str] = frozenset({"KnowledgeMap"})
    # True once the map accepts per-workflow service principals (C3; KM-P04 to
    # KM-P07). Until then a map lookup runs only with the caller's token: a
    # service account is refused at the check (FL-33, FLO-46-A3, T21).
    knowledge_service_principals: bool = False
    # Purpose categories of the installation (ADR 0073).
    codetermination: compliance.Codetermination = field(default_factory=compliance.Codetermination)
    # At release a missing compliance statement is an error (ADR 0073).
    release: bool = False
    # True where the delegation key is configured (ADR 0137 and its addendum):
    # a person run redeems the delegation flow.run per step, so it has no
    # section and may wait. Set by the service from its settings, never from
    # the definition; off, the section rules of ADR 0055 apply unchanged.
    delegated_person_runs: bool = False


@dataclass(frozen=True)
class ExpressionInfo:
    path: str
    source: str
    reads: frozenset[str]

    def to_dict(self) -> dict[str, object]:
        return {"path": self.path, "source": self.source, "reads": sorted(self.reads)}


@dataclass
class ValidationReport:
    issues: list[Issue] = field(default_factory=list)
    expressions: list[ExpressionInfo] = field(default_factory=list)
    definition_digest: str = ""
    behaviour_digest: str = ""
    # Hints that do not block submission (T-74).
    warnings: list[Issue] = field(default_factory=list)
    # Which steps run under which identity (AR-06; A11 shows the split).
    sections: list[dict[str, Any]] = field(default_factory=list)
    # Steps whose values or conditions come from a model answer (FLO-45-A9).
    model_dependent: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "issues": [i.to_dict() for i in self.issues],
            "warnings": [w.to_dict() for w in self.warnings],
            "expressions": [e.to_dict() for e in self.expressions],
            "definition_digest": self.definition_digest,
            "behaviour_digest": self.behaviour_digest,
            "sections": self.sections,
            "model_dependent": self.model_dependent,
        }


@functools.cache
def _schema_validator() -> Draft202012Validator:
    return Draft202012Validator(build_schema())


# Outcomes an escalation with then: reject may deliver (ADR 0077).
REJECT_OUTCOMES = ("reject", "rejected")


def _base(type_name: str) -> str:
    return type_name.split("@", 1)[0]


def _grow(table: dict[str, set[str]], key: str, models: set[str]) -> bool:
    """Add ``models`` to ``table[key]``; True when that changed it."""
    if models <= table.get(key, set()):
        return False
    table[key] = table.get(key, set()) | models
    return True


def _reads_started_by(path: str) -> bool:
    return path == STARTED_BY or path.startswith((STARTED_BY + ".", STARTED_BY + "["))


def _seconds(duration: Any) -> float | None:
    match = _DURATION.match(duration) if isinstance(duration, str) else None
    return int(match.group(1)) * _UNIT_SECONDS[match.group(2)] if match else None


class _Checker:
    def __init__(self, doc: Document, settings: ValidatorSettings) -> None:
        self.doc = doc
        self.settings = settings
        self.data = doc.data
        self.issues: list[Issue] = []
        self.warnings: list[Issue] = []
        self.expressions: list[ExpressionInfo] = []
        self.steps = iter_steps(self.data)
        self.triggers = iter_triggers(self.data)

    def add(self, code: str, path: str, message: str, at: tuple[int, int] | None = None) -> None:
        line, column = at or self.doc.position(path)
        self.issues.append(Issue(code, path, line, column, message))

    def warn(self, code: str, path: str, message: str) -> None:
        line, column = self.doc.position(path)
        self.warnings.append(Issue(code, path, line, column, message))

    # -- compliance fields (review panel item 7) -----------------------------------------
    def compliance(self) -> None:
        spec = self.data.get("spec")
        if not isinstance(spec, dict):
            return
        compliance.check(
            spec,
            (ref.type for ref in self.steps),
            self.settings.codetermination,
            error=self.add,
            warn=self.warn,
            release=self.settings.release,
        )

    # -- type names --------------------------------------------------------------------
    def type_names(self) -> set[str]:
        unknown: set[str] = set()
        builtin_steps = {f"{t}@1" for t in BUILTIN_STEP_TYPES}
        builtin_triggers = {f"{t}@1" for t in BUILTIN_TRIGGER_TYPES}
        items: list[tuple[dict[str, Any], str, set[str]]] = [
            (ref.step, ref.pointer, builtin_steps) for ref in self.steps
        ]
        items += [(t, p, builtin_triggers) for t, p in self.triggers]
        for item, pointer, builtin in items:
            name = item.get("type")
            if not isinstance(name, str):
                continue
            if name not in builtin and not _PROVIDER_TYPE.match(name):
                unknown.add(pointer)
                self.add("FLOW-STEP-UNKNOWN-TYPE", f"{pointer}/type", f"unknown type {name!r}")
        return unknown

    # -- JSON Schema -------------------------------------------------------------------
    def schema(self, skip: set[str]) -> None:
        seen: set[tuple[str, str]] = set()
        for error in _schema_validator().iter_errors(self.data):
            for code, path, message in self._map(error):
                if any(path == s or path.startswith(s + "/") for s in skip):
                    continue
                if (code, path) not in seen:
                    seen.add((code, path))
                    self.add(code, path, message)
        self.issues.sort(key=lambda i: (i.line, i.column, i.code))

    @staticmethod
    def _map(error: ValidationError) -> Iterator[tuple[str, str, str]]:
        path = "".join(f"/{escape(str(p))}" for p in error.absolute_path)
        kind = str(error.validator)
        if kind in ("unevaluatedProperties", "additionalProperties"):
            inner = error.message.split("(", 1)[-1]
            for name in _QUOTED.findall(inner):
                yield (
                    "FLOW-SCHEMA-UNKNOWN-FIELD",
                    f"{path}/{escape(name)}",
                    f"unknown field {name!r}",
                )
            return
        if kind == "required":
            names = _QUOTED.findall(error.message)
            name = names[0] if names else ""
            yield "FLOW-SCHEMA-REQUIRED", f"{path}/{escape(name)}", f"{name!r} is required"
            return
        if kind == "anyOf" and path.endswith("/type"):
            return  # reported as FLOW-STEP-UNKNOWN-TYPE
        yield _SCHEMA_CODES.get(kind, "FLOW-SCHEMA-INVALID"), path, error.message

    # -- expressions and references ----------------------------------------------------
    def _strings(self, node: Any, pointer: str) -> Iterator[tuple[str, str]]:
        if isinstance(node, str):
            yield pointer, node
        elif isinstance(node, dict):
            for key, value in node.items():
                yield from self._strings(value, f"{pointer}/{escape(key)}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                yield from self._strings(value, f"{pointer}/{index}")

    def _owner(self, pointer: str) -> StepRef | None:
        best: StepRef | None = None
        for ref in self.steps:
            if pointer.startswith(ref.pointer + "/") and (
                best is None or len(ref.pointer) > len(best.pointer)
            ):
                best = ref
        return best

    def expressions_and_references(self) -> None:
        by_id = {ref.id: ref for ref in self.steps}
        for pointer, text in self._strings(self.data, ""):
            try:
                segments = parse(text)
            except InterpolationError as exc:
                self.add(
                    exc.code, pointer, exc.message, self.doc.locate(pointer, 1, exc.offset + 1)
                )
                continue
            for segment in segments:
                if segment.expr is None:
                    continue
                try:
                    checked = check(segment.expr)
                except ExpressionError as exc:
                    column = segment.offset + exc.column if exc.line == 1 else exc.column
                    self.add(
                        exc.code, pointer, exc.message, self.doc.locate(pointer, exc.line, column)
                    )
                    continue
                self.expressions.append(ExpressionInfo(pointer, segment.expr, checked.reads))
                self._scope(pointer, checked.reads, by_id)

    def _scope(self, pointer: str, reads: frozenset[str], by_id: dict[str, StepRef]) -> None:
        owner = self._owner(pointer)
        if pointer.startswith(REPLY_POINTER):
            self._reply_scope(pointer, reads, by_id, "FLOW-CONVERSATION-REPLY-SCOPE", "the reply")
            return
        if pointer.startswith(NOTES_POINTER):
            self._reply_scope(pointer, reads, by_id, "FLOW-NOTES-SCOPE", "a note")
            return
        for path in sorted(reads):
            root = path.split(".")[0].split("[")[0]
            if root == "steps":
                self._step_reference(pointer, path, owner, by_id)
            elif root == "previous":
                self._previous(pointer, path, owner, by_id)
            elif _reads_started_by(path) and not self._started_by_persons():
                self.add(
                    "FLOW-EXPR-STARTED-BY-UNAVAILABLE",
                    pointer,
                    "'trigger.started_by' is only set when every trigger is started by a"
                    " person (manual, api, mcp, form)",
                )
            elif root == "settings":
                self._setting(pointer, path, owner)
            elif root == "item" and not (
                owner
                and (
                    any(_base(a.type) in _LOOP_TYPES for a in owner.ancestors)
                    or _per_element(owner, pointer)
                )
            ):
                self.add(
                    "FLOW-EXPR-ITEM-OUTSIDE",
                    pointer,
                    "'item' is only defined inside for and batch and in the operations of data",
                )
            elif root == "input" and not (
                owner
                and _base(owner.type) == "validate"
                and pointer.startswith(owner.pointer + "/rules/")
            ):
                self.add(
                    "FLOW-EXPR-INPUT-OUTSIDE", pointer, "'input' is only defined in validate rules"
                )

    def _reply_scope(
        self,
        pointer: str,
        reads: frozenset[str],
        by_id: dict[str, StepRef],
        code: str,
        what: str,
    ) -> None:
        """The reply into the conversation (ADR 0150) and the notes of a run
        (ADR 0187) are rendered after the last step: they read outputs of
        steps of the definition and the start event, nothing else."""
        for path in sorted(reads):
            root = path.split(".")[0].split("[")[0]
            if root == "trigger":
                continue
            target = path.split(".")[1].split("[")[0] if "." in path else ""
            if root != "steps" or not target:
                self.add(code, pointer, f"{what} reads steps.<id>.output and the trigger only")
            elif target not in by_id:
                self.add("FLOW-EXPR-UNKNOWN-STEP", pointer, f"no step with id {target!r}")

    # -- FL-26, ADR 0150 ------------------------------------------------------------------
    def conversation(self) -> None:
        """A reply needs a workflow a person starts from a conversation."""
        block = conversation.block(self.data)
        if "reply" in block and block.get("startable") is not True:
            self.add(
                "FLOW-CONVERSATION-REPLY-NOT-STARTABLE",
                "/spec/conversation/reply",
                "a reply is sent only to runs started from a conversation; set startable: true",
            )

    def _setting(self, pointer: str, path: str, owner: StepRef | None) -> None:
        """``settings.<name>`` (ADR 0117): declared, and read inside a step.
        Trigger filters, signal correlations and the concurrency key are
        evaluated before a run exists; a run pins its settings."""
        if owner is None:
            self.add(
                "FLOW-EXPR-SETTINGS-OUTSIDE", pointer, "'settings' is only defined inside steps"
            )
            return
        parts = path.split(".")
        if len(parts) < 2:  # noqa: PLR2004 - bare `settings`
            return
        name = parts[1].split("[")[0]
        if name not in setting_rules.declared(self.data):
            self.add(
                "FLOW-EXPR-SETTING-UNDECLARED",
                pointer,
                f"setting {name!r} is not declared in spec.settings",
            )

    def settings_block(self) -> None:
        """Defaults and enums of ``spec.settings`` fit the declared type."""
        for name, decl in setting_rules.declared(self.data).items():
            base = f"/spec/settings/{escape(name)}"
            kind = decl.get("type")
            if kind not in setting_rules.TYPES or "default" not in decl:
                continue  # reported by the schema
            allowed = decl.get("enum")
            for index, value in enumerate(allowed if isinstance(allowed, list) else []):
                problem = setting_rules.type_problem(kind, value)
                if problem is not None:
                    self.add(
                        "FLOW-SETTING-INVALID", f"{base}/enum/{index}", f"enum value {problem}"
                    )
            problem = setting_rules.value_problem(decl, decl["default"])
            if problem is not None:
                self.add("FLOW-SETTING-INVALID", f"{base}/default", f"default {problem}")

    def _previous(
        self, pointer: str, path: str, owner: StepRef | None, by_id: dict[str, StepRef]
    ) -> None:
        """``previous.<id>``: a step of the innermost enclosing repeat body in
        the round before (ADR 0105). A batch in between runs as chunk runs,
        which carry no round."""
        rounds = None
        for ancestor in reversed(owner.ancestors if owner else ()):
            kind = _base(ancestor.type)
            if kind == "batch":
                break
            if kind == "repeat":
                rounds = ancestor
                break
        if rounds is None:
            self.add(
                "FLOW-EXPR-PREVIOUS-OUTSIDE",
                pointer,
                "'previous' is only defined in the body of a repeat",
            )
            return
        parts = path.split(".")
        if len(parts) < 2:  # noqa: PLR2004 - bare `previous`
            return
        target_id = parts[1].split("[")[0]
        target = by_id.get(target_id)
        if target is None:
            self.add("FLOW-EXPR-UNKNOWN-STEP", pointer, f"no step with id {target_id!r}")
        elif rounds not in target.ancestors:
            self.add(
                "FLOW-EXPR-PREVIOUS-STEP",
                pointer,
                f"step {target_id!r} is not in the body of repeat {rounds.id!r}",
            )

    def _started_by_persons(self) -> bool:
        return all(t.get("type") in PERSON_TRIGGERS for t, _ in self.triggers)

    def _step_reference(
        self, pointer: str, path: str, owner: StepRef | None, by_id: dict[str, StepRef]
    ) -> None:
        parts = path.split(".")
        if len(parts) < 2:  # noqa: PLR2004 - bare `steps`
            return
        target_id = parts[1].split("[")[0]
        target = by_id.get(target_id)
        if target is None:
            self.add("FLOW-EXPR-UNKNOWN-STEP", pointer, f"no step with id {target_id!r}")
            return
        if owner is None:
            self.add("FLOW-EXPR-FORWARD-REFERENCE", pointer, f"step {target_id!r} has not run here")
            return
        visible = target.order < owner.order and target not in owner.ancestors
        own_child = owner in target.ancestors
        compensation = owner.compensation_of is not None and (
            target is owner.compensation_of or target.order < owner.compensation_of.order
        )
        if not (visible or own_child or compensation):
            self.add("FLOW-EXPR-FORWARD-REFERENCE", pointer, f"step {target_id!r} has not run here")

    # -- PLT-63-A1 ---------------------------------------------------------------------
    def sql_statements(self) -> None:
        """The statement of a ``sql`` step is fixed text of the definition.

        An expression in it would let an event, a form or a model choose the
        SQL text; values travel as ``params`` only."""
        for ref in self.steps:
            if not ref.type.startswith(_SQL_PROVIDER):
                continue
            node = ref.step.get("input")
            pointer = f"{ref.pointer}/input"
            if isinstance(node, dict):
                node = node.get("statement")
                pointer += "/statement"
            if any(self._interpolated(text) for _, text in self._strings(node, pointer)):
                self.add(
                    "FLOW-SQL-STATEMENT-DYNAMIC",
                    pointer,
                    "the statement of a sql step is fixed text; pass values as named params",
                )

    def soap_lookups(self) -> None:
        """Operation and namespace of a ``soap/lookup`` step are fixed text: the
        reviewers see which operation runs, and the provider checks it against
        the reading operations of the connection."""
        for ref in self.steps:
            if not ref.type.startswith(_SOAP_LOOKUP):
                continue
            node = ref.step.get("input")
            if not isinstance(node, dict):
                continue
            for key in ("operation", "namespace"):
                pointer = f"{ref.pointer}/input/{key}"
                value = node.get(key)
                if isinstance(value, str) and self._interpolated(value):
                    self.add(
                        "FLOW-SOAP-OPERATION-DYNAMIC",
                        pointer,
                        "operation and namespace of a soap lookup are fixed text",
                    )

    @staticmethod
    def _interpolated(text: str) -> bool:
        try:
            return any(segment.expr is not None for segment in parse(text))
        except InterpolationError:
            return True

    # -- AR-12 -------------------------------------------------------------------------
    def hosts_and_secrets(self) -> None:
        names = {
            f"{ref.pointer}/input/{key}"
            for ref in self.steps
            if ref.type.startswith(_SOAP_PROVIDER)
            for key in _SOAP_NAME_INPUTS
        }
        statements = {
            f"{ref.pointer}/input/statement"
            for ref in self.steps
            if ref.type.startswith(_SQL_PROVIDER)
        }
        for pointer, text in self._strings(self.data, ""):
            try:
                literal = "".join(s.text or "" for s in parse(text))
            except InterpolationError:
                continue
            key = pointer.rsplit("/", 1)[-1]
            hosts = _MAIL_ADDRESS.sub(" ", literal)
            if _SECRET_KEY.match(key) and literal.strip() and literal == text:
                self.add("FLOW-DEF-SECRET", pointer, "a secret value must come from a connection")
            elif any(p.search(literal) for p in _SECRET_PATTERNS):
                self.add("FLOW-DEF-SECRET", pointer, "the text looks like a secret")
            elif pointer in names:
                continue
            elif any(
                p.search(hosts)
                for p in (_SQL_HOST_PATTERNS if pointer in statements else _HOST_PATTERNS)
            ):
                self.add("FLOW-DEF-HOST", pointer, "host names and addresses belong to connections")

    # -- AR-06 with ADR 0011 -----------------------------------------------------------
    def identity(self) -> None:
        spec = self.data.get("spec")
        run_as = spec.get("run_as") if isinstance(spec, dict) else None
        if not isinstance(run_as, dict):
            return
        mode = run_as.get("mode")
        if mode == "approver":
            self.add("FLOW-IDENTITY-MODE-UNAVAILABLE", "/spec/run_as/mode", _NO_APPROVER)
        elif mode == "owner" and not self.settings.delegated_person_runs:
            # The owner's runs need the delegation of persons (ADR 0137, ADR 0214).
            self.add(
                "FLOW-IDENTITY-MODE-UNAVAILABLE",
                "/spec/run_as/mode",
                "run identity 'owner' needs the delegation of persons (ADR 0214)",
            )
        if mode == "service" and not run_as.get("identity"):
            self.add(
                "FLOW-IDENTITY-SERVICE-IDENTITY", "/spec/run_as", "mode 'service' needs an identity"
            )
        account = run_as.get("identity")
        if isinstance(account, str) and account and not _SERVICE_ACCOUNT.match(account):
            self.add(
                "FLOW-IDENTITY-SERVICE-NAME",
                "/spec/run_as/identity",
                "a service account of Flow is named svc-flow-<purpose> (D-06)",
            )
        self._self_starting((mode == "service" and bool(account)) or mode == "owner")
        if mode == "caller":
            self._caller(run_as)
        elif mode == "owner":
            self._as_owner()
        else:
            self._person_webhook()
        for ref in self.steps:
            block_as = ref.step.get("as")
            if _base(ref.type) == "block" and block_as is not None and block_as != "service":
                self.add(
                    "FLOW-IDENTITY-MODE-UNAVAILABLE",
                    f"{ref.pointer}/as",
                    _NO_APPROVER
                    if block_as == "approver"
                    else f"a block as {block_as!r} is not offered in this release (ADR 0011)",
                )

    def _self_starting(self, has_account: bool) -> None:
        """A schedule or an event starts the run without a person; it runs
        under a declared service account or not at all (FL-14, FLO-28-A2/A3)."""
        if has_account:
            return
        for trigger, pointer in self.triggers:
            name = trigger.get("type")
            if not isinstance(name, str) or not _PROVIDER_TYPE.match(name):
                continue
            if name.startswith("schedule/"):
                self.add("FLOW-SCHEDULE-NO-SA", pointer, SCHEDULE_NO_SA_TEXT)
            elif not name.startswith("webhook/"):
                self.add("FLOW-EVENT-NO-SA", pointer, EVENT_NO_SA_TEXT)

    def _person_webhook(self) -> None:
        """A person's token never starts a run that acts as a service
        account: no fallback from a person to an account (FLO-28-A4)."""
        for trigger, pointer in self.triggers:
            if trigger.get("type") == PERSON_WEBHOOK:
                self.add(
                    "FLOW-IDENTITY-WEBHOOK-PERSON",
                    pointer,
                    "a webhook called with a person's token runs as that person: run_as 'caller'",
                )

    def _caller(self, run_as: dict[str, Any]) -> None:
        """A 'caller' section, optionally followed by declared 'service'
        (AR-06, ADR 0055, ADR 0092)."""
        top = self.data["spec"].get("steps") if isinstance(self.data.get("spec"), dict) else None
        top = top if isinstance(top, list) else []
        served = False
        for index, step in enumerate(top):
            if is_service_block(step):
                served = True
            elif served and _base(str(step.get("type", ""))) != "end":
                self.add(
                    "FLOW-IDENTITY-SECTION-ORDER",
                    f"/spec/steps/{index}",
                    "after the 'service' section no step runs as the caller",
                )
        if served and not run_as.get("identity"):
            self.add(
                "FLOW-IDENTITY-SERVICE-IDENTITY",
                "/spec/run_as",
                "a 'service' section needs run_as.identity",
            )
        for ref in self.steps:
            if is_service_block(ref.step) and ref.ancestors:
                self.add(
                    "FLOW-IDENTITY-SECTION-ORDER",
                    ref.pointer,
                    "a 'service' section is a block at the top of the steps",
                )
        if not self.settings.delegated_person_runs:
            self._caller_section_length()
        self._caller_waiting()
        for trigger, pointer in self.triggers:
            name = trigger.get("type")
            # A schedule or an event is refused by _self_starting already.
            if isinstance(name, str) and (name.startswith("webhook/") or name == "workflow@1"):
                self.add(
                    "FLOW-IDENTITY-SERVICE-REQUIRED",
                    pointer,
                    "a run started by a provider or another workflow needs 'service'",
                )

    def _as_owner(self) -> None:
        """The owner's run starts by itself or by the owner and acts as the
        owner under the delegation (ADR 0214): no webhook and no other
        workflow starts it, no section runs as an account."""
        for trigger, pointer in self.triggers:
            name = trigger.get("type")
            if isinstance(name, str) and (
                name == PERSON_WEBHOOK or name.startswith("webhook/") or name == "workflow@1"
            ):
                self.add(
                    "FLOW-IDENTITY-SERVICE-REQUIRED",
                    pointer,
                    "a webhook or another workflow never starts a run as the owner (ADR 0214)",
                )
        for ref in self.steps:
            if is_service_block(ref.step):
                self.add(
                    "FLOW-IDENTITY-SECTION-ORDER",
                    ref.pointer,
                    "a run as the owner has no 'service' section (ADR 0214)",
                )
        self._caller_waiting()

    def _caller_section_length(self) -> None:
        """Without the delegation the person's token carries one section of
        at most 600 s (P-05, ADR 0055)."""
        person = [
            ref
            for ref in self.steps
            if not self._in_service(ref) and _base(ref.type) not in UNPLANNED_KINDS
        ]
        total = sum(_seconds(ref.step.get("timeout")) or DEFAULT_STEP_TIMEOUT_S for ref in person)
        if total > CALLER_SECTION_MAX_S:
            self.add(
                "FLOW-IDENTITY-SECTION-TOO-LONG",
                "/spec/run_as",
                f"the step timeouts of the 'caller' section add up to {total:g} s;"
                f" at most {CALLER_SECTION_MAX_S} s (P-05)",
            )
        elif total > CALLER_SECTION_HINT_S:
            self.warn(
                "FLOW-IDENTITY-SECTION-LONG",
                "/spec/run_as",
                f"the step timeouts of the 'caller' section add up to {total:g} s; a section"
                f" above {CALLER_SECTION_HINT_S} s can end in needs_reauth when the"
                " person's token is not fresh (T-74)",
            )

    def _caller_waiting(self) -> None:
        for ref in self.steps:
            kind = _base(ref.type)
            if kind in ("batch", "subflow"):
                # Their runs inherit the run mode and would need the person's token.
                self.add(
                    "FLOW-IDENTITY-CALLER-WAITING",
                    ref.pointer,
                    f"a run started with a person's token cannot hold a {kind!r} step;"
                    " use a 'service' run",
                )
            elif (
                kind in WAITING_TYPES
                and not self._in_service(ref)
                and not self.settings.delegated_person_runs
            ):
                # With the delegation the step after the wait redeems it
                # again and runs under the same person (ADR 0137, decision 3).
                self.add(
                    "FLOW-IDENTITY-CALLER-WAITING",
                    ref.pointer,
                    "the 'caller' section cannot wait; put the step in a block 'as: service'",
                )

    @staticmethod
    def _in_service(ref: StepRef) -> bool:
        root = ref.ancestors[0].step if ref.ancestors else ref.step
        return is_service_block(root)

    # -- knowledge lookup (ADR 0072) ----------------------------------------------------
    def _caller_section(self, ref: StepRef) -> bool:
        spec = self.data.get("spec")
        run_as = spec.get("run_as") if isinstance(spec, dict) else None
        mode = run_as.get("mode") if isinstance(run_as, dict) else None
        blocks = [a.step.get("as") for a in ref.ancestors if _base(a.type) == "block"]
        return mode == "caller" and all(b in (None, "caller") for b in blocks)

    def knowledge(self) -> None:
        for ref in self.steps:
            if _base(ref.type) != "mcp":
                continue
            server, tool = ref.step.get("server"), ref.step.get("tool")
            dynamic = any(isinstance(v, str) and "${" in v for v in (server, tool))
            allow = ref.step.get("allow")
            if dynamic and not isinstance(allow, list):
                self.add(
                    "FLOW-MCP-UNPINNED",
                    ref.pointer,
                    "a step whose server or tool is an expression needs 'allow' with the"
                    " sources fixed at release",
                )
            for index, entry in enumerate(allow if isinstance(allow, list) else []):
                if not (isinstance(entry, str) and _PINNED.match(entry)):
                    self.add(
                        "FLOW-MCP-UNPINNED",
                        f"{ref.pointer}/allow/{index}",
                        "a pinned source is '<server>/<tool>' without expressions",
                    )
            if dynamic and isinstance(allow, list):
                # Each pinned source is a target the step may reach (ADR 0075).
                for index, entry in enumerate(allow):
                    pinned_server, _, pinned_tool = str(entry).partition("/")
                    at = f"{ref.pointer}/allow/{index}"
                    self._map_target(ref, pinned_server, pinned_tool, at, at)
            else:
                self._map_target(ref, server, tool, ref.pointer, f"{ref.pointer}/tool")

    def _map_target(
        self, ref: StepRef, server: object, tool: object, pointer: str, tool_pointer: str
    ) -> None:
        if not isinstance(server, str) or provider_name(server) not in self._map_names:
            return
        if not self.settings.knowledge_service_principals and not self._caller_section(ref):
            self.add(
                "FLOW-KNOWLEDGE-NEEDS-PERSON",
                pointer,
                "the knowledge map answers a person only, never a service account; look it"
                " up in a 'caller' section",
            )
        if tool in _MAP_FEEDBACK:
            self.add(
                "FLOW-KNOWLEDGE-NO-FEEDBACK",
                tool_pointer,
                "a run does not report outcomes to the knowledge map",
            )

    @property
    def _map_names(self) -> frozenset[str]:
        return frozenset(provider_name(s) for s in self.settings.knowledge_servers)

    # -- AR-49 -------------------------------------------------------------------------
    def synchronous_timeouts(self) -> None:
        limit = self.settings.sync_timeout_limit_s
        for ref in self.steps:
            synchronous = _base(ref.type) in _SYNC_TYPES or bool(_PROVIDER_TYPE.match(ref.type))
            seconds = _seconds(ref.step.get("timeout"))
            if synchronous and seconds is not None and seconds > limit:
                self.add(
                    "FLOW-STEP-SYNC-TIMEOUT",
                    f"{ref.pointer}/timeout",
                    f"a synchronous step may run at most {limit} s; make it asynchronous",
                )

    # -- FA-33 --------------------------------------------------------------------------
    def batches(self) -> None:
        """A batch body runs per row in runs of its own (ADR 0078): no batch
        inside it, and no ``end`` that would end the run of a whole chunk."""
        for ref in self.steps:
            inside = [a for a in ref.ancestors if _base(a.type) == "batch"]
            if not inside:
                continue
            if _base(ref.type) == "batch":
                self.add("FLOW-BATCH-NESTED", ref.pointer, "a batch cannot run inside a batch")
            elif _base(ref.type) == "end":
                self.add(
                    "FLOW-BATCH-END",
                    ref.pointer,
                    "end inside a batch would end a whole chunk; let the row fail instead",
                )

    # -- conditions and lists ----------------------------------------------------------
    def whole_expressions(self) -> None:
        """A condition (``when``, ``until`` of ``repeat@1``) holds only when its
        expression gives ``true``, and a loop runs over the list its expression
        gives (``items``). Text around or instead of ``${…}`` makes a string:
        the condition is never true, the loop has nothing to run over. A fixed
        ``until`` of ``wait@1`` is a point in time with its zone."""
        fields: list[tuple[dict[str, Any], str, tuple[str, ...]]] = [
            (t, p, ("when",)) for t, p in self.triggers
        ]
        for ref in self.steps:
            kind = _base(ref.type)
            names = ["when"]
            if kind == "repeat":
                names.append("until")
            elif kind in _LOOP_TYPES:
                names.append("items")
            elif kind == "wait":
                self._wait_until(ref)
            fields.append((ref.step, ref.pointer, tuple(names)))
            if kind == "switch" and isinstance(ref.step.get("cases"), list):
                fields += [
                    (case, f"{ref.pointer}/cases/{i}", ("when",))
                    for i, case in enumerate(ref.step["cases"])
                    if isinstance(case, dict)
                ]
        for node, pointer, keys in fields:
            for name in keys:
                text = node.get(name)
                if isinstance(text, str) and not self._whole(text):
                    self.add(
                        "FLOW-EXPR-NOT-EXPRESSION",
                        f"{pointer}/{name}",
                        f"{name} is one expression ${{…}} and nothing else",
                    )

    def _wait_until(self, ref: StepRef) -> None:
        text = ref.step.get("until")
        if not isinstance(text, str) or self._interpolated(text):
            return
        try:
            at = dt.datetime.fromisoformat(text)
        except ValueError:
            at = None
        if at is None or at.tzinfo is None:
            self.add(
                "FLOW-WAIT-UNTIL-TIME",
                f"{ref.pointer}/until",
                "until is a point in time with its zone, such as 2027-01-04T08:00:00+01:00",
            )

    @staticmethod
    def _whole(text: str) -> bool:
        try:
            segments = parse(text)
        except InterpolationError:
            return True  # reported by expressions_and_references
        return len(segments) == 1 and segments[0].expr is not None

    # -- FA-07, AR-67 ------------------------------------------------------------------
    def decisions(self) -> None:
        """Somebody can decide every review, and an escalation that rejects
        delivers one of the step's outcomes (ADR 0094)."""
        for ref in self.steps:
            kind = _base(ref.type)
            reviews = kind == "validate" and ref.step.get("on_reject") == "approval"
            if reviews and not isinstance(ref.step.get("review"), dict):
                self.add(
                    "FLOW-VALIDATE-REVIEW-MISSING",
                    f"{ref.pointer}/on_reject",
                    "on_reject: approval needs review.assignees: who decides a rejected value",
                )
            if kind != "approval":
                continue
            outcomes = ref.step.get("outcomes")
            stages = ref.step.get("escalation")
            if not isinstance(outcomes, list) or not isinstance(stages, list):
                continue
            for i, stage in enumerate(stages):
                rejects = isinstance(stage, dict) and stage.get("then") == "reject"
                if rejects and not set(outcomes) & set(REJECT_OUTCOMES):
                    self.add(
                        "FLOW-APPROVAL-REJECT-OUTCOME",
                        f"{ref.pointer}/escalation/{i}/then",
                        "then: reject needs the outcome reject or rejected in outcomes",
                    )

    # -- FA-35 --------------------------------------------------------------------------
    def signals(self) -> None:
        """A trigger that signals feeds a ``wait_signal`` of this workflow and
        comes from a provider (ADR 0095)."""
        waits: set[str] = set()
        for ref in self.steps:
            if _base(ref.type) != "wait_signal":
                continue
            # One signal, or a choice of several (ADR 0116).
            several = ref.step.get("signals")
            names = several if isinstance(several, list) else [ref.step.get("signal")]
            waits.update(str(name) for name in names)
        for trigger, pointer in self.triggers:
            signal = trigger.get("signal")
            if not isinstance(signal, dict):
                continue
            if not _PROVIDER_TYPE.match(str(trigger.get("type", ""))):
                self.add(
                    "FLOW-SIGNAL-TRIGGER-TYPE",
                    f"{pointer}/signal",
                    "only a provider trigger can signal; use the signals API for the others",
                )
            if str(signal.get("name")) not in waits:
                self.add(
                    "FLOW-SIGNAL-UNKNOWN",
                    f"{pointer}/signal/name",
                    f"no wait_signal step of this workflow waits for {signal.get('name')!r}",
                )

    # -- ADR 0121 -----------------------------------------------------------------------
    def answers(self) -> None:
        """Only a webhook trigger answers its caller; an ``answer`` step needs
        a trigger that waits for it, and the run's data class must fit the
        audience the trigger declares for its answer."""
        audiences: list[str] = []
        for trigger, pointer in self.triggers:
            answer = trigger.get("answer")
            if not isinstance(answer, dict):
                continue
            if trigger.get("type") != ANSWER_TRIGGER_TYPE:
                self.add(
                    "FLOW-ANSWER-TRIGGER-TYPE",
                    f"{pointer}/answer",
                    f"only a {ANSWER_TRIGGER_TYPE} trigger answers its caller",
                )
            fallback = answer.get("fallback")
            if isinstance(fallback, dict) and "body" in fallback:
                size = len(json.dumps(fallback["body"], ensure_ascii=False).encode("utf-8"))
                if size > ANSWER_BODY_MAX_BYTES:
                    self.add(
                        "FLOW-ANSWER-TOO-LARGE",
                        f"{pointer}/answer/fallback/body",
                        f"an answer has at most {ANSWER_BODY_MAX_BYTES} bytes",
                    )
            if answer.get("mode") == "step":
                audiences.append(str(answer.get("data_class", "public")))
        steps = [ref for ref in self.steps if _base(ref.type) == "answer"]
        if not steps:
            return
        if not audiences:
            for ref in steps:
                self.add(
                    "FLOW-ANSWER-NO-WAITING-TRIGGER",
                    ref.pointer,
                    "no trigger waits for this answer; declare answer: {mode: step}",
                )
            return
        spec = self.data.get("spec")
        own = spec.get("data_class") if isinstance(spec, dict) else None
        if own not in DATA_CLASSES:
            return
        # The least audience counts: every waiting caller may get the answer.
        least = min((ANSWER_CLASSES.index(a) for a in audiences if a in ANSWER_CLASSES), default=0)
        if DATA_CLASSES.index(own) > least:
            self.add(
                "FLOW-ANSWER-CLASS-TOO-HIGH",
                "/spec/data_class",
                f"the answer goes to callers of class {ANSWER_CLASSES[least]};"
                f" a run of class {own} may not answer them",
            )

    # -- PLT-60, FL-32: the answer of a model is data, never a target -------------------
    def model_output(self) -> list[dict[str, Any]]:
        """Targets never come from a model answer; values and conditions that
        do make their step model-dependent (ADR 0159, FLO-45-A9).

        A value derives from a model answer when its expression reads the
        output of an ``llm`` step, of a ``set``, ``transform``, ``data`` or ``validate``
        step that read one, ``item`` of a loop over such a value, or a
        ``state.get`` or ``artifact.get`` of what such a value wrote.

        The output of a ``subflow`` step counts as a model answer: it is the
        output of another definition, pinned by digest but not read here, that
        may return the answer of a model step of its own."""
        derived = {ref.id: {ref.id} for ref in self.steps if _base(ref.type) in _ANSWER_TYPES}
        if not derived:
            return []
        reads = self._model_reads(derived)
        dependent: dict[str, tuple[StepRef, set[str]]] = {}
        for info, owner, models in reads:
            if self._target_field(owner, info.path):
                self.add(
                    "FLOW-MODEL-SELECTS-TARGET",
                    info.path,
                    "a target never comes from the answer of a model step; name it in the"
                    " definition",
                )
            elif _base(owner.type) not in _DERIVING_TYPES | _ANSWER_TYPES:
                ref, seen = dependent.setdefault(owner.pointer, (owner, set()))
                seen.update(models)
        out = []
        for pointer, (ref, models) in sorted(dependent.items(), key=lambda i: i[1][0].order):
            self.warn(
                "FLOW-MODEL-DEPENDENT",
                pointer,
                f"step {ref.id!r} depends on the answer of {', '.join(sorted(models))}",
            )
            out.append({"step": ref.id, "path": pointer, "models": sorted(models)})
        return out

    def _model_reads(
        self, derived: dict[str, set[str]]
    ) -> list[tuple[ExpressionInfo, StepRef, set[str]]]:
        """Every expression that reads a model answer, with the model steps it
        reads; ``derived`` grows to its fixed point on the way."""
        loops: dict[str, set[str]] = {}
        # What a model answer wrote into the definition's own storage: per
        # state scope (any key, conservatively) and into any artifact.
        stored: dict[str, set[str]] = {}
        reads: list[tuple[ExpressionInfo, StepRef, set[str]]] = []
        changed = True
        while changed:
            changed = False
            reads.clear()
            for ref in self.steps:
                changed |= _grow(derived, ref.id, self._stored_read(ref, stored))
            for info in self.expressions:
                owner = self._owner(info.path)
                if owner is None:
                    continue
                models = self._models_read(info.reads, owner, derived, loops)
                if not models:
                    continue
                reads.append((info, owner, models))
                kind = _base(owner.type)
                if kind in _DERIVING_TYPES:
                    changed |= _grow(derived, owner.id, models)
                if kind in _LOOP_TYPES and info.path == f"{owner.pointer}/items":
                    changed |= _grow(loops, owner.pointer, models)
                store = self._store_written(owner, info.path)
                if store is not None:
                    changed |= _grow(stored, store, models)
        return reads

    @staticmethod
    def _models_read(
        reads: frozenset[str],
        owner: StepRef,
        derived: dict[str, set[str]],
        loops: dict[str, set[str]],
    ) -> set[str]:
        """The model steps whose answers the expression reads.

        A read of ``steps`` or ``previous`` without a step name (a dynamic
        index such as ``steps[trigger.data.which]`` or the whole map) may
        reach any step, so it reads every model answer known so far."""
        models: set[str] = set()
        for path in reads:
            parts = path.split(".")
            root = parts[0].split("[")[0]
            if root in ("steps", "previous") and len(parts) > 1 and parts[0] == root:
                models |= derived.get(parts[1].split("[")[0], set())
            elif root in ("steps", "previous"):
                for found in derived.values():
                    models |= found
            elif root == "item":
                loop = next(
                    (a for a in reversed(owner.ancestors) if _base(a.type) in _LOOP_TYPES), None
                )
                if loop is not None:
                    models |= loops.get(loop.pointer, set())
        return models

    @staticmethod
    def _store_written(owner: StepRef, pointer: str) -> str | None:
        """The store a value of ``owner`` at ``pointer`` is written into."""
        kind = _base(owner.type)
        if kind == "state.set" and (
            pointer == f"{owner.pointer}/value" or pointer.startswith(f"{owner.pointer}/value/")
        ):
            return f"state:{owner.step.get('scope', '')}"
        if kind == "artifact.put" and pointer == f"{owner.pointer}/content":
            return "artifact"
        return None

    @staticmethod
    def _stored_read(ref: StepRef, stored: dict[str, set[str]]) -> set[str]:
        """The model answers a ``state.get`` or ``artifact.get`` reads back."""
        kind = _base(ref.type)
        if kind == "state.get":
            return stored.get(f"state:{ref.step.get('scope', '')}", set())
        if kind == "artifact.get":
            return stored.get("artifact", set())
        return set()

    @staticmethod
    def _target_field(owner: StepRef, pointer: str) -> bool:
        kind = _base(owner.type)
        fields = _TARGET_FIELDS.get(kind, ())
        fields += tuple(f"input/{name}" for name in PROVIDER_TARGETS.get(kind, ()))
        return any(
            pointer == f"{owner.pointer}/{name}" or pointer.startswith(f"{owner.pointer}/{name}/")
            for name in fields
        )

    def duplicates(self) -> None:
        seen: set[str] = set()
        for ref in self.steps:
            if ref.id in seen:
                self.add(
                    "FLOW-DEF-DUPLICATE-ID",
                    f"{ref.pointer}/id",
                    f"step id {ref.id!r} is used twice",
                )
            seen.add(ref.id)
        seen.clear()
        for trigger, pointer in self.triggers:
            tid = str(trigger.get("id", ""))
            if tid in seen:
                self.add(
                    "FLOW-DEF-DUPLICATE-ID", f"{pointer}/id", f"trigger id {tid!r} is used twice"
                )
            seen.add(tid)


def validate_text(text: str, settings: ValidatorSettings | None = None) -> ValidationReport:
    try:
        doc = load(text)
    except DefinitionError as exc:
        return ValidationReport(issues=[exc.issue])
    checker = _Checker(doc, settings or ValidatorSettings())
    unknown = checker.type_names()
    checker.schema(unknown)
    checker.duplicates()
    checker.expressions_and_references()
    model_dependent = checker.model_output()
    checker.sql_statements()
    checker.soap_lookups()
    checker.hosts_and_secrets()
    checker.identity()
    checker.knowledge()
    checker.synchronous_timeouts()
    checker.batches()
    checker.whole_expressions()
    checker.decisions()
    checker.signals()
    checker.answers()
    checker.conversation()
    checker.settings_block()
    checker.compliance()
    return ValidationReport(
        issues=checker.issues,
        warnings=checker.warnings,
        expressions=checker.expressions,
        definition_digest=definition_digest(doc.data),
        behaviour_digest=behaviour_digest(doc.data),
        sections=sections(doc.data) if not checker.issues else [],
        model_dependent=model_dependent,
    )


def _per_element(owner: StepRef, pointer: str) -> bool:
    """Whether ``pointer`` is an expression a ``data`` step evaluates per
    element (ADR 0186): any field of an operation but ``with``."""
    if _base(owner.type) != "data" or not pointer.startswith(f"{owner.pointer}/ops/"):
        return False
    parts = pointer[len(owner.pointer) + len("/ops/") :].split("/")
    return len(parts) >= 2 and (len(parts) < 3 or parts[2] != "with")  # noqa: PLR2004
