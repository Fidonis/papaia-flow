"""An address of the platform catalog is called direct (ADR 0198, amendment):
the bridge sends the call of a REST action of a catalog link to the service
of its add-on with the platform CA and without the proxy of the environment,
and writes one line per call. An address from ``FLOW_LINK_SERVERS`` or a
declared ``base_url`` keeps the client that follows the proxy of the
environment. Handshakes against a local TLS server with throw-away
certificates, as in ``test_link_platform_ca_tls``."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_link_platform_ca_tls import ADDON, Ca, _server

from papaia_flow_services import provider_host

DEAD_PROXY = "http://127.0.0.1:9"
SECRET_TOKEN = "run-token-that-must-not-be-logged"
ACTION = {
    "name": "list_items",
    "version": 1,
    "title": {"de": "Einträge", "en": "Items"},
    "via": "rest",
    "server": "kb-api",
    "method": "GET",
    "path": "/documents",
    "identity": "service",
    "audience": "papaia-kb",
    "effect": "read",
    "retry": "safe",
    "input_schema": {"type": "object", "additionalProperties": False},
    "output_schema": {"type": "object"},
    "data_class_max": "internal",
}


@pytest.fixture(autouse=True)
def _proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every other address leaves through the proxy; nothing listens there."""
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", DEAD_PROXY)


def _env(
    tmp_path: Path, ca: str | None, servers: str = "", peer: str = "localhost"
) -> dict[str, str]:
    approved = tmp_path / "declaration.json"
    approved.write_text(
        json.dumps(
            {
                "version": "1.0.0",
                "declaration": {
                    "api": 1,
                    "source": f"urn:papaia:addon:{ADDON}",
                    "actions": [ACTION],
                },
            }
        ),
        "utf-8",
    )
    env = {
        "FLOW_LINK_ADDON": ADDON,
        "FLOW_LINK_DECLARATION": str(approved),
        "FLOW_CONTEXT_MODE": "off",
        "FLOW_LINK_SERVERS": servers,
        "FLOW_LINK_DIRECT_PEER": peer,
    }
    if ca is not None:
        env[provider_host.LINK_PLATFORM_CA_ENV] = ca
    return env


async def _call(app: Any, address: str | None, execution: str = "x-42") -> dict[str, Any]:
    deadline = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=20)
    call: dict[str, Any] = {
        "execution_id": execution,
        "idempotency_key": "k-1",
        "deadline": deadline.isoformat(),
        "input": {},
    }
    if address is not None:
        call["address"] = address
    headers = {"Idempotency-Key": "k-1", "Authorization": "Bearer " + SECRET_TOKEN}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bridge"
    ) as http:
        answer = await http.post("/v1/actions/list_items", json=call, headers=headers)
    body: dict[str, Any] = answer.json()
    return body


def _run(
    tmp_path: Path,
    served_by: Ca,
    trusted: str | None,
    *,
    name: str = "localhost",
    operator: bool = False,
    peer: str = "localhost",
    execution: str = "x-42",
) -> tuple[dict[str, Any], list[bytes]]:
    async def go() -> tuple[dict[str, Any], list[bytes]]:
        server, port, heads = await _server(served_by, name)
        async with server:
            address = f"https://localhost:{port}"
            env = _env(tmp_path, trusted, f"kb-api={address}" if operator else "", peer)
            app = provider_host.link_app(env)
            return await _call(app, None if operator else address, execution), heads

    return asyncio.run(go())


