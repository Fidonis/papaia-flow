"""Stand-in provider ``sql`` for the M1 reference workflow R3 (recording sink).

The real database providers arrive with M4. Until then R3 runs against this
stand-in: ``query`` accepts a statement and parameters, records the call once
per idempotency key (later repeats only raise the call counter) and answers
with fixed rows. The records are the evidence of continuous operation
(docs/m1/continuous-operation.md): one file per key under ``calls/``.

Nothing is executed; the stand-in never connects to a database.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

from starlette.applications import Starlette

from papaia_flow_contract.context import ContextVerifier
from papaia_flow_providers.form_texts import with_texts
from papaia_flow_sdk import ActionFailure, provider_app

DEFAULT_ROWS: list[dict[str, Any]] = [
    {"id": 101, "title": "Printer on floor 2 offline"},
    {"id": 102, "title": "VPN certificate expires"},
]

MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1alpha",
    "kind": "Provider",
    "metadata": {
        "name": "sql",
        "vendor": "fidonis",
        "version": "0.0.1",
        "license": "MIT",
        "contract": "v1alpha",
    },
    "spec": {
        "endpoint": {"base_path": "/v1", "auth": ["mtls"]},
        "actions": [
            {
                "name": "query",
                "version": 1,
                "title": {"en": "Query (stand-in)", "de": "Abfrage (Platzhalter)"},
                "effect": "read",
                "retry": "safe",
                "timeout": "30s",
                "input_schema": {
                    "type": "object",
                    "required": ["statement"],
                    "properties": {
                        "statement": {"type": "string"},
                        "params": {"type": "object"},
                    },
                },
                "output_schema": {
                    "type": "object",
                    "properties": {
                        "rows": {"type": "array"},
                        "row_count": {"type": "integer"},
                    },
                },
                "errors": ["invalid_input", "retryable"],
            }
        ],
    },
}
MANIFEST = with_texts(MANIFEST)


class RecordingSink:
    """Records each ``query`` call under ``directory/calls`` and answers fixed rows."""

    def __init__(self, directory: Path, rows_file: Path | None = None) -> None:
        self.calls = directory / "calls"
        self.rows_file = rows_file

    def _rows(self) -> list[Any]:
        if self.rows_file is not None and self.rows_file.is_file():
            rows: list[Any] = json.loads(self.rows_file.read_text("utf-8"))
            return rows
        return DEFAULT_ROWS

    def query(self, data: Any, key: str, context: dict[str, Any] | None = None) -> dict[str, Any]:
        if not (isinstance(data, dict) and isinstance(data.get("statement"), str)):
            raise ActionFailure("invalid_input", "statement is required")
        params = data.get("params", {})
        if not isinstance(params, dict):
            raise ActionFailure("invalid_input", "params must be an object")
        self.calls.mkdir(parents=True, exist_ok=True)
        path = self.calls / (hashlib.sha256(key.encode("utf-8")).hexdigest() + ".json")
        if path.exists():
            record: dict[str, Any] = json.loads(path.read_text("utf-8"))
            record["calls"] += 1
        else:
            rows = self._rows()
            record = {
                "key": key,
                "statement": data["statement"],
                "params": params,
                "first_ns": time.time_ns(),
                "calls": 1,
                "answer": {"rows": rows, "row_count": len(rows)},
            }
        if context is not None:
            # Evidence of the verified context assertion (ADR 0056): who acted
            # as which release and with which scope; no token is written.
            record["context"] = {
                k: context.get(k) for k in ("aud", "act", "ty_scope", "ty_tenant", "iat", "exp")
            }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record), "utf-8")
        os.replace(tmp, path)
        answer: dict[str, Any] = record["answer"]
        return answer


def create_app(
    directory: Path,
    rows_file: Path | None = None,
    *,
    context: ContextVerifier | None = None,
    context_mode: str = "enforce",
) -> Starlette:
    sink = RecordingSink(directory, rows_file)

    async def query(data: Any, call: dict[str, Any]) -> Any:
        return sink.query(data, str(call["idempotency_key"]), call.get("context"))

    async def check(_connection: dict[str, Any]) -> None:
        return None

    return provider_app(
        MANIFEST,
        actions={"query": query},
        check=check,
        context=context,
        context_mode=context_mode,
    )
