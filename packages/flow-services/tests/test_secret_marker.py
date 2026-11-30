"""A secret with a known marker value shows up nowhere (FLO-53-A2, FLO-53-A3,
PLT-65-A1).

A connection gets a secret whose value is a marker. Then every read operation
of the API is called with every realm role, every export is fetched, the whole
database is read row by row and the log of the process is searched: the marker
is in none of them, neither as text nor in the encodings a dump would show.

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import base64
import itertools
import logging
import re
import uuid

import pytest
from api_support import HELLO, ApiRig, api_rig, auth
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from engine_support import dsn, run  # noqa: F401

from papaia_flow_services.api import OPERATIONS, PREFIX
from papaia_flow_services.commands import LocalControl

MARKER = "MARKER-flow-secret-0f3b9c5e-not-a-credential"
ROLES = (
    "flow-user",
    "flow-author",
    "flow-reviewer",
    "flow-operator",
    "flow-auditor",
    "flow-admin",
)
EXPORTS = (
    "/workflows/hello/export",
    "/workflows/hello/bundle",
    "/exports/records-of-processing",
    "/export-key",
    "/connections",
    "/connections/crm",
    "/connections/crm/secrets",
)
CRM = {
    "name": "crm",
    "contract": "sql@1",
    "provider": "sql",
    "effect": "read",
    "hosts": ["db1.internal:5432"],
    "scope": ["crm.customers"],
    "data_class": "internal",
}
_PARAM = re.compile(r"{(\w+)}")
SERVER_ERROR = 500


def _forms(value: str) -> tuple[str, ...]:
    """The marker as text and as a dump or an export would encode it."""
    raw = value.encode()
    return (
        value,
        raw.hex(),
        base64.b64encode(raw).decode(),
        base64.urlsafe_b64encode(raw).decode(),
    )


def _clean(text: str) -> bool:
    lowered = text.lower()
    return not any(form.lower() in lowered for form in _forms(MARKER))


async def _connection_with_marker(r: ApiRig) -> None:
    created = await r.http.post(
        PREFIX + "/connections",
        json=CRM,
        headers=auth("flow-admin", sub="adm1", key=str(uuid.uuid4())),
    )
    assert created.status_code == 201, created.text  # noqa: PLR2004
    for slot, sub, role in (("admin", "adm2", "flow-admin"), ("data_owner", "dob", "flow-user")):
        if slot in created.json()["slots"]:
            decided = await r.http.post(
                f"{PREFIX}/connections/crm/versions/{created.json()['version']}/decision",
                json={"slot": slot, "decision": "approve", "reason": "checked"},
                headers=auth(role, sub=sub, key=str(uuid.uuid4())),
            )
            assert decided.status_code == 200, decided.text  # noqa: PLR2004
    put = await r.http.post(
        f"{PREFIX}/connections/crm/secrets",
        json={"name": "password", "value": MARKER},
        headers=auth("flow-admin", sub="adm1", key=str(uuid.uuid4())),
    )
    assert put.status_code == 200, put.text  # noqa: PLR2004
    assert _clean(put.text)


def _paths(run_id: int) -> list[str]:
    """Every GET operation, its path parameters filled with what exists."""
    known = {"name": ("hello", "crm"), "run_id": (str(run_id),), "release_id": ("1",)}
    found: list[str] = []
    for op in OPERATIONS:
        if op.method != "GET":
            continue
        names = _PARAM.findall(op.path)
        for values in itertools.product(*(known.get(name, ("1",)) for name in names)):
            found.append(op.path.format(**dict(zip(names, values, strict=True))))
    return found


async def _database_text(r: ApiRig) -> list[tuple[str, str]]:
    tables = await r.env.pool.fetch(
        "SELECT schemaname, tablename FROM pg_tables"
        " WHERE schemaname NOT IN ('pg_catalog', 'information_schema')"
    )
    rows: list[tuple[str, str]] = []
    for table in tables:
        # Identifiers come from the catalogue of the database, quoted by it.
        name = await r.env.pool.fetchval(
            "SELECT format('%I.%I', $1::text, $2::text)", table["schemaname"], table["tablename"]
        )
        dump = await r.env.pool.fetch(f"SELECT row_to_json(t)::text AS line FROM {name} AS t")  # noqa: S608
        rows += [(name, row["line"]) for row in dump]
    return rows


def test_the_marker_of_a_secret_is_in_no_answer_export_dump_or_log(
    dsn: str,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def body() -> None:
        async with api_rig(dsn, shipped=("sql",)) as r:
            control = r.api.control
            assert isinstance(control, LocalControl)
            control.export_key = Ed25519PrivateKey.generate()  # signed bundles (ADR 0114)
            await _connection_with_marker(r)
            await r.apply(HELLO)
            run_id = await r.start()
            # The store holds the value: the search below is not vacuous.
            secret = await r.api.control.secrets.read("crm", "password")  # type: ignore[attr-defined]
            assert secret.value == MARKER
            assert _clean(repr(secret))
            assert _clean(str(secret))

            paths = _paths(run_id)
            assert {PREFIX + p for p in EXPORTS} <= {PREFIX + p for p in paths}
            answered = 0
            for path, role in itertools.product(paths, ROLES):
                answer = await r.http.get(PREFIX + path, headers=auth(role, sub="adm1"))
                assert answer.status_code < SERVER_ERROR, (path, role, answer.text)
                assert _clean(answer.text), (path, role)
                assert _clean(str(answer.headers)), (path, role)
                answered += answer.status_code == 200  # noqa: PLR2004
            assert answered > len(ROLES)

            # Every export is really produced for at least one role.
            for export in EXPORTS:
                answers = [
                    await r.http.get(PREFIX + export, headers=auth(role, sub="adm1"))
                    for role in ROLES
                ]
                produced = [a for a in answers if a.status_code == 200]  # noqa: PLR2004
                assert produced, (export, [a.status_code for a in answers])
                assert all(_clean(a.text) for a in produced), export
            shown = await r.http.get(
                PREFIX + "/connections/crm", headers=auth("flow-admin", sub="adm1")
            )
            assert CRM["hosts"][0] in shown.text  # control: the answer is the connection

            rows = await _database_text(r)
            assert any(name == "flow_secrets.secret_values" for name, _ in rows)
            # Control: the search does find what is stored in the clear.
            assert any(CRM["hosts"][0] in line for _, line in rows)
            leaked = sorted({name for name, line in rows if not _clean(line)})
            assert leaked == []

    with caplog.at_level(logging.DEBUG):
        run(body())
    assert _clean(caplog.text)