def test_an_address_of_the_catalog_is_called_direct_past_the_proxy(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    platform = Ca(tmp_path, "platform-ca")
    with caplog.at_level(logging.INFO, logger="flow.link-bridge"):
        answer, heads = _run(tmp_path, platform, str(platform.bundle))
    assert answer["status"] == "succeeded", answer
    (head,) = heads
    assert head.startswith(b"GET /documents ")
    assert SECRET_TOKEN.encode() in head
    (line,) = [r.getMessage() for r in caplog.records if r.name == "flow.link-bridge"]
    fields = json.loads(line)
    assert fields["event"] == "link_direct"
    assert fields["target"].startswith("localhost:")
    assert (fields["correlation"], fields["outcome"], fields["status"]) == ("x-42", "ok", 200)
    assert fields["received"] > 0 and fields["sent"] == 0
    # No token and no body in the line.
    assert SECRET_TOKEN not in line and "documents" not in line


def test_an_address_of_the_operator_keeps_the_proxy_of_the_environment(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Today's behaviour: an address in ``FLOW_LINK_SERVERS`` that is a single
    service name is called with the platform CA and the proxy of the
    environment; without NO_PROXY for it the call goes to the proxy and never
    reaches the service. It writes no direct line."""
    platform = Ca(tmp_path, "platform-ca")
    with caplog.at_level(logging.INFO, logger="flow.link-bridge"):
        answer, heads = _run(tmp_path, platform, str(platform.bundle), operator=True)
    assert answer["status"] != "succeeded"
    assert heads == []
    assert not [r for r in caplog.records if r.name == "flow.link-bridge"]


def test_a_certificate_of_another_ca_is_refused_and_nothing_is_sent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    platform = Ca(tmp_path, "platform-ca")
    other = Ca(tmp_path, "other-ca")
    with caplog.at_level(logging.INFO, logger="flow.link-bridge"):
        answer, heads = _run(tmp_path, other, str(platform.bundle))
    assert answer["error"]["class"] == "permanent"
    assert answer["error"]["message"].startswith("tls:")
    assert heads == []
    (line,) = [r.getMessage() for r in caplog.records if r.name == "flow.link-bridge"]
    assert json.loads(line)["outcome"] == "permanent"


def test_a_certificate_for_another_name_is_refused_and_nothing_is_sent(tmp_path: Path) -> None:
    platform = Ca(tmp_path, "platform-ca")
    answer, heads = _run(tmp_path, platform, str(platform.bundle), name="someone-else")
    assert answer["error"]["class"] == "permanent"
    assert answer["error"]["message"].startswith("tls:")
    assert heads == []


def test_without_the_platform_ca_the_catalog_address_gets_no_call(tmp_path: Path) -> None:
    platform = Ca(tmp_path, "platform-ca")
    answer, heads = _run(tmp_path, platform, None)
    assert answer["error"]["class"] == "permanent"
    assert answer["error"]["message"].startswith("tls:")
    assert "FLOW_LINK_PLATFORM_CA" in answer["error"]["message"]
    assert heads == []


@pytest.mark.parametrize("peer", ["", "someone-else"], ids=["unset", "another name"])
def test_only_the_expected_service_is_called_direct(
    peer: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """One bridge serves one add-on: a catalog address whose host is not the
    service named in FLOW_LINK_DIRECT_PEER (or any address while it is unset)
    keeps the client that follows the proxy. Without NO_PROXY for the name the
    call goes to the proxy and never reaches the service: the step fails as
    not connected (``retryable``), and nothing is sent to the address."""
    platform = Ca(tmp_path, "platform-ca")
    with caplog.at_level(logging.INFO, logger="flow.link-bridge"):
        answer, heads = _run(tmp_path, platform, str(platform.bundle), peer=peer)
    assert answer["status"] != "succeeded"
    assert answer["error"]["class"] == "retryable"
    assert heads == []
    assert not [r for r in caplog.records if r.name == "flow.link-bridge"]


def test_the_expected_service_is_compared_exactly(tmp_path: Path) -> None:
    platform = Ca(tmp_path, "platform-ca")
    answer, heads = _run(tmp_path, platform, str(platform.bundle), peer="local")
    assert answer["status"] != "succeeded"
    assert heads == []


def test_the_correlation_id_in_the_line_is_cut(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    platform = Ca(tmp_path, "platform-ca")
    with caplog.at_level(logging.INFO, logger="flow.link-bridge"):
        answer, _ = _run(tmp_path, platform, str(platform.bundle), execution="x" * 300)
    assert answer["status"] == "succeeded", answer
    (line,) = [r.getMessage() for r in caplog.records if r.name == "flow.link-bridge"]
    assert json.loads(line)["correlation"] == "x" * 128
