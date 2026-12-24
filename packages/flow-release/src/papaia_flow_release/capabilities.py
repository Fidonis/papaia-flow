"""Capability list of a definition (AR-12, R5, SE-58) and the uses the lock
file is built from.

Notation:

* ``tool:<provider>/<capability>:<effect>`` for provider triggers and actions
  and for MCP tools (the MCP server is the provider, ADR 0025);
* ``connection:<name>:<effect>`` per used connection; ``read`` is listed only
  when the connection is not also used to write or send (part 1.7, X1);
* ``llm:<model>`` and ``llm:<model>:data`` when the call receives run data;
* ``state:<scope>``;
* ``workflow:<name>:on_failure`` for the failure handler of the workflow
  (ADR 0116);
* ``notify:urgent`` when a ``notify`` step sends with urgency ``urgent``,
  which passes the quiet hours of a person (ADR 0119);
* ``emit:<type>`` per event type an ``emit`` step sends to other workflows
  (ADR 0119);
* ``webhook:answer`` when an ``answer`` step gives data of the run back to
  the caller of a webhook (ADR 0121);
* ``conversation:start`` when a person may start the workflow from a
  conversation with the assistant, and ``conversation:reply`` when such a
  run sends its reply into the conversation (ADR 0150).

Built-in steps without an external effect (``notify``, ``artifact.*``,
control steps) carry no capability of their own.
"""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass, field
from typing import Any

from papaia_flow_definition import conversation
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.mcp import capability_type
from papaia_flow_definition.schema import ANSWER_CLASSES, DATA_CLASSES, MODEL_TYPES
from papaia_flow_definition.sections import is_service_block
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import ValidatorSettings, validate_text
from papaia_flow_definition.walk import iter_steps, iter_triggers
from papaia_flow_release.environment import SERVES, ConnectionBinding, Environment
from papaia_flow_release.errors import ReleaseIssue
from papaia_flow_release.evaluation import dynamic_prompt, prompt_digest, tests_digest
from papaia_flow_release.registry import CapabilityDescriptor, Registry, split_type
from papaia_flow_release.routes import CLASS, FORBIDDEN

# How deep the check of an answer follows subflows into their own sources.
SUBFLOW_SOURCE_DEPTH = 5
_ENV_ONLY = re.compile(r"^\$\{\s*env\.([A-Za-z_][A-Za-z0-9_]*)\s*\}$")


@dataclass
class Uses:
    """Everything a definition uses that the environment or registry resolves."""

    capabilities: dict[str, tuple[CapabilityDescriptor, list[str]]] = field(default_factory=dict)
    connections: dict[str, tuple[ConnectionBinding, set[str], list[str]]] = field(
        default_factory=dict
    )
    subflows: dict[str, str] = field(default_factory=dict)
    forms: dict[str, dict[str, Any]] = field(default_factory=dict)
    governed: dict[str, tuple[Any, list[str]]] = field(default_factory=dict)
    # Every other variable the definition reads, pinned per deployment (spec change 32).
    values: dict[str, tuple[Any, list[str]]] = field(default_factory=dict)
    models: dict[str, tuple[str, bool]] = field(default_factory=dict)
    # Pins of each ``llm`` step for the release gate (ADR 0083).
    llm: dict[str, dict[str, Any]] = field(default_factory=dict)
    states: set[str] = field(default_factory=set)


