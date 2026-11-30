"""``sql`` with ``verify-full`` through a forward of flow-egress (ADR 0090).

The certificate is checked against ``host``, the server's own name, while
the provider dials ``via``. With ``FLOW_SQL_TLS_TEST=<host:port>`` the test
runs against a PostgreSQL server with TLS for ``db.test`` (CA in
``FLOW_SQL_TLS_CA``, user ``flow_tls``, password ``FLOW_SQL_TLS_PASSWORD``,
database ``flow_tls``).
"""

from __future__ import annotations

import asyncio
import os
import ssl
from pathlib import Path
from typing import Any

import pytest

from papaia_flow_providers import sql
from papaia_flow_sdk import ActionFailure

ENV = os.environ.get("FLOW_SQL_TLS_TEST", "")


def test_verify_full_checks_the_server_name_not_the_dialled_address() -> None:
    seen: dict[str, Any] = {}

    async def connect(**kw: Any) -> Any:
        seen.update(kw)
        return object()

    config = {
        "host": "db.example.com",
        "port": 5432,
        "via": "10.231.27.10:15432",
        "database": "d",
        "user": "u",
    }
    provider = sql.SqlProvider(connect)
    asyncio.run(provider._open({"config": config, "secrets": {"password": "p"}}, 5.0))
    assert (seen["host"], seen["port"]) == ("10.231.27.10", 15432)
    context = seen["ssl"]
    assert isinstance(context, sql.NamedContext)
    assert context.server_name == "db.example.com"
    assert context.check_hostname
    assert context.verify_mode == ssl.CERT_REQUIRED
    # The name goes into the handshake whatever name the driver passes.
    obj = context.wrap_bio(ssl.MemoryBIO(), ssl.MemoryBIO(), server_hostname="10.231.27.10")
    assert obj.server_hostname == "db.example.com"
    with pytest.raises(ActionFailure):
        sql._dial({"host": "h", "via": "nowhere"})
    with pytest.raises(ActionFailure):
        sql._ssl({"host": "h", "tls_ca": "no pem"})


@pytest.mark.parametrize("mode", ["disable", "require"])
def test_kritis_refuses_tls_without_verification(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ADR 0110: under the security profile kritis only verify-full is accepted.
    assert sql._ssl({"host": "h", "tls": mode}) is not None
    monkeypatch.setenv("FLOW_SECURITY_PROFILE", "kritis")
    with pytest.raises(ActionFailure, match="kritis"):
        sql._ssl({"host": "h", "tls": mode})
    assert isinstance(sql._ssl({"host": "h"}), sql.NamedContext)


def _config(**kw: Any) -> dict[str, Any]:
    address, _, port = ENV.rpartition(":")
    return {
        "host": "db.test",
        "port": 5432,
        "via": f"{address}:{port}",
        "database": "flow_tls",
        "user": "flow_tls",
        "tables": ["tls_probe"],
        "tls_ca": Path(os.environ.get("FLOW_SQL_TLS_CA", "/dev/null")).read_text(),
        **kw,
    }


def _run(config: dict[str, Any]) -> Any:
    call = {
        "connection": {
            "config": config,
            "secrets": {"password": os.environ.get("FLOW_SQL_TLS_PASSWORD", "")},
        }
    }
    data = {"statement": "SELECT 1 AS one"}
    return asyncio.run(sql.SqlProvider().run("query", data, call, 10.0))


@pytest.mark.skipif(not ENV, reason="FLOW_SQL_TLS_TEST not set")
def test_verify_full_through_a_forward_against_a_tls_server() -> None:
    try:
        out = _run(_config())
    except ActionFailure as failure:
        pytest.fail(f"{failure.error_class}: {failure}")
    assert out["rows"] == [{"one": 1}]
    with pytest.raises(ActionFailure) as exc:
        _run(_config(host="other.test"))
    assert exc.value.error_class == "permanent"
    with pytest.raises(ActionFailure) as exc:
        _run(_config(tls_ca=None))  # unknown CA
    assert exc.value.error_class == "permanent"
