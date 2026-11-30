"""Rows as artifact pages (AR-62, GW-02; ADR 0078, ADR 0080).

An action that produces more rows than belong in a step output hands them
over as artifacts: the rows are written as JSON lines
(``application/x-ndjson``, one object per line), cut into pages that each
stay within GW-02, and each page is uploaded bound to the call's execution.
The action answers the list of references ``{ref, sha256, size,
media_type}``; ``batch@1`` reads exactly that list as its ``items``.

An action that reads an artifact of its run (ADR 0096) gets the reference in
its input with a ``token`` that flow-control added for this call;
:func:`fetch_input` fetches it and checks size and checksum.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import AsyncIterable, Iterable
from typing import Any, Protocol

import httpx

from papaia_flow_contract_core import limits
from papaia_flow_sdk.app import ActionFailure

NDJSON = "application/x-ndjson"
PAGE_MAX_BYTES = limits.ARTIFACT_MAX_BYTES  # GW-02


class Uploader(Protocol):
    async def upload_artifact(
        self,
        data: bytes,
        media_type: str,
        *,
        subscription: str | None = None,
        execution: str | None = None,
    ) -> dict[str, Any]: ...


REF = re.compile(r"^art_[0-9a-f]{32}$")


class Fetcher(Protocol):
    async def fetch_artifact(self, ref: str, token: str) -> tuple[bytes, str]: ...


async def fetch_input(
    fetcher: Fetcher | None, artifact: Any, max_bytes: int = limits.ARTIFACT_MAX_BYTES
) -> tuple[bytes, str]:
    """The content and media type of an input artifact (AR-62, ADR 0096).
    Every failure is ``permanent``: a repeated call gets the same answer."""
    if fetcher is None:
        raise ActionFailure("permanent", "no artifact channel to Flow is configured")
    if not isinstance(artifact, dict) or not REF.match(str(artifact.get("ref", ""))):
        raise ActionFailure("invalid_input", "artifact is a reference {ref, sha256, ...}")
    token = artifact.get("token")
    if not isinstance(token, str) or not token:
        raise ActionFailure("invalid_input", "the artifact was not handed over by Flow")
    size = artifact.get("size")
    if isinstance(size, int) and size > max_bytes:
        raise ActionFailure("invalid_input", f"artifact larger than {max_bytes} bytes")
    try:
        data, media_type = await fetcher.fetch_artifact(str(artifact["ref"]), token)
    except httpx.HTTPStatusError as exc:
        raise ActionFailure(
            "permanent", f"artifact not available ({exc.response.status_code})"
        ) from exc
    except httpx.HTTPError as exc:
        raise ActionFailure("retryable", f"artifact fetch failed: {type(exc).__name__}") from exc
    if len(data) > max_bytes:
        raise ActionFailure("invalid_input", f"artifact larger than {max_bytes} bytes")
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    if artifact.get("sha256") not in (None, digest):
        raise ActionFailure("permanent", "artifact does not match its checksum")
    return data, media_type


def line(row: Any) -> bytes:
    if not isinstance(row, dict):
        raise ValueError("a row of an export is an object")
    return json.dumps(row, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"


class PageWriter:
    """Collects rows into pages of at most ``page_max_bytes`` and uploads each
    full page; :meth:`close` uploads the rest and returns the references."""

    def __init__(
        self, uploader: Uploader, execution: str, page_max_bytes: int = PAGE_MAX_BYTES
    ) -> None:
        if not 0 < page_max_bytes <= limits.ARTIFACT_MAX_BYTES:
            raise ValueError(f"a page holds 1 to {limits.ARTIFACT_MAX_BYTES} bytes (GW-02)")
        if not execution:
            raise ValueError("pages are bound to the call's execution")
        self.uploader = uploader
        self.execution = execution
        self.page_max_bytes = page_max_bytes
        self.pages: list[dict[str, Any]] = []
        self.rows = 0
        self._buf: list[bytes] = []
        self._size = 0

    async def add(self, row: Any) -> None:
        data = line(row)
        if len(data) > self.page_max_bytes:
            raise ValueError(f"row {self.rows + 1} alone is larger than a page")
        if self._size + len(data) > self.page_max_bytes:
            await self._upload()
        self._buf.append(data)
        self._size += len(data)
        self.rows += 1

    async def _upload(self) -> None:
        if not self._buf:
            return
        body = b"".join(self._buf)
        self._buf, self._size = [], 0
        ref = await self.uploader.upload_artifact(body, NDJSON, execution=self.execution)
        self.pages.append(
            {
                "ref": ref["ref"],
                "sha256": ref["sha256"],
                "size": ref["size"],
                "media_type": ref.get("media_type", NDJSON),
            }
        )

    async def close(self) -> list[dict[str, Any]]:
        await self._upload()
        return self.pages


async def export_rows(
    uploader: Uploader,
    rows: Iterable[Any] | AsyncIterable[Any],
    *,
    execution: str,
    page_max_bytes: int = PAGE_MAX_BYTES,
) -> tuple[list[dict[str, Any]], int]:
    """Upload ``rows`` as JSON-lines pages; returns the references and the row count."""
    writer = PageWriter(uploader, execution, page_max_bytes)
    if isinstance(rows, AsyncIterable):
        async for row in rows:
            await writer.add(row)
    else:
        for row in rows:
            await writer.add(row)
    return await writer.close(), writer.rows