@dataclass
class Analysis:
    data: dict[str, Any] | None
    definition_digest: str
    uses: Uses
    issues: list[ReleaseIssue]

    @property
    def capabilities(self) -> list[str]:
        if self.issues:
            return []
        out: set[str] = set()
        for descriptor, _ in self.uses.capabilities.values():
            out.add(f"tool:{descriptor.provider}/{descriptor.name}:{descriptor.effect}")
        for name, (_, effects, _) in self.uses.connections.items():
            shown = effects - {"read"} if effects - {"read"} else effects
            out.update(f"connection:{name}:{effect}" for effect in shown)
        for model, with_data in self.uses.models.values():
            out.add(f"llm:{model}:data" if with_data else f"llm:{model}")
        out.update(f"state:{scope}" for scope in self.uses.states)
        spec = (self.data or {}).get("spec")
        handler = spec.get("on_failure") if isinstance(spec, dict) else None
        if isinstance(handler, dict) and handler.get("workflow"):
            # The workflow started when a run fails (ADR 0116).
            out.add(f"workflow:{handler['workflow']}:on_failure")
        if any(
            ref.step.get("type") == "notify@1" and ref.step.get("urgency") == "urgent"
            for ref in iter_steps(self.data or {})
        ):
            # An urgent message passes the quiet hours of a person (ADR 0119).
            out.add("notify:urgent")
        if conversation.startable(self.data or {}):
            # Offered to the assistant; the reply leaves with data of the run (ADR 0150).
            out.add("conversation:start")
            if conversation.reply(self.data or {}) is not None:
                out.add("conversation:reply")
        for ref in iter_steps(self.data or {}):
            if ref.step.get("type") == "emit@1" and isinstance(ref.step.get("event_type"), str):
                # Other workflows may start on the event (ADR 0119).
                out.add(f"emit:{ref.step['event_type']}")
            if ref.step.get("type") == "answer@1":
                # Data of the run goes back to the caller of a webhook (ADR 0121).
                out.add("webhook:answer")
        return sorted(out)


@dataclass(frozen=True)
class CapabilityResult:
    capabilities: list[str]
    issues: list[ReleaseIssue]


def _append(target: list[str], value: str) -> None:
    if value not in target:
        target.append(value)


# The plain text of FLO-18-A3: the refusal names the alternative.
NO_EXCHANGE_TEXT = (
    "Der Anmeldedienst dieser Installation tauscht keine Token (RFC 8693). Ein Schritt als"
    " Person gegen ein OIDC-Ziel ist deshalb nicht möglich; stattdessen eine Verbindung"
    " oder ein Dienstkonto verwenden"
)


def _person_steps(data: dict[str, Any]) -> frozenset[str]:
    """Pointers of the steps of the 'caller' section; empty for a service run."""
    spec = data.get("spec")
    run_as = spec.get("run_as") if isinstance(spec, dict) else None
    if not isinstance(run_as, dict) or run_as.get("mode") != "caller":
        return frozenset()
    return frozenset(
        ref.pointer
        for ref in iter_steps(data)
        if not is_service_block(ref.ancestors[0].step if ref.ancestors else ref.step)
    )


