"""``flow-control reconcile-directory``: one reconciliation of the directory now (SE-26; FLO-20).

The smoke test of the standalone delivery creates its check persons at the
bundled identity provider and then runs this in flow-control, so that their
check grant holds before they act instead of after up to
``FLOW_DIRECTORY_SYNC_S``. It is the reconciliation of the loop
(:meth:`~papaia_flow_services.directory.Directory.reconcile` with its
governance entries) with the directory and the reader of the installation
(:func:`~papaia_flow_services.wiring.directory_parts`), run once. An
incomplete listing changes nothing, as in the loop.

Prints one line with the counts of the reconciliation or the reason it did
not run: a word, the HTTP status with the address asked (for a refusal of
the administration API its base, ``FLOW_IDP_ADMIN_BASE``) or the class of the
error, never its text or a token; exit 0 or :data:`EX_FAILED`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

EX_FAILED = 1

Connect = Callable[[str], Awaitable[Any]]
Parts = Callable[[dict[str, str], Any], tuple[Any, Any, float]]


async def _connect(dsn: str) -> Any:  # pragma: no cover - database
    from papaia_flow_engine import pool  # noqa: PLC0415 - only for the command

    return await pool.create_pool(dsn, min_size=1, max_size=2, application_name="flow-reconcile")


def _parts(env: dict[str, str], pool: Any) -> tuple[Any, Any, float]:  # pragma: no cover - wiring
    from papaia_flow_services import wiring  # noqa: PLC0415 - heavy, only for the command

    return wiring.directory_parts(env, pool)


def _failure(exc: BaseException, reader: Any) -> str:
    from papaia_flow_services.directory import listing_failure  # noqa: PLC0415 - heavy

    return listing_failure(exc, reader)


def _nobody_listed() -> type[Exception]:
    from papaia_flow_services.directory import NobodyListedError  # noqa: PLC0415 - heavy

    return NobodyListedError


async def _once(env: dict[str, str], connect: Connect, parts: Parts) -> tuple[int, str]:
    pool = await connect(env["FLOW_DSN"])
    try:
        directory, reader, _ = parts(env, pool)
        if directory is None or reader is None:
            return EX_FAILED, "directory not reconciled: no directory source"
        try:
            listed = await reader.listing()
        except Exception as exc:  # noqa: BLE001 - an incomplete listing changes nothing
            return EX_FAILED, f"directory not reconciled: {_failure(exc, reader)}"
        try:
            counts = await directory.reconcile(listed)
        except _nobody_listed() as exc:
            return EX_FAILED, f"directory not reconciled: {_failure(exc, reader)}"
        return 0, "directory reconciled: " + " ".join(f"{k}={v}" for k, v in counts.items())
    finally:
        await pool.close()


def main(env: Mapping[str, str], connect: Connect | None = None, parts: Parts | None = None) -> int:
    try:
        code, line = asyncio.run(_once(dict(env), connect or _connect, parts or _parts))
    except Exception as exc:  # noqa: BLE001 - the class only: the text may name the DSN
        code, line = EX_FAILED, f"directory not reconciled: {type(exc).__name__}"
    print(line)
    return code
