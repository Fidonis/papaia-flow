"""Model routes from the platform catalog (FL-32, FLO-45-A8, M-01; ADR 0155).

In the stack the core renders the aliases of its model gateway into
``platform/services.json`` (``models``: alias, features, context and the
highest data class the alias may receive). Flow takes its model routes from
there and keeps no list of its own: the ``models`` of the environment file
are replaced, its preset (which locations each class may use) stays.

The file is read with the reader of the platform contract package, which
checks it against the schema. A catalog that is not named, absent, unreadable or lists
a malformed model gives no route at all, never the environment file's list:
an llm step then has no known route and is kept from approval
(``FLOW-REL-MODEL-NOT-CONFIGURED`` is for a missing gateway; an unknown
alias pins no route, ADR 0083) and refused at the claim.

The routes are read again on every use (:class:`CatalogRoutes`): before the
release check, at the claim and for the drift, so a class the operator
changes in the catalog applies to the next check and claim without a
restart (ISB-T61). The kit's reader keeps the last valid version of a file
that breaks; Flow does not: while the file cannot be used no route is
known, until a valid catalog is read again.
"""

from __future__ import annotations

import dataclasses
import logging
import threading
from collections.abc import ItemsView, Iterator, KeysView, Mapping, ValuesView
from pathlib import Path

from papaia_kit import catalog as kit

from papaia_flow_release.environment import Environment
from papaia_flow_release.routes import ModelRoute, RoutePolicyError, platform_routes

# The same setting the platform catalog of links is named by (ADR 0136).
SETTING = "FLOW_PLATFORM_CATALOG"

log = logging.getLogger("papaia.flow.models")


def _routes_of(found: kit.Catalog | None) -> tuple[dict[str, ModelRoute], str]:
    """The routes of a valid catalog and ``""``, or no route and the reason."""
    if found is None:
        return {}, "no valid platform catalog"
    models = found.data.get("models")
    if models is None:
        return {}, "the platform catalog lists no models"
    try:
        return platform_routes(list(models)), ""
    except RoutePolicyError as exc:
        return {}, f"refused ({exc})"


class CatalogRoutes(Mapping[str, ModelRoute]):
    """The routes of the catalog at ``path``, read again on every use.

    Each use looks at the file (the kit's reader parses it again only when
    its size, modification time or inode changed) and answers from one
    reading, so a lookup never mixes two versions. A file that is missing,
    unreadable, invalid against the schema or lists a malformed model gives
    no route, even after a valid read: no route outlives an invalid catalog.
    The reason is logged once per change, never the content."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._reader = kit.ServicesReader(path)
        self._lock = threading.Lock()
        # Digest of the catalog version the routes were taken from.
        self._digest: str | None = None
        self._routes: dict[str, ModelRoute] = {}
        self._reason: str | None = None

    def current(self) -> dict[str, ModelRoute]:
        """The routes of the catalog as it is now (a copy)."""
        with self._lock:
            try:
                found = self._reader.refresh()
                error = self._reader.status.error
            except Exception:  # noqa: BLE001 - fail closed on any defect of the read
                found, error = None, "internal read error"
            if error is not None or found is None:
                self._digest, self._routes = None, {}
                self._note(error or "no valid platform catalog")
                return {}
            if found.digest != self._digest:
                routes, reason = _routes_of(found)
                self._digest, self._routes = found.digest, routes
                self._note(reason)
                if not reason:
                    log.info("model catalog: %d aliases", len(routes))
            return dict(self._routes)

    def _note(self, reason: str) -> None:
        if reason == (self._reason or ""):
            return
        if reason:
            log.warning("model catalog: no route (%s)", reason)
        elif self._reason:
            log.info("model catalog: usable again")
        self._reason = reason or None

    def __getitem__(self, alias: str) -> ModelRoute:
        return self.current()[alias]

    def __iter__(self) -> Iterator[str]:
        return iter(self.current())

    def __len__(self) -> int:
        return len(self.current())

    def __contains__(self, alias: object) -> bool:
        return alias in self.current()

    # One reading for the whole view (``Mapping`` would read once per key).
    def items(self) -> ItemsView[str, ModelRoute]:
        return self.current().items()

    def keys(self) -> KeysView[str]:
        return self.current().keys()

    def values(self) -> ValuesView[ModelRoute]:
        return self.current().values()

    def __repr__(self) -> str:
        return f"CatalogRoutes({str(self.path)!r})"


def with_platform_models(environment: Environment, env: Mapping[str, str]) -> Environment:
    """``environment`` with the model routes of the platform catalog named by
    ``FLOW_PLATFORM_CATALOG``, read again on every use. Without the setting
    no route is known either: the environment file's list never stands in,
    so the release check and the claim cannot disagree on the route of an
    alias."""
    path = env.get(SETTING, "").strip()
    routes: Mapping[str, ModelRoute]
    if path:
        routes = CatalogRoutes(Path(path))
        # Read once at the start, so the log shows the state at once.
        routes.current()
    else:
        log.warning("model catalog: %s is not set", SETTING)
        routes = {}
    policy = dataclasses.replace(environment.model_routes, routes=routes)
    return dataclasses.replace(environment, model_routes=policy)