class _Analyser:
    def __init__(self, data: dict[str, Any], registry: Registry, env: Environment) -> None:
        self.data = data
        self.registry = registry
        self.env = env
        self.person_steps = _person_steps(data) if env.person_token_closed else frozenset()
        self.uses = Uses()
        self.issues: list[ReleaseIssue] = []
        self.owners = [ref.pointer for ref in iter_steps(data)] + [
            pointer for _, pointer in iter_triggers(data)
        ]
        # Actions the run takes data from: pointer, descriptor, connection.
        self.sources: list[tuple[str, CapabilityDescriptor, str | None]] = []
        # ``state.get`` steps: pointer, scope.
        self.state_reads: list[tuple[str, str]] = []
        # ``artifact.get`` steps: bound to the run (ADR 0125), of its class.
        self.artifact_reads: list[str] = []

    def issue(self, code: str, path: str, message: str) -> None:
        self.issues.append(ReleaseIssue(code, path, message))

    def owner(self, path: str) -> str:
        best = ""
        for pointer in self.owners:
            if (path == pointer or path.startswith(pointer + "/")) and len(pointer) > len(best):
                best = pointer
        return best or path

    def provider(self, node: dict[str, Any], pointer: str, kind: str, type_name: str) -> None:
        descriptor = self.registry.get(type_name)
        if descriptor is None:
            self.issue(
                "FLOW-REL-UNKNOWN-CAPABILITY", f"{pointer}/type", f"{type_name} is not registered"
            )
            return
        if descriptor.kind != kind:
            self.issue(
                "FLOW-REL-KIND-MISMATCH",
                f"{pointer}/type",
                f"{type_name} is a {descriptor.kind}, used as {kind}",
            )
            return
        if not self.link_admits(descriptor, pointer, type_name):
            return
        if (
            kind == "action"
            and descriptor.provider in self.env.person_token_closed
            and self.owner(pointer) in self.person_steps
        ):
            # Refused here, so no deployment exists that could run the step
            # under another identity.
            self.issue("FLOW-IDENTITY-NO-TOKEN-EXCHANGE", self.owner(pointer), NO_EXCHANGE_TEXT)
            return
        entry = self.uses.capabilities.setdefault(type_name, (descriptor, []))
        _append(entry[1], pointer)
        connection = node.get("connection")
        if kind == "action":
            self.sources.append(
                (pointer, descriptor, connection if isinstance(connection, str) else None)
            )
        if isinstance(connection, str):
            self.connection(connection, descriptor.effect, pointer, type_name)

    def link_admits(self, descriptor: CapabilityDescriptor, pointer: str, type_name: str) -> bool:
        """ADR 0115: an action of a link with a shared key never runs under
        the rights of a person, and never for a definition above the data
        class the add-on declared for it."""
        if descriptor.identity == "service" and self.mode(pointer) != "service":
            self.issue(
                "FLOW-REL-LINK-IDENTITY",
                f"{pointer}/type",
                f"{type_name} acts with a shared key; the step runs with a person's rights",
            )
            return False
        limit = descriptor.data_class_max
        data_class = str(self.data.get("spec", {}).get("data_class", ""))
        if (
            limit in DATA_CLASSES
            and data_class in DATA_CLASSES
            and DATA_CLASSES.index(data_class) > DATA_CLASSES.index(limit)
        ):
            self.issue(
                "FLOW-REL-LINK-DATA-CLASS",
                f"{pointer}/type",
                f"{type_name} accepts data up to class {limit}; the definition is {data_class}",
            )
            return False
        return True

    def answer_sources(self) -> None:
        """ADR 0121, amendments: a workflow whose run answers the caller of
        a webhook takes data only from sources at or below the least
        audience of its waiting triggers. The class the author gave the
        workflow is not enough; a connection names its own class, an action
        of a link the class of its approved declaration, ``state.get`` the
        class of its namespace, a subflow the sources of the child
        (transitively, at most :data:`SUBFLOW_SOURCE_DEPTH` deep); a source
        of no known class is refused; ``artifact.get`` has the class of the
        run (ADR 0125)."""
        audiences = [
            str(trigger["answer"].get("data_class", "public"))
            for trigger, _ in iter_triggers(self.data)
            if isinstance(trigger.get("answer"), dict) and trigger["answer"].get("mode") == "step"
        ]
        if not audiences or not any(
            ref.step.get("type") == "answer@1" for ref in iter_steps(self.data)
        ):
            return
        least = min((ANSWER_CLASSES.index(a) for a in audiences if a in ANSWER_CLASSES), default=0)
        audience = ANSWER_CLASSES[least]
        for path, message in self.source_problems(audience, 0, frozenset()):
            self.issue("FLOW-REL-ANSWER-SOURCE-CLASS", path, message)

    def source_problems(
        self, audience: str, depth: int, seen: frozenset[str]
    ) -> list[tuple[str, str]]:
        """Where this definition takes data above ``audience`` from, as
        (path, reason); ``depth`` and ``seen`` bound the walk into subflows."""

        def above(data_class: str) -> bool:
            return data_class not in DATA_CLASSES or (
                DATA_CLASSES.index(data_class) > DATA_CLASSES.index(audience)
            )

        tail = f"; the answer goes to callers of class {audience}"
        out: list[tuple[str, str]] = []
        for pointer, descriptor, connection in self.sources:
            if connection is not None:
                binding = self.env.connections.get(connection)
                data_class = binding.data_class if binding is not None else ""
                if above(data_class):
                    out.append(
                        (
                            f"{pointer}/connection",
                            f"connection {connection!r} holds data of class"
                            f" {data_class or 'unknown'}{tail}",
                        )
                    )
                    continue
            # A link names its class; any other action is known by its connection.
            linked = connection is None or bool(descriptor.data_class_max)
            if linked and above(descriptor.data_class_max):
                out.append(
                    (
                        f"{pointer}/type",
                        f"{descriptor.provider}/{descriptor.name} gives data of class"
                        f" {descriptor.data_class_max or 'unknown'}{tail}",
                    )
                )
        own = str(self.data.get("spec", {}).get("data_class", ""))
        for pointer, scope in self.state_reads:
            # The workflow's namespace is written by its own runs only and has
            # its class; the folder's is shared by every workflow there and has
            # no class of its own.
            data_class = own if scope == "workflow" else ""
            if above(data_class):
                out.append(
                    (
                        f"{pointer}/scope",
                        f"state of scope {scope} has data of class {data_class or 'unknown'}{tail}",
                    )
                )
        for pointer in self.artifact_reads:
            # flow-control reads only artifacts of the run itself, of its chain
            # or of its own event (ADR 0125): they have the run's class.
            if above(own):
                out.append(
                    (f"{pointer}/ref", f"an artifact of the run has data of class {own}{tail}")
                )
        for pointer, digest in sorted(self.uses.subflows.items()):
            reason = self.child_problem(digest, audience, depth, seen)
            if reason:
                out.append((pointer, f"subflow {digest[:19]}: {reason}{tail}"))
        return out

    def child_problem(self, digest: str, audience: str, depth: int, seen: frozenset[str]) -> str:
        """Why the child ``digest`` gives data above ``audience`` ("" when
        it does not). A child Flow does not know, a cycle, or a chain
        deeper than the bound is refused."""
        if digest in seen or depth >= SUBFLOW_SOURCE_DEPTH:
            return f"a cycle or more than {SUBFLOW_SOURCE_DEPTH} levels of subflows"
        text = self.env.definitions.get(digest)
        if text is None:
            return "its definition is not known to the release"
        try:
            data = load(text).data
        except DefinitionError:
            return "its definition cannot be read"
        own = str(data.get("spec", {}).get("data_class", ""))
        if own not in DATA_CLASSES or DATA_CLASSES.index(own) > DATA_CLASSES.index(audience):
            return f"the child is of class {own or 'unknown'}"
        child = _Analyser(data, self.registry, self.env)
        for ref in iter_steps(data):
            child.step(ref.step, ref.pointer, {})
        if child.issues:
            # A step that does not resolve here is no source anybody checked.
            return f"the child does not resolve here ({child.issues[0].code})"
        problems = child.source_problems(audience, depth + 1, seen | {digest})
        return "; ".join(f"step {path}: {message.split(';')[0]}" for path, message in problems)

    def mode(self, pointer: str) -> str:
        """Identity mode of the step at ``pointer``: the mode of the
        definition, or ``service`` inside a service block of a caller run."""
        spec = self.data.get("spec", {})
        mode = str((spec.get("run_as") or {}).get("mode", ""))
        parts = pointer.split("/")
        # /spec/steps/<n>/...: deeper than the top-level step itself.
        if mode == "caller" and len(parts) > 4 and parts[1:3] == ["spec", "steps"]:  # noqa: PLR2004
            with contextlib.suppress(ValueError, IndexError):
                if is_service_block(spec["steps"][int(parts[3])]):
                    return "service"
        return mode

    def connection(self, name: str, effect: str, pointer: str, type_name: str = "") -> None:
        binding = self.env.connections.get(name)
        if binding is None:
            self.issue(
                "FLOW-REL-UNKNOWN-CONNECTION",
                f"{pointer}/connection",
                f"connection {name!r} is not bound in environment {self.env.name!r}",
            )
            return
        provider = type_name.split("/", 1)[0] if "/" in type_name else ""
        if binding.provider and provider and provider != binding.provider:
            # SE-58, SE-93: the connection and its secret belong to one provider.
            self.issue(
                "FLOW-REL-CONNECTION-PROVIDER",
                f"{pointer}/connection",
                f"connection {name!r} is bound to another provider",
            )
            return
        if binding.effect and effect not in SERVES.get(binding.effect, frozenset()):
            self.issue(
                "FLOW-REL-CONNECTION-EFFECT",
                f"{pointer}/connection",
                f"connection {name!r} is a {binding.effect} connection; the step {effect}s",
            )
            return
        entry = self.uses.connections.setdefault(name, (binding, set(), []))
        entry[1].add(effect)
        _append(entry[2], pointer)

    def tools(self, step: dict[str, Any], pointer: str, reads: dict[str, set[str]]) -> None:
        # Every tool of the fixed list is pinned like a step of its own:
        # provider, connection and effect (ADR 0192).
        # The effect a tool declares decides whether a call waits for an
        # approval; it must not be milder than the one its provider registered.
        for index, tool in enumerate(step.get("tools") or []):
            fixed = {**(tool.get("with") or {}), "type": tool.get("type")}
            at = f"{pointer}/tools/{index}"
            reads_only = tool.get("effect", "write") == "read"
            registered = self.registered_effect(fixed)
            if reads_only and registered not in (None, "read"):
                self.issue(
                    "FLOW-REL-MODEL-TOOL-EFFECT",
                    f"{at}/effect",
                    f"the tool is declared as reading; its provider registered {registered}",
                )
            if not self.env.model_tools_write and not reads_only:
                self.issue(
                    "FLOW-REL-MODEL-TOOL-WRITES",
                    at,
                    "this installation lets a model call tools that read only",
                )
            self.step(fixed, f"{pointer}/tools/{index}", reads)

    def registered_effect(self, node: dict[str, Any]) -> str | None:
        """The effect the registry knows for the action of ``node``; None
        when it is unknown (the walk of the step reports that)."""
        type_name = str(node.get("type", ""))
        if type_name.split("@", 1)[0] == "mcp":
            type_name = capability_type(str(node.get("server")), str(node.get("tool")))
        descriptor = self.registry.get(type_name)
        return descriptor.effect if descriptor is not None else None

    def step(self, step: dict[str, Any], pointer: str, reads: dict[str, set[str]]) -> None:
        type_name = str(step.get("type", ""))
        base = type_name.split("@", 1)[0]
        if split_type(type_name) is not None:
            self.provider(step, pointer, "action", type_name)
        elif base == "mcp":
            target = (step.get("server"), step.get("tool"))
            allow = step.get("allow")
            if any("${" in str(v) for v in target) and isinstance(allow, list):
                # C7, ADR 0072: a dynamic step reaches only the sources pinned here.
                for index, entry in enumerate(allow):
                    server, _, tool = str(entry).partition("/")
                    self.provider(
                        step, f"{pointer}/allow/{index}", "action", capability_type(server, tool)
                    )
            else:
                # ADR 0075: the registry knows the server under its provider name.
                self.provider(
                    step, pointer, "action", capability_type(str(target[0]), str(target[1]))
                )
        elif base in MODEL_TYPES:
            self.model(step, pointer, reads)
            self.tools(step, pointer, reads)
        elif base == "artifact.get":
            self.artifact_reads.append(pointer)
        elif base in ("state.get", "state.set"):
            self.uses.states.add(str(step.get("scope")))
            if base == "state.get":
                self.state_reads.append((pointer, str(step.get("scope"))))
        elif base == "subflow":
            self.subflow(step, pointer)
        elif base == "approval" and "studio_app" in step and not self.env.studio_apps:
            # FL-24, FLO-37-A6: without Studio no app serves the step; the
            # block is locked instead of a run waiting for ever.
            self.issue(
                "FLOW-REL-STUDIO-NOT-CONFIGURED",
                f"{pointer}/studio_app",
                "Studio is not set up in this installation",
            )

    def model(self, step: dict[str, Any], pointer: str, reads: dict[str, set[str]]) -> None:
        if not self.env.model_gateway:
            self.issue(
                "FLOW-REL-MODEL-NOT-CONFIGURED",
                pointer,
                "no language model is set up in this installation",
            )
            return
        raw = str(step.get("model", ""))
        match = _ENV_ONLY.match(raw)
        if match:
            value = self.env.values.get(match[1])
            if value is None:
                return  # reported as unresolved variable
            model = str(value)
        elif "${" in raw:
            self.issue(
                "FLOW-REL-DYNAMIC-MODEL",
                f"{pointer}/model",
                "the model must be a name or a single environment variable",
            )
            return
        else:
            model = raw
        with_data = any(
            root != "env"
            for path, roots in reads.items()
            if self.owner(path) == pointer and path != f"{pointer}/model"
            for root in roots
        )
        self.uses.models[pointer] = (model, with_data)
        self.llm(step, pointer, model)

    def llm(self, step: dict[str, Any], pointer: str, model: str) -> None:
        """Pins of the release gate (ADR 0083). A route the policy forbids
        for the data class is an issue (FA-06); an unknown route is pinned
        as none and keeps the release from approval."""
        data_class = str(self.data["spec"].get("data_class", ""))
        policy = self.env.model_routes
        route = policy.route(model)
        refusal = policy.refusal_of(route, data_class) if route is not None else ""
        if route is not None and refusal == FORBIDDEN:
            self.issue(
                "FLOW-REL-MODEL-ROUTE-FORBIDDEN",
                f"{pointer}/model",
                f"model {model!r} ({route.location}) is not allowed for class {data_class}",
            )
            return
        if route is not None and refusal == CLASS:
            # FLO-45-A8: refused when the workflow is checked, never at run time.
            self.issue(
                "FLOW-MODEL-CLASS",
                f"{pointer}/model",
                f"model {model!r} may receive data up to class {route.max_class},"
                f" the workflow is class {data_class}",
            )
            return
        tests = step.get("tests")
        self.uses.llm[pointer] = {
            "model": model,
            "route": {**route.to_dict(), "digest": route.digest} if route else None,
            "prompt": prompt_digest(step),
            "dynamic": dynamic_prompt(step),
            "tests": tests_digest(tests) if isinstance(tests, dict) else None,
            "cases": len(tests.get("cases", [])) if isinstance(tests, dict) else 0,
            "min_pass": float(tests.get("min_pass", 1)) if isinstance(tests, dict) else 1.0,
            "max_tokens": step.get("max_tokens"),
            # Named only when set, so the pins of an earlier release stay as
            # they are, and with them its test-set run (ADR 0217).
            **({"company_memory": True} if step.get("company_memory") is True else {}),
        }

    def subflow(self, step: dict[str, Any], pointer: str) -> None:
        digest = step.get("digest")
        if isinstance(digest, str):
            self.uses.subflows[pointer] = digest
            return
        key = (str(step.get("workflow")), str(step.get("channel")))
        resolved = self.env.subflows.get(key)
        if resolved is None:
            self.issue(
                "FLOW-REL-UNRESOLVED-SUBFLOW",
                pointer,
                f"no released version of {key[0]!r} on channel {key[1]!r}",
            )
            return
        self.uses.subflows[pointer] = resolved

    def trigger(self, trigger: dict[str, Any], pointer: str) -> None:
        type_name = str(trigger.get("type", ""))
        if split_type(type_name) is not None:
            self.provider(trigger, pointer, "trigger", type_name)
            return
        config = trigger.get("config")
        if type_name.startswith("form@") and isinstance(config, dict) and "form" in config:
            name = str(config["form"])
            schema = self.env.forms.get(name)
            if schema is None:
                self.issue(
                    "FLOW-REL-UNRESOLVED-FORM", f"{pointer}/config/form", f"form {name!r} unknown"
                )
                return
            self.uses.forms[name] = schema

    def variables(self, paths: dict[str, list[str]]) -> None:
        for path, variables in sorted(paths.items()):
            for name in variables:
                if name not in self.env.values:
                    self.issue(
                        "FLOW-REL-UNRESOLVED-VARIABLE",
                        path,
                        f"variable {name!r} is not set in environment {self.env.name!r}",
                    )
                elif name in self.env.governed:
                    entry = self.uses.governed.setdefault(name, (self.env.values[name], []))
                    _append(entry[1], self.owner(path))
                else:
                    entry = self.uses.values.setdefault(name, (self.env.values[name], []))
                    _append(entry[1], self.owner(path))


