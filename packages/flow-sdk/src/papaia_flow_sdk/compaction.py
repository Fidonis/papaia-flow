"""Compaction at the source (AR-35, F10; manifest key ``filter``).

A trigger of a measuring source (sensor, register, meter) would otherwise
start a run per reading. The subscription's ``filter`` keeps only readings
that matter; the provider applies it before an event is formed:

* ``change_only``: only when the value differs from the last one passed;
* ``deadband``: only when a number moved by more than the band since the
  last one passed;
* ``threshold``: only when ``value <op> limit`` holds, ``op`` one of
  ``gt``, ``ge``, ``lt``, ``le``;
* ``min_interval``: at most one event per interval (``"500ms"``, ``"10s"``,
  ``"5m"``, ``"1h"``), the sampling rate.

All given conditions must hold. ``value_path`` (dotted) names the field of
the payload the filter looks at; without it the whole payload is the value.
State is per key (topic, register) and in memory: after a restart the first
reading passes.
"""

from __future__ import annotations

import operator
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

_OPS: dict[str, Callable[[Any, Any], bool]] = {
    "gt": operator.gt,
    "ge": operator.ge,
    "lt": operator.lt,
    "le": operator.le,
}
_INTERVAL = re.compile(r"^([0-9]+(?:\.[0-9]+)?)(ms|s|m|h)$")
_UNIT = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}

# The part of a trigger's config_schema the SDK fills in (manifest example of part 1.7).
FILTER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "change_only": {"type": "boolean"},
        "deadband": {"type": "number", "minimum": 0},
        "threshold": {
            "type": "object",
            "required": ["op", "value"],
            "properties": {"op": {"enum": list(_OPS)}, "value": {"type": "number"}},
        },
        "min_interval": {"type": "string", "pattern": _INTERVAL.pattern},
    },
}


class FilterError(ValueError):
    """Invalid filter configuration."""


def interval_s(text: str) -> float:
    m = _INTERVAL.match(text)
    if not m:
        raise FilterError(f"invalid interval {text!r}")
    return float(m[1]) * _UNIT[m[2]]


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


@dataclass
class Compactor:
    """Decides per reading whether an event is formed."""

    change_only: bool = False
    deadband: float | None = None
    threshold: tuple[str, float] | None = None
    min_interval_s: float | None = None
    value_path: str | None = None
    clock: Callable[[], float] = time.monotonic
    _last: dict[str, tuple[Any, float]] = field(default_factory=dict, init=False)

    @classmethod
    def from_config(
        cls,
        config: dict[str, Any] | None,
        value_path: str | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> Compactor:
        config = config or {}
        unknown = set(config) - set(FILTER_SCHEMA["properties"])
        if unknown:
            raise FilterError(f"unknown filter keys {sorted(unknown)}")
        threshold = None
        if "threshold" in config:
            t = config["threshold"]
            if (
                not isinstance(t, dict)
                or t.get("op") not in _OPS
                or _number(t.get("value")) is None
            ):
                raise FilterError("threshold is {op: gt|ge|lt|le, value: number}")
            threshold = (str(t["op"]), float(t["value"]))
        deadband = config.get("deadband")
        if deadband is not None and (_number(deadband) is None or deadband < 0):
            raise FilterError("deadband is a number of at least 0")
        return cls(
            change_only=bool(config.get("change_only", False)),
            deadband=None if deadband is None else float(deadband),
            threshold=threshold,
            min_interval_s=interval_s(config["min_interval"]) if "min_interval" in config else None,
            value_path=value_path,
            clock=clock,
        )

    def value(self, payload: Any) -> Any:
        if not self.value_path:
            return payload
        value = payload
        for part in self.value_path.split("."):
            if not isinstance(value, dict) or part not in value:
                return None
            value = value[part]
        return value

    def admit(self, key: str, payload: Any) -> bool:
        """True when this reading becomes an event; it then counts as the last one."""
        value = self.value(payload)
        now = self.clock()
        last = self._last.get(key)
        if self.threshold is not None:
            number = _number(value)
            op, limit = self.threshold
            if number is None or not _OPS[op](number, limit):
                return False
        if last is not None:
            last_value, last_at = last
            if self.change_only and value == last_value:
                return False
            if self.deadband is not None:
                a, b = _number(value), _number(last_value)
                if a is not None and b is not None and abs(a - b) <= self.deadband:
                    return False
            if self.min_interval_s is not None and now - last_at < self.min_interval_s:
                return False
        self._last[key] = (value, now)
        return True
