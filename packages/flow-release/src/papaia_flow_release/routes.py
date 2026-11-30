"""Model routes of the suite and the data classes allowed on them (FA-06,
SE-50, SE-70, DS-06; ADR 0083).

Flow uses the routing policy of papaia Studio unchanged instead of a policy
of its own: a model alias of the platform gateway has a location (``local``,
``eu``, ``third_country``) and the highest data class it may receive
(Studio's ``LlmModelEntry``); a preset says which locations each data class
may use (Studio's ``llm_routing``). A step may call a model only when the
location of its route is allowed for the data class of the run and the class
does not exceed the route's ``max_class``.

Default (SE-70 "LLM lokal"): no route is known and every data class is
limited to ``local``. In the stack the routes are the aliases of the
platform's model catalog (``models`` of ``services.json``, FL-32,
FLO-45-A8; :func:`platform_routes`); standalone they come from the
``model_routes`` part of the environment file. A preset other than ``local``
is a relaxation.

A class above the route's ``max_class`` is refused with its own reason
(:data:`CLASS`, ``FLOW-MODEL-CLASS``); a location the preset does not allow
for the class with :data:`FORBIDDEN`.

The floors of Studio's presets are checked when a policy is loaded:
``special`` and ``professional_secret`` only ``local`` (SE-50, DS-06), no
``third_country`` from ``partner_contact`` up, and a higher class never gets
a location a lower class does not have.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from papaia_flow_definition.digest import canonical_json
from papaia_flow_definition.schema import DATA_CLASSES

LOCATIONS = ("local", "eu", "third_country")

_ALL = ("local", "eu", "third_country")
_EU = ("local", "eu")
_LOCAL = ("local",)

# Presets of papaia Studio (``llm_routing``), by name. ``local`` is Flow's
# default of SE-70.
PRESETS: dict[str, dict[str, tuple[str, ...]]] = {
    "local": dict.fromkeys(DATA_CLASSES, _LOCAL),
    "midsize": {
        "public": _ALL,
        "internal": _EU,
        "partner_contact": _EU,
        "personal": _EU,
        "employee": _EU,
        "confidential": _EU,
        "special": _LOCAL,
        "professional_secret": _LOCAL,
    },
    "small": {
        "public": _ALL,
        "internal": _ALL,
        "partner_contact": _EU,
        "personal": _EU,
        "employee": _EU,
        "confidential": _EU,
        "special": _LOCAL,
        "professional_secret": _LOCAL,
    },
    "large": {
        "public": _ALL,
        "internal": _EU,
        "partner_contact": _EU,
        "personal": _EU,
        "employee": _LOCAL,
        "confidential": _LOCAL,
        "special": _LOCAL,
        "professional_secret": _LOCAL,
    },
    "strict": {
        "public": _EU,
        "internal": _EU,
        "partner_contact": _EU,
        "personal": _EU,
        "employee": _LOCAL,
        "confidential": _LOCAL,
        "special": _LOCAL,
        "professional_secret": _LOCAL,
    },
    "public_sector": {
        "public": _ALL,
        "internal": _EU,
        "partner_contact": _EU,
        "personal": _LOCAL,
        "employee": _LOCAL,
        "confidential": _LOCAL,
        "special": _LOCAL,
        "professional_secret": _LOCAL,
    },
}
PRESETS["codetermined"] = PRESETS["large"]

# Reasons a route is refused; the claim names them in the step error.
UNKNOWN = "model_route_unknown"
FORBIDDEN = "model_route_forbidden"
CLASS = "model_class"

# A model of the platform catalog (architecture V-02, ``ModelAlias``).
ALIAS = re.compile(r"papaia-[a-z0-9-]{1,40}")
FEATURES = ("chat", "tools", "json_schema", "json_object", "stream", "embeddings")
_MODEL_FIELDS = frozenset({"alias", "features", "context", "max_class", "test_backend"})
_MODEL_REQUIRED = frozenset({"alias", "features", "context", "max_class"})
MIN_CONTEXT = 1024
MAX_MODELS = 100


class RoutePolicyError(ValueError):
    """A route policy that breaks a floor or names an unknown value."""


def _rank(data_class: str) -> int:
    # SE-50: an unknown class is the highest one.
    return DATA_CLASSES.index(data_class) if data_class in DATA_CLASSES else len(DATA_CLASSES)


@dataclass(frozen=True)
class ModelRoute:
    """One model alias of the gateway (Studio's ``LlmModelEntry``)."""

    alias: str
    location: str
    max_class: str
    # Features the platform catalog states for the alias; a route of the
    # environment file states none (and keeps its digest).
    features: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "alias": self.alias,
            "location": self.location,
            "max_class": self.max_class,
        }
        if self.features:
            out["features"] = list(self.features)
        return out

    @property
    def digest(self) -> str:
        return "sha256:" + hashlib.sha256(canonical_json(self.to_dict())).hexdigest()


@dataclass(frozen=True)
class RoutePolicy:
    preset: str = "local"
    routing: Mapping[str, tuple[str, ...]] = field(default_factory=lambda: PRESETS["local"])
    # In the stack a view of the platform catalog that is read again on
    # every use (ADR 0155); look a route up once and keep it for one check.
    routes: Mapping[str, ModelRoute] = field(default_factory=dict)

    @property
    def relaxed(self) -> bool:
        """True when any class may leave the local location (SE-70)."""
        return any(set(locations) - {"local"} for locations in self.routing.values())

    def route(self, model: str) -> ModelRoute | None:
        return self.routes.get(model)

    def refusal(self, model: str, data_class: str) -> str:
        """``""`` when a run of ``data_class`` may call ``model``."""
        return self.refusal_of(self.routes.get(model), data_class)

    def refusal_of(self, route: ModelRoute | None, data_class: str) -> str:
        """``""`` when a run of ``data_class`` may use ``route``. For a route
        already looked up: the routes of the platform catalog are read again
        on every use, so a second lookup may see a newer catalog."""
        if route is None:
            return UNKNOWN
        allowed = self.routing.get(data_class, ())
        if route.location not in allowed:
            return FORBIDDEN
        if _rank(data_class) > _rank(route.max_class):
            return CLASS
        return ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "preset": self.preset,
            "routing": {k: list(v) for k, v in self.routing.items()},
            "models": [r.to_dict() for _, r in sorted(self.routes.items())],
        }

    @property
    def digest(self) -> str:
        return "sha256:" + hashlib.sha256(canonical_json(self.to_dict())).hexdigest()


