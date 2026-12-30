"""Files of the run in the fields of an action (ADR 0228).

A string field an action declares with ``contentEncoding: base64`` takes the
content as base64 text or an artifact reference of the run (``{ref, sha256,
...}``, ADR 0096). The link bridge and the MCP bridge fill such a field right
before the call. Fields are found by the declared, approved schema
(``properties``, ``items``, ``prefixItems``, local ``$ref``, ``allOf``,
``anyOf`` and ``oneOf``); a reference in any other place is not resolved.

Order. The other fields, the token and the declared size are checked before
anything is fetched; then size and checksum of the content, then the complete
input against the declared schema; then the call goes out. The smallest bound
counts: the ``maxLength`` of the field and the limit of an artifact
(``limits.ARTIFACT_MAX_BYTES``), which the files of one call share. The server
of the target may take less: it then refuses the request (413) before it does
anything, and the step gets ``file_too_large`` as well.

The fetch token comes from flow-control, which checked that the artifact
belongs to the run. It leaves the input before anything is sent. What the
target answers is passed on without the content (:data:`REMOVED`).

Refusals name the field, never a value: ``file_too_large``,
``file_not_handed_over`` (``invalid_input``) and ``file_unavailable``
(``permanent``, or ``retryable`` when Flow could not be reached). A
``retryable`` one says that nothing was sent, so the next attempt runs.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import gc
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote

from papaia_flow_contract import limits, link
from papaia_flow_sdk import ActionFailure
from papaia_flow_sdk.artifacts import REF, Fetcher, fetch_input

Place = tuple[str | int, ...]
# The longest wait for a turn: the fetch token, issued at the claim, must
# still be good for the fetch.
WAIT_MAX_S = limits.ARTIFACT_TOKEN_TTL_S * 0.8
# Stands where the target gave the content of a file back.
REMOVED = "[file content]"
_HEAD = 32
_HEAD_MIN = 4
_PIECE = 8
_TEXT = re.compile(rf"[A-Za-z0-9+/]{{{_PIECE},}}")


class TooLargeForTarget(ActionFailure):  # noqa: N818 - as ActionFailure
    """The target refused the size of the request (HTTP 413): it did nothing."""

    def __init__(self, message: str) -> None:
        super().__init__("permanent", message)


def is_reference(value: Any) -> bool:
    """An artifact reference as flow-control recognises one at the claim."""
    return (
        isinstance(value, Mapping)
        and REF.match(str(value.get("ref", ""))) is not None
        and isinstance(value.get("sha256"), str)
    )


def _local(ref: str, root: Any) -> Any:
    """What a local ``$ref`` names, None when there is nothing."""
    node = root
    for part in ref.removeprefix("#").split("/")[1:]:
        key = unquote(part).replace("~1", "/").replace("~0", "~")
        if isinstance(node, Mapping):
            node = node.get(key)
        elif isinstance(node, list) and key.isdigit() and int(key) < len(node):
            node = node[int(key)]
        else:
            return None
    return node


def _parts(schema: Any, root: Any) -> list[Mapping[str, Any]]:
    """The schema with everything it is put together from."""
    out: list[Mapping[str, Any]] = []
    stack, seen = [schema], set()
    while stack:
        node = stack.pop()
        if not isinstance(node, Mapping) or id(node) in seen:
            continue
        seen.add(id(node))
        out.append(node)
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#"):
            stack.append(_local(ref, root))
        for key in ("allOf", "anyOf", "oneOf"):
            if isinstance(node.get(key), list):
                stack.extend(node[key])
    return out


def _types(part: Mapping[str, Any]) -> set[str]:
    declared = part.get("type")
    return set(declared) if isinstance(declared, list) else {str(declared)}


def _is_file(parts: list[Mapping[str, Any]]) -> bool:
    return (
        any(p.get("contentEncoding") == "base64" for p in parts)
        and any("string" in _types(p) for p in parts)
        # A target that takes an object there gets the reference itself.
        and not any("object" in _types(p) for p in parts)
    )


def takes_file(schema: Any, root: Any = None) -> bool:
    """Whether a field declared with ``schema`` takes a file of the run;
    ``root`` is the schema its local ``$ref`` point into."""
    return _is_file(_parts(schema, schema if root is None else root))


@dataclass(frozen=True)
class FileField:
    place: Place
    reference: Mapping[str, Any]
    max_bytes: int

    @property
    def name(self) -> str:
        return "/".join(str(p) for p in self.place)


def _fields(schema: Any, value: Any, root: Any, place: Place) -> Iterator[FileField]:
    parts = _parts(schema, root)
    if is_reference(value):
        if _is_file(parts):
            lengths = [p["maxLength"] for p in parts if isinstance(p.get("maxLength"), int)]
            # Base64 writes 4 characters for every 3 bytes begun.
            fits = [max(0, n) // 4 * 3 for n in lengths]
            yield FileField(place, value, min([*fits, limits.ARTIFACT_MAX_BYTES]))
    elif isinstance(value, Mapping):
        for key, item in value.items():
            declared = [p["properties"] for p in parts if isinstance(p.get("properties"), Mapping)]
            below = [d[key] for d in declared if key in d]
            if below:
                yield from _fields({"allOf": below}, item, root, (*place, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            below = []
            for part in parts:
                first = part.get("prefixItems")
                first = first if isinstance(first, list) else []
                below.append(first[index] if index < len(first) else part.get("items"))
            yield from _fields({"allOf": below}, item, root, (*place, index))


def _without_tokens(value: Any) -> Any:
    """A copy of ``value`` with every reference as the run holds it."""
    if isinstance(value, Mapping):
        drop = is_reference(value)
        return {k: _without_tokens(v) for k, v in value.items() if not (drop and k == "token")}
    if isinstance(value, list):
        return [_without_tokens(v) for v in value]
    return value


def _put(data: Any, place: Place, value: Any) -> None:
    for step in place[:-1]:
        data = data[step]
    data[place[-1]] = value


def _too_large(name: str, max_bytes: int) -> ActionFailure:
    return ActionFailure("invalid_input", f"file_too_large: {name}: more than {max_bytes} bytes")


class Files:
    """The input of one call and the files of the run its fields name.

    ``data`` is the input without any fetch token; it is what goes out when
    no field holds a file."""

    def __init__(self, schema: Mapping[str, Any], data: Any) -> None:
        self.schema = dict(schema)
        self.fields = [f for f in _fields(schema, data, schema, ()) if f.place]
        self.data = _without_tokens(data)
        self._contents: list[str] = []

    def check(self) -> None:
        """Everything that can be refused before a file is fetched."""
        for f in self.fields:
            _put(self.data, f.place, "AAAA")
        problem = link.schema_problem(self.schema, self.data, skip={f.place for f in self.fields})
        for f in self.fields:
            _put(self.data, f.place, _without_tokens(f.reference))
        if problem:
            raise ActionFailure("invalid_input", problem)
        left = limits.ARTIFACT_MAX_BYTES
        for f in self.fields:
            token = f.reference.get("token")
            if not isinstance(token, str) or not token:
                raise ActionFailure("invalid_input", f"file_not_handed_over: {f.name}")
            size = f.reference.get("size")
            declared = size if isinstance(size, int) and size > 0 else 0
            if declared > min(f.max_bytes, left):
                raise _too_large(f.name, min(f.max_bytes, left))
            left -= declared

    async def _fill(self, fetcher: Fetcher | None) -> None:
        left = limits.ARTIFACT_MAX_BYTES
        for f in self.fields:
            allowed = min(f.max_bytes, left)
            try:
                raw, _ = await fetch_input(fetcher, dict(f.reference), allowed)
            except ActionFailure as exc:
                if exc.error_class == "invalid_input":
                    # The rest of what fetch_input refuses so was checked above.
                    raise _too_large(f.name, allowed) from exc
                raise ActionFailure(
                    exc.error_class,
                    f"file_unavailable: {f.name}: {exc.message}",
                    nothing_sent=exc.error_class == "retryable",
                ) from exc
            left -= len(raw)
            content = base64.b64encode(raw).decode("ascii")
            del raw
            self._contents.append(content)
            _put(self.data, f.place, content)
        problem = link.schema_problem(self.schema, self.data)
        if problem:
            raise ActionFailure("invalid_input", problem)

    async def send(
        self,
        call_target: Callable[[Any], Awaitable[Any]],
        fetcher: Fetcher | None,
        turn: asyncio.Lock,
        call: Mapping[str, Any],
    ) -> Any:
        """``call_target`` with the complete input, after :meth:`check`. A
        call with files holds them in memory until it is answered, so a
        bridge makes one at a time (``turn``)."""
        if not self.fields:
            return await call_target(self.data)
        async with _turn(turn, call):
            try:
                await self._fill(fetcher)
                return self._cleaned(await call_target(self.data))
            except TooLargeForTarget:
                raise ActionFailure(
                    "invalid_input",
                    f"file_too_large: {self._largest()}: the target takes no request of this size",
                ) from None
            except ActionFailure as exc:
                # Up to a second for the largest file: beside the event loop.
                message = await asyncio.to_thread(self._cleaned_text, exc.message[:1024])
                raise ActionFailure(
                    exc.error_class, message, nothing_sent=exc.nothing_sent
                ) from None
            finally:
                self.data = None
                self._contents = []
                # The request of the HTTP client is part of a reference cycle
                # and would keep the content beyond the turn.
                gc.collect()

    def _largest(self) -> str:
        """The field of the largest file, in the order of ``fields``."""
        sizes = [len(content) for content in self._contents]
        return self.fields[sizes.index(max(sizes))].name

    def _cleaned(self, value: Any) -> Any:
        """An output without the content of a file the target gave back."""
        if isinstance(value, str):
            return self._cut(value)
        if isinstance(value, dict):
            return {k: self._cleaned(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._cleaned(v) for v in value]
        return value

    def _cut(self, text: str) -> str:
        for content in self._contents:
            head = content[:_HEAD]
            if len(head) >= _HEAD_MIN and head in text:
                text = re.sub(re.escape(head) + "[A-Za-z0-9+/=]*", REMOVED, text)
        return text

    def _cleaned_text(self, text: str) -> str:
        """A short message without any piece of a content: a target shortens
        what it gives back at either end or quotes from the middle. The text
        is looked up in pieces of :data:`_PIECE` characters, so a quote is
        found from twice that less one on, whatever stands beside it, and a
        shorter one of at least one piece when it stands alone."""

        def one(found: re.Match[str]) -> str:
            run = found.group()
            starts = [*range(0, len(run) - _PIECE, _PIECE), len(run) - _PIECE]
            pieces = (run[i : i + _PIECE] for i in starts)
            return REMOVED if any(p in c for p in pieces for c in self._contents) else run

        return _TEXT.sub(one, self._cut(text))


def patience(call: Mapping[str, Any], now: dt.datetime) -> float:
    """The seconds a call may wait for its turn: half of the time it has
    left, and no longer than its fetch token is good for."""
    left = (dt.datetime.fromisoformat(str(call["deadline"])) - now).total_seconds() / 2
    return min(max(0.0, left), WAIT_MAX_S)


@contextlib.asynccontextmanager
async def _turn(turn: asyncio.Lock, call: Mapping[str, Any]) -> AsyncIterator[None]:
    """The turn of a call with files. One that has to wait longer than
    :func:`patience` is sent back while nothing has happened."""
    try:
        await asyncio.wait_for(turn.acquire(), patience(call, dt.datetime.now(dt.UTC)))
    except TimeoutError:
        raise ActionFailure(
            "retryable",
            "busy: files of other calls are being handed over; nothing was sent",
            nothing_sent=True,
        ) from None
    try:
        yield
    finally:
        turn.release()
