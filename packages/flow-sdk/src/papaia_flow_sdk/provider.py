"""Decorator API of the SDK (AR-35).

A provider is described once, in Python; the SDK derives the manifest with
its schemas from the type annotations and serves the provider side of the
contract with the rules of :func:`papaia_flow_sdk.app.provider_app`::

    provider = Provider("crm", vendor="acme", version="0.1.0")

    @dataclass
    class Lookup:
        customer: str

    @dataclass
    class Customer:
        name: str
        city: str | None = None

    @provider.action(effect="read", retry="safe", title={"en": "Look up a customer"})
    async def lookup(data: Lookup, call: Call) -> Customer:
        ...

    app = provider.app()

* an action takes ``(input, call)``; the type of ``input`` gives
  ``input_schema``, the return type ``output_schema``. A dataclass input is
  built from the call's input; a dataclass output is turned into JSON. An
  input that does not fit the schema fails with ``invalid_input`` before
  the handler runs.
* a pull trigger takes a :class:`PollRequest` and returns a :class:`Page` of
  :class:`Item`; the SDK forms the CloudEvents envelopes. The type of the
  request's ``config`` gives ``config_schema``, the item data type the
  event's ``data_schema``.
* a stream trigger is an async iterator of :class:`Item` per subscription;
  :class:`papaia_flow_sdk.stream.StreamBridge` runs it with lease,
  heartbeat, buffer, event ids and compaction.
"""

from __future__ import annotations

import inspect
import typing
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from starlette.applications import Starlette

from papaia_flow_contract_core import limits, spec
from papaia_flow_sdk import schema as sch
from papaia_flow_sdk.app import ActionFailure, provider_app
from papaia_flow_sdk.compaction import FILTER_SCHEMA
from papaia_flow_sdk.event_ids import STRATEGIES

if TYPE_CHECKING:
    from papaia_flow_sdk.client import FlowClient

Call = dict[str, Any]
"""The call envelope of an action (AR-57): ``idempotency_key``, ``deadline``,
``execution_id``, ``connection`` (with redeemed ``secrets``), ``context``, and
``run_context`` for a provider that declares it
(:func:`papaia_flow_sdk.runs.run_context`)."""

_TIMEOUT = r"^[0-9]+(ms|s|m)$"


@dataclass
class Item[D]:
    """One item of a source; becomes one event.

    ``id`` follows AR-64 (see :mod:`papaia_flow_sdk.event_ids`); a stream
    item without ``id`` gets one by the subscription's strategy. ``key`` is
    the compaction key (topic, register); ``position`` the marker after this
    item."""

    data: D
    id: str | None = None
    subject: str | None = None
    time: str | None = None
    key: str = ""
    position: str | None = None


@dataclass
class Page[D]:
    items: list[Item[D]]
    position: str | None
    more: bool = False


@dataclass
class PollRequest[C]:
    config: C
    position: str | None
    limit: int
    subscription: str
    source: str
    connection: dict[str, Any] = field(default_factory=dict)


@dataclass
class Subscription[C]:
    """A leased subscription as a stream source sees it."""

    id: str
    config: C
    raw_config: dict[str, Any]
    source: str
    position: str | None
    epoch: int


@dataclass
class _Action:
    handler: Callable[[Any, Call], Awaitable[Any]]
    input_type: Any
    entry: dict[str, Any]


@dataclass
class TriggerSpec:
    name: str
    delivery: str
    handler: Callable[..., Any]
    config_type: Any
    event_type: str
    entry: dict[str, Any]
    compaction: bool
    value_path_key: str = "value_path"


def _title(title: dict[str, str] | str | None, fallback: str) -> dict[str, str]:
    if title is None:
        return {"en": fallback.replace("_", " ").capitalize()}
    return {"en": title} if isinstance(title, str) else dict(title)


def _params(fn: Callable[..., Any]) -> tuple[list[Any], Any]:
    hints = typing.get_type_hints(fn, include_extras=True)
    names = list(inspect.signature(fn).parameters)
    return [hints.get(n, Any) for n in names], hints.get("return", Any)


def _arg(tp: Any, index: int) -> Any:
    args = typing.get_args(tp)
    return args[index] if len(args) > index else Any