def check_floors(routing: Mapping[str, tuple[str, ...]]) -> None:
    """Studio's floors of every preset (SE-50, DS-06)."""
    missing = [c for c in DATA_CLASSES if c not in routing]
    if missing:
        raise RoutePolicyError(f"routing misses {', '.join(missing)}")
    for data_class, locations in routing.items():
        if data_class not in DATA_CLASSES:
            raise RoutePolicyError(f"unknown data class {data_class!r}")
        unknown = set(locations) - set(LOCATIONS)
        if unknown:
            raise RoutePolicyError(f"unknown location {sorted(unknown)[0]!r}")
        if _rank(data_class) >= _rank("special") and set(locations) - {"local"}:
            raise RoutePolicyError(f"{data_class} is local only")
        if _rank(data_class) >= _rank("partner_contact") and "third_country" in locations:
            raise RoutePolicyError(f"{data_class} never goes to a third country")
    for lower, higher in zip(DATA_CLASSES, DATA_CLASSES[1:], strict=False):
        if set(routing[higher]) - set(routing[lower]):
            raise RoutePolicyError(f"{higher} gets a location {lower} does not have")


def policy_from(data: Mapping[str, Any] | None) -> RoutePolicy:
    """The ``model_routes`` part of an environment file::

    {"preset": "midsize",
     "models": [{"alias": "local-small", "location": "local",
                 "max_class": "professional_secret"}]}

    ``routing`` may replace the preset by a table of its own; it must keep
    the floors.
    """
    if not data:
        return RoutePolicy()
    preset = str(data.get("preset", "local"))
    raw = data.get("routing")
    if raw is not None:
        if not isinstance(raw, Mapping):
            raise RoutePolicyError("routing is a table of data classes")
        routing = {str(k): tuple(str(x) for x in v) for k, v in raw.items()}
        preset = "custom"
    elif preset in PRESETS:
        routing = dict(PRESETS[preset])
    else:
        raise RoutePolicyError(f"unknown preset {preset!r}")
    check_floors(routing)
    routes: dict[str, ModelRoute] = {}
    for entry in data.get("models") or []:
        if not isinstance(entry, Mapping):
            raise RoutePolicyError("a model is an object")
        route = ModelRoute(
            str(entry.get("alias", "")),
            str(entry.get("location", "")),
            str(entry.get("max_class", "")),
        )
        if not route.alias or route.alias in routes:
            raise RoutePolicyError(f"model alias {route.alias!r} missing or repeated")
        if route.location not in LOCATIONS:
            raise RoutePolicyError(f"model {route.alias!r}: unknown location")
        if route.max_class not in DATA_CLASSES:
            raise RoutePolicyError(f"model {route.alias!r}: unknown max_class")
        routes[route.alias] = route
    return RoutePolicy(preset, routing, routes)


def _model_route(entry: object) -> ModelRoute:
    if not isinstance(entry, Mapping):
        raise RoutePolicyError("a model of the catalog is an object")
    alias = entry.get("alias")
    if not isinstance(alias, str) or not ALIAS.fullmatch(alias):
        raise RoutePolicyError("a model of the catalog needs an alias papaia-<purpose>")
    unknown = set(entry) - _MODEL_FIELDS
    missing = _MODEL_REQUIRED - set(entry)
    if unknown or missing:
        raise RoutePolicyError(f"model {alias}: fields {sorted(map(str, unknown | missing))}")
    features = entry["features"]
    if (
        not isinstance(features, Sequence)
        or isinstance(features, str)
        or not set(features) <= set(FEATURES)
    ):
        raise RoutePolicyError(f"model {alias}: unknown feature")
    context = entry["context"]
    if isinstance(context, bool) or not isinstance(context, int) or context < MIN_CONTEXT:
        raise RoutePolicyError(f"model {alias}: context below {MIN_CONTEXT}")
    if entry["max_class"] not in DATA_CLASSES:
        raise RoutePolicyError(f"model {alias}: unknown max_class")
    test_backend = entry.get("test_backend", False)
    if not isinstance(test_backend, bool):
        raise RoutePolicyError(f"model {alias}: test_backend is true or false")
    # The platform's aliases point at the installation's own model; a hosted
    # test backend (M-04) is outside it and never counts as local.
    location = "third_country" if test_backend else "local"
    return ModelRoute(alias, location, str(entry["max_class"]), tuple(sorted(set(features))))


def platform_routes(models: Sequence[object]) -> dict[str, ModelRoute]:
    """The routes of the ``models`` of the platform catalog (FL-32,
    FLO-45-A8), checked field by field; a malformed or repeated alias
    refuses the whole list."""
    if isinstance(models, str) or len(models) > MAX_MODELS:
        raise RoutePolicyError(f"the catalog lists at most {MAX_MODELS} models")
    routes: dict[str, ModelRoute] = {}
    for entry in models:
        route = _model_route(entry)
        if route.alias in routes:
            raise RoutePolicyError(f"model {route.alias} is repeated")
        routes[route.alias] = route
    return routes
