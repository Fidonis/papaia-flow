"""Event ``id`` of a provider (AR-64).

The ``id`` is deterministic and stable across repeats; with ``source`` it is
the deduplication key of Flow (GW-26). Order of preference:

1. the identity the source gives the item (:func:`from_source`): message id,
   primary key with version, path with modification time and size;
2. the position in the source (:func:`from_position`): offset, due time;
3. a source with neither (such as MQTT) uses the strategy the subscription
   chose (:func:`strategy`):

   * ``assigned``: the provider assigns an id on first receipt
     (:func:`assigned`), stores it with the event in its buffer before it
     acknowledges the source, and repeats from the buffer (see
     :class:`papaia_flow_sdk.buffer.DiskBuffer`). A source that delivers the
     same item again after a lost session is not recognised; the manifest
     declares this and the workflow needs an idempotent sink or
     ``payload_field``.
   * ``payload_field``: a business key from the payload (dotted path).
   * ``content_hash``: hash over topic and payload; Flow drops a repeat
     within its window GW-26.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from typing import Any

ID_MAX_CHARS = 512  # event schema v1alpha
STRATEGIES = ("assigned", "payload_field", "content_hash")


class EventIdError(ValueError):
    """No id can be formed for this item."""


def _bounded(text: str) -> str:
    if not text:
        raise EventIdError("an event id is not empty")
    if len(text) <= ID_MAX_CHARS:
        return text
    # A long source identity keeps its start for reading and stays unique.
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return text[: ID_MAX_CHARS - 65] + "~" + digest


def from_source(*parts: Any) -> str:
    """Rank 1: the source's own identity, e.g. ``from_source(path, mtime, size)``."""
    if not parts or any(p is None or str(p) == "" for p in parts):
        raise EventIdError("every part of the source identity is needed")
    return _bounded("/".join(str(p) for p in parts))


def from_position(position: Any) -> str:
    """Rank 2: the position in the source (offset, due time)."""
    return _bounded(str(position))


def assigned() -> str:
    """Rank 3, ``assigned``: a new id; store it in the buffer before the
    source is acknowledged and never assign again for the same item."""
    return uuid.uuid4().hex


def payload_field(payload: Any, path: str) -> str:
    """Rank 3, ``payload_field``: the value at the dotted ``path`` of the payload."""
    value = payload
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            raise EventIdError(f"payload has no field {path!r}")
        value = value[part]
    if isinstance(value, (dict, list)) or value is None or value == "":
        raise EventIdError(f"field {path!r} is no business key")
    return _bounded(str(value))


def content_hash(topic: str, payload: Any) -> str:
    """Rank 3, ``content_hash``: SHA-256 over topic and payload."""
    if isinstance(payload, bytes):
        body = payload
    else:
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    h = hashlib.sha256()
    h.update(topic.encode("utf-8"))
    h.update(b"\x00")
    h.update(body)
    return "sha256:" + h.hexdigest()


def strategy(config: dict[str, Any]) -> Callable[[str, Any], str]:
    """The id function of a subscription: ``config["event_id"]`` (default
    ``assigned``) and ``config["event_id_field"]`` for ``payload_field``.
    The function takes ``(topic, payload)``."""
    name = config.get("event_id", "assigned")
    if name == "assigned":
        return lambda _topic, _payload: assigned()
    if name == "content_hash":
        return content_hash
    if name == "payload_field":
        field = config.get("event_id_field")
        if not isinstance(field, str) or not field:
            raise EventIdError("payload_field needs event_id_field")
        return lambda _topic, payload: payload_field(payload, field)
    raise EventIdError(f"unknown event id strategy {name!r}; one of {', '.join(STRATEGIES)}")