class Provider:
    """A provider described in Python; :meth:`manifest` and :meth:`app`."""

    def __init__(
        self,
        name: str,
        *,
        vendor: str,
        version: str = "0.1.0",
        license: str = "MIT",  # noqa: A002 - the manifest's word
        connection: Any = None,
        secrets: list[str] | None = None,
        auth: tuple[str, ...] = ("mtls",),
        run_context: bool = False,
    ) -> None:
        self.name = name
        self.vendor = vendor
        self.version = version
        self.license = license
        self.connection = connection
        self.secrets = secrets or []
        self.auth = auth
        # Every call then names the run it belongs to (ADR 0230); a second
        # person approves the declaration with the registration.
        self.run_context = run_context
        self.actions: dict[str, _Action] = {}
        self.triggers: dict[str, TriggerSpec] = {}
        self._check: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        # The client of flow-ingress, set by the runtime when FLOW_INGRESS_URL
        # is: what an action hands to upload_artifact, export_rows and
        # fetch_input. None in process tests and without the setting.
        self.flow: FlowClient | None = None

    # -- declarations ---------------------------------------------------------------

    def action(
        self,
        name: str | None = None,
        *,
        effect: str,
        retry: str,
        title: dict[str, str] | str | None = None,
        timeout: str = "30s",
        errors: list[str] | None = None,
        version: int = 1,
    ) -> Callable[[Callable[[Any, Call], Awaitable[Any]]], Callable[[Any, Call], Awaitable[Any]]]:
        def register(
            fn: Callable[[Any, Call], Awaitable[Any]],
        ) -> Callable[[Any, Call], Awaitable[Any]]:
            action_name = name or fn.__name__
            params, returns = _params(fn)
            if len(params) != 2:  # noqa: PLR2004
                raise TypeError(f"action {action_name} takes (input, call)")
            classes = errors if errors is not None else ["invalid_input", "permanent"]
            unknown = set(classes) - set(limits.ERROR_CLASSES)
            if unknown:
                raise ValueError(f"unknown error classes {sorted(unknown)} (AR-57)")
            self.actions[action_name] = _Action(
                fn,
                params[0],
                {
                    "name": action_name,
                    "version": version,
                    "title": _title(title, action_name),
                    "effect": effect,
                    "retry": retry,
                    "timeout": timeout,
                    "input_schema": sch.schema_of(params[0]),
                    "output_schema": sch.schema_of(returns),
                    "errors": classes,
                },
            )
            return fn

        return register

    def check(
        self, fn: Callable[[dict[str, Any]], Awaitable[None]]
    ) -> Callable[[dict[str, Any]], Awaitable[None]]:
        """``connections:check``: raise :class:`ActionFailure` when the connection is unusable."""
        self._check = fn
        return fn

    def _trigger(  # noqa: PLR0913 - the manifest's fields
        self,
        fn: Callable[..., Any],
        *,
        name: str | None,
        delivery: str,
        config_type: Any,
        data_type: Any,
        event_type: str,
        title: dict[str, str] | str | None,
        guarantee: str,
        replay: str,
        ordering: str,
        instances: str,
        data_class_hint: str,
        compaction: bool,
        event_id_choice: bool,
        version: int,
    ) -> None:
        trigger_name = name or fn.__name__
        config_schema = sch.schema_of(config_type)
        if compaction or event_id_choice:
            props = config_schema.setdefault("properties", {})
            if compaction:
                props["filter"] = FILTER_SCHEMA
                props["value_path"] = {"type": "string"}
            if event_id_choice:
                props["event_id"] = {"enum": list(STRATEGIES), "default": "assigned"}
                props["event_id_field"] = {"type": "string"}
        self.triggers[trigger_name] = TriggerSpec(
            trigger_name,
            delivery,
            fn,
            config_type,
            event_type,
            {
                "name": trigger_name,
                "version": version,
                "title": _title(title, trigger_name),
                "delivery": delivery,
                "guarantee": guarantee,
                "replay": replay,
                "ordering": ordering,
                "instances": instances,
                "config_schema": config_schema,
                "events": [{"type": event_type, "data_schema": sch.schema_of(data_type)}],
                "trust": "untrusted",
                "data_class_hint": data_class_hint,
            },
            compaction,
        )

    def poll_trigger(  # noqa: PLR0913 - the manifest's fields
        self,
        name: str | None = None,
        *,
        event_type: str,
        title: dict[str, str] | str | None = None,
        data: Any = None,
        guarantee: str = "at_least_once",
        replay: str = "source",
        ordering: str = "none",
        instances: str = "single",
        data_class_hint: str = "internal",
        version: int = 1,
    ) -> Callable[[Callable[[PollRequest[Any]], Awaitable[Page[Any]]]], Any]:
        """A pull trigger (delivery ``pull``):
        ``async def f(req: PollRequest[Config]) -> Page[Data]``."""

        def register(fn: Callable[[PollRequest[Any]], Awaitable[Page[Any]]]) -> Any:
            params, returns = _params(fn)
            config_type = _arg(params[0], 0) if params else Any
            data_type = data if data is not None else _arg(returns, 0)
            self._trigger(
                fn,
                name=name,
                delivery="pull",
                config_type=config_type,
                data_type=data_type,
                event_type=event_type,
                title=title,
                guarantee=guarantee,
                replay=replay,
                ordering=ordering,
                instances=instances,
                data_class_hint=data_class_hint,
                compaction=False,
                event_id_choice=False,
                version=version,
            )
            return fn

        return register

    def stream_trigger(  # noqa: PLR0913 - the manifest's fields
        self,
        name: str | None = None,
        *,
        event_type: str,
        title: dict[str, str] | str | None = None,
        data: Any = None,
        guarantee: str = "at_least_once",
        replay: str = "source",
        ordering: str = "none",
        instances: str = "single",
        data_class_hint: str = "internal",
        compaction: bool = False,
        event_id_choice: bool = False,
        version: int = 1,
    ) -> Callable[[Callable[[Subscription[Any]], AsyncIterator[Item[Any]]]], Any]:
        """A stream trigger (delivery ``stream``): ``async def f(sub: Subscription[Config])``
        yielding :class:`Item`. ``compaction`` adds the ``filter`` of the
        manifest to the configuration; ``event_id_choice`` lets the
        subscription choose the id strategy of AR-64 for a source without
        identity or position."""

        def register(fn: Callable[[Subscription[Any]], AsyncIterator[Item[Any]]]) -> Any:
            params, returns = _params(fn)
            config_type = _arg(params[0], 0) if params else Any
            data_type = data if data is not None else _arg(_arg(returns, 0), 0)
            self._trigger(
                fn,
                name=name,
                delivery="stream",
                config_type=config_type,
                data_type=data_type,
                event_type=event_type,
                title=title,
                guarantee=guarantee,
                replay=replay,
                ordering=ordering,
                instances=instances,
                data_class_hint=data_class_hint,
                compaction=compaction,
                event_id_choice=event_id_choice,
                version=version,
            )
            return fn

        return register

    # -- products -------------------------------------------------------------------

    def manifest(self) -> dict[str, Any]:
        body: dict[str, Any] = {"endpoint": {"base_path": "/v1", "auth": list(self.auth)}}
        if self.connection is not None or self.secrets:
            conn: dict[str, Any] = {}
            if self.connection is not None:
                conn["schema"] = sch.schema_of(self.connection)
            if self.secrets:
                conn["secrets"] = list(self.secrets)
            body["connection"] = conn
        if self.run_context:
            body["run_context"] = True
        if self.triggers:
            body["triggers"] = [t.entry for t in self.triggers.values()]
        if self.actions:
            body["actions"] = [a.entry for a in self.actions.values()]
        manifest = {
            "apiVersion": "provider.flow.papaia/v1alpha",
            "kind": "Provider",
            "metadata": {
                "name": self.name,
                "vendor": self.vendor,
                "version": self.version,
                "license": self.license,
                "contract": limits.CONTRACT_VERSION,
            },
            "spec": body,
        }
        errors = spec.manifest_errors(manifest)
        if errors:
            raise ValueError("invalid manifest: " + "; ".join(errors[:5]))
        return manifest

    def _wrap(self, action: _Action) -> Callable[[Any, Call], Awaitable[Any]]:
        input_schema = action.entry["input_schema"]

        async def run(data: Any, call: Call) -> Any:
            try:
                sch.check(input_schema, data)
                value = sch.to_value(action.input_type, data)
            except (ValueError, TypeError) as exc:
                raise ActionFailure("invalid_input", str(exc)) from exc
            return sch.to_json(await action.handler(value, call))

        return run

    def _poll(self, trig: TriggerSpec) -> Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]:
        config_schema = trig.entry["config_schema"]

        async def run(body: dict[str, Any]) -> dict[str, Any]:
            raw = body.get("config") or {}
            try:
                sch.check(config_schema, raw, "config")
                config = sch.to_value(trig.config_type, raw)
            except (ValueError, TypeError) as exc:
                raise ActionFailure("invalid_input", str(exc)) from exc
            request: PollRequest[Any] = PollRequest(
                config=config,
                position=body.get("position"),
                limit=int(body["limit"]),
                subscription=str(body.get("subscription", "")),
                source=str(body.get("source", "")),
                connection=body.get("connection") or {},
            )
            page: Page[Any] = await trig.handler(request)
            items = page.items[: request.limit]
            return {
                "events": [envelope(trig.event_type, request.source, i) for i in items],
                "position": page.position,
                "more": page.more or len(page.items) > request.limit,
            }

        return run

    def app(self, **options: Any) -> Starlette:
        """The provider side; ``options`` go to :func:`provider_app`
        (``redeem``, ``context``, ``context_mode``, ``health``, ...)."""
        polls = {n: self._poll(t) for n, t in self.triggers.items() if t.delivery == "pull"}
        return provider_app(
            self.manifest(),
            actions={n: self._wrap(a) for n, a in self.actions.items()},
            polls=polls,
            check=self._check,
            **options,
        )


def envelope(event_type: str, source: str, item: Item[Any]) -> dict[str, Any]:
    """The CloudEvents envelope of an item (AR-52); taint and data class are Flow's."""
    if not item.id:
        raise ValueError("an item needs its id (AR-64)")
    event: dict[str, Any] = {
        "specversion": "1.0",
        "id": item.id,
        "source": source,
        "type": event_type,
        "data": sch.to_json(item.data),
    }
    if item.subject is not None:
        event["subject"] = item.subject
    if item.time is not None:
        event["time"] = item.time
    return event