def analyse(text: str, registry: Registry, env: Environment) -> Analysis:
    report = validate_text(text, ValidatorSettings(delegated_person_runs=env.delegated_person_runs))
    if not report.ok:
        issues = [ReleaseIssue(i.code, i.path, i.message) for i in report.issues]
        return Analysis(None, "", Uses(), issues)
    try:
        data = load(text).data
    except DefinitionError as exc:  # pragma: no cover - validate_text reports this first
        return Analysis(None, "", Uses(), [ReleaseIssue(exc.issue.code, "", exc.issue.message)])
    reads: dict[str, set[str]] = {}
    variables: dict[str, list[str]] = {}
    for expression in report.expressions:
        for read in expression.reads:
            root = read.split(".", 1)[0].split("[", 1)[0]
            reads.setdefault(expression.path, set()).add(root)
            if root == "env" and "." in read:
                name = read.split(".")[1].split("[")[0]
                _append(variables.setdefault(expression.path, []), name)
    analyser = _Analyser(data, registry, env)
    for trigger, pointer in iter_triggers(data):
        analyser.trigger(trigger, pointer)
    for ref in iter_steps(data):
        analyser.step(ref.step, ref.pointer, reads)
    analyser.variables(variables)
    analyser.answer_sources()
    return Analysis(data, report.definition_digest, analyser.uses, analyser.issues)


def derive(text: str, registry: Registry, env: Environment) -> CapabilityResult:
    """Capability list of a definition in an environment, sorted."""
    analysis = analyse(text, registry, env)
    return CapabilityResult(analysis.capabilities, analysis.issues)
