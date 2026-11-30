"""The preference of the core reaches the notifier in the stack (FL-25,
FLO-38-A1/A2, PLT-84; ADR 0153).

Pure tests without a database. The environment is the one the add-on bundle
gives flow-control; ``prefs`` is a stand-in (``httpx.MockTransport``) and the
connection a recorder of the rows the notifier writes. The key of the
service account ``svc-flow-notify`` comes from the core and is kept apart
from the keys of the service identities of workflows.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from papaia_flow_services import connected_services, wiring
from papaia_flow_services.exchange import (
    KeycloakExchange,
    load_identity_keys,
    public_thumbprint,
)
from papaia_flow_services.notifications import Message, Notifications
from papaia_flow_services.pki_cli import idp_account, idp_identity, main

ADDON = Path(__file__).resolve().parents[3] / "deploy" / "papaia-addon"
COMPOSE = yaml.safe_load((ADDON / "docker-compose.yml").read_text(encoding="utf-8"))
ACCOUNT = "svc-flow-notify"
# Tuesday, 24 November 2026, 10:00 in Berlin: outside Anna's quiet hours.
TUESDAY_10 = dt.datetime(2026, 11, 24, 9, 0, tzinfo=dt.UTC)


def _stack_env(service: str) -> dict[str, str]:
    """The environment of a service of the bundle with an empty .env: each
    ``${VAR:-default}`` resolves to its default."""
    out = {}
    for key, value in COMPOSE["services"][service]["environment"].items():
        if isinstance(value, str):
            found = re.fullmatch(r"\$\{[A-Z0-9_]+:?-([^}]*)\}", value)
            out[key] = found[1] if found else value
    return out


def _pem(curve: ec.EllipticCurve | None = None) -> bytes:
    return ec.generate_private_key(curve or ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def _answer(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "preferred_channel": "mail",
        "fallback_channel": "chat_window",
        "fallback_after": 10,
        "quiet_hours": {
            "enabled": True,
            "start": "20:00",
            "end": "07:00",
            "days": ["mo", "di", "mi", "do", "fr"],
        },
        "time_zone": "Europe/Berlin",
    }
    body.update(over)
    return body


# -- the key of the account ----------------------------------------------------------------


def test_the_key_of_the_core_account_is_taken_with_the_kid_of_the_core(tmp_path: Path) -> None:
    """The core registers the public key under its RFC 7638 thumbprint; the
    client assertion of Flow names the same kid."""
    source = tmp_path / "core" / "private-key.pem"
    source.parent.mkdir()
    source.write_bytes(_pem())
    out = tmp_path / "idp-notify"
    assert idp_account(out, ACCOUNT, source)
    found = load_identity_keys(out)
    assert set(found) == {ACCOUNT}
    assert found[ACCOUNT].kid == public_thumbprint(found[ACCOUNT].key)
    assert (out / f"{ACCOUNT}.pem").stat().st_mode & 0o777 == 0o600
    assert "d" not in json.loads((out / f"{ACCOUNT}-jwks.json").read_text())["keys"][0]
    # After a rotation by the core the next start takes the new key.
    old = found[ACCOUNT].kid
    source.write_bytes(_pem())
    assert idp_account(out, ACCOUNT, source)
    assert load_identity_keys(out)[ACCOUNT].kid != old


def test_without_a_key_of_the_core_no_old_copy_is_left(tmp_path: Path) -> None:
    source = tmp_path / "private-key.pem"
    source.write_bytes(_pem())
    out = tmp_path / "idp-notify"
    assert idp_account(out, ACCOUNT, source)
    source.unlink()
    assert not idp_account(out, ACCOUNT, source)
    assert list(out.iterdir()) == []


@pytest.mark.parametrize("name", ["../x", "flow-engine", "svc-flow", "Svc-flow-notify", ""])
def test_only_an_account_name_of_the_core_is_taken(tmp_path: Path, name: str) -> None:
    source = tmp_path / "private-key.pem"
    source.write_bytes(_pem())
    with pytest.raises(ValueError, match="account"):
        idp_account(tmp_path / "out", name, source)


def test_a_key_other_than_p256_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "private-key.pem"
    source.write_bytes(_pem(ec.SECP384R1()))
    with pytest.raises(ValueError, match="P-256"):
        idp_account(tmp_path / "out", ACCOUNT, source)
    assert not (tmp_path / "out" / f"{ACCOUNT}.pem").exists()


def test_the_command_line_names_what_it_did(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "private-key.pem"
    source.write_bytes(_pem())
    out = tmp_path / "out"
    assert main(["idp-account", ACCOUNT, "--from", str(source), "--out", str(out)]) == 0
    source.unlink()
    assert main(["idp-account", ACCOUNT, "--from", str(source), "--out", str(out)]) == 0
    assert capsys.readouterr().out.split() == ["written", "absent"]


# -- the token source of the reader --------------------------------------------------------


async def _no_key(_kid: str) -> None:
    return None


def _exchange(tmp_path: Path) -> KeycloakExchange:
    idp_identity(tmp_path / "identities", "svc-flow-events")
    return KeycloakExchange(
        token_url="https://keycloak:8443/realms/papaia/protocol/openid-connect/token",
        issuer="https://id.example/realms/papaia",
        client_id="flow-engine",
        client_key=ec.generate_private_key(ec.SECP256R1()),
        kid="flow-idp-1",
        keys=_no_key,
        http=httpx.AsyncClient(),
        identity_keys=load_identity_keys(tmp_path / "identities"),
    )


def _notify_keys(tmp_path: Path) -> Path:
    source = tmp_path / "private-key.pem"
    source.write_bytes(_pem())
    out = tmp_path / "idp-notify"
    idp_account(out, ACCOUNT, source)
    return out


def test_the_reader_signs_in_with_the_notify_key_only(tmp_path: Path) -> None:
    """No workflow acts as svc-flow-notify: its key is not among the
    identities of the steps, and the reader's source knows only it."""
    steps = _exchange(tmp_path)
    env = {"FLOW_PREFS_URL": "http://prefs:8080", "FLOW_PREFS_IDENTITY_KEYS": ""}
    env["FLOW_PREFS_IDENTITY_KEYS"] = str(_notify_keys(tmp_path))
    source = wiring.notify_tokens(env, steps)
    assert isinstance(source, KeycloakExchange)
    assert set(source.identity_keys) == {ACCOUNT}
    assert ACCOUNT not in steps.identity_keys
    assert (source.token_url, source.client_id, source.http) == (
        steps.token_url,
        steps.client_id,
        steps.http,
    )


def test_a_notify_key_shared_with_another_identity_is_refused(tmp_path: Path) -> None:
    steps = _exchange(tmp_path)
    folder = tmp_path / "idp-notify"
    folder.mkdir()
    shared = (tmp_path / "identities" / "svc-flow-events.pem").read_bytes()
    (tmp_path / "private-key.pem").write_bytes(shared)
    idp_account(folder, ACCOUNT, tmp_path / "private-key.pem")
    env = {"FLOW_PREFS_URL": "http://prefs:8080", "FLOW_PREFS_IDENTITY_KEYS": str(folder)}
    with pytest.raises(ValueError, match="shares"):
        wiring.notify_tokens(env, steps)


def test_a_notify_folder_holds_the_account_and_nothing_else(tmp_path: Path) -> None:
    folder = _notify_keys(tmp_path)
    idp_identity(folder, "svc-flow-sales")
    env = {"FLOW_PREFS_URL": "http://prefs:8080", "FLOW_PREFS_IDENTITY_KEYS": str(folder)}
    with pytest.raises(ValueError, match="svc-flow-notify"):
        wiring.notify_tokens(env, _exchange(tmp_path))


def test_the_notify_folder_needs_the_token_exchange_of_the_platform(tmp_path: Path) -> None:
    env = {"FLOW_PREFS_URL": "http://prefs:8080", "FLOW_PREFS_IDENTITY_KEYS": ""}
    env["FLOW_PREFS_IDENTITY_KEYS"] = str(_notify_keys(tmp_path))
    with pytest.raises(ValueError, match="FLOW_PREFS_IDENTITY_KEYS"):
        wiring.notify_tokens(env, Tokens())


def test_without_the_notify_folder_the_source_of_the_steps_is_used(tmp_path: Path) -> None:
    """Outside the bundle (development, another identity provider) the
    service identities of the steps carry the account, as before."""
    steps = _exchange(tmp_path)
    assert wiring.notify_tokens({"FLOW_PREFS_URL": "http://prefs:8080"}, steps) is steps


def test_a_missing_key_leaves_the_reader_without_a_token(tmp_path: Path) -> None:
    """The core has not made the key yet: every read fails closed and the
    defaults apply, as with prefs down."""
    folder = tmp_path / "idp-notify"
    folder.mkdir()
    env = {"FLOW_PREFS_URL": "http://prefs:8080", "FLOW_PREFS_IDENTITY_KEYS": str(folder)}
    source = wiring.notify_tokens(env, _exchange(tmp_path))
    assert isinstance(source, KeycloakExchange) and dict(source.identity_keys) == {}


# -- the notifier with a stand-in prefs ----------------------------------------------------


class Tokens:
    """Stand-in token source: records who asks for which audience."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []

    async def for_caller(self, *_: Any, **__: Any) -> Any:
        raise AssertionError("the reader never acts for a person")

    async def for_service(self, identity: str, audience: str) -> Any:
        self.asked.append((identity, audience))

        class Token:
            token = "service-token"
            expires = time.time() + 300

        return Token()


class Prefs:
    def __init__(self, body: object) -> None:
        self.body = body
        self.calls: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        return httpx.Response(200, json=self.body)


class Recorder:
    """The connection of the notifier: keeps each delivery it inserts."""

    def __init__(self) -> None:
        self.deliveries: list[dict[str, Any]] = []
        self.warnings: list[Any] = []

    async def execute(self, sql: str, *args: Any) -> None:
        if "SET warnings" in sql:
            self.warnings.append(args[1])
        elif "INSERT INTO flow_api.notification_deliveries" in sql:
            self.deliveries.append({"channel": args[2], "state": "sent", "due": args[5]})

    async def fetchval(self, sql: str, *args: Any) -> Any:
        if sql.startswith("SELECT mail"):
            return "ben@example.org"
        assert "RETURNING id" in sql, sql
        self.deliveries.append(
            {"channel": args[2], "state": args[4], "due": args[5], "fallback_of": args[8]}
        )
        return len(self.deliveries)

    async def fetchrow(self, *_: Any) -> None:
        raise AssertionError("Flow's own preferences are not read in the stack")


OUTBOUND = [
    {"name": "assistant", "kind": "webhook", "max_data_class": "internal", "external": False},
    {"name": "mail", "kind": "mail", "max_data_class": "internal", "external": False},
]


def _approval() -> Message:
    return Message(
        dedup_key="r1:approve",
        kind="approval",
        run_id=1,
        step="approve",
        workflow="leave-request",
        folder="hr",
        started_by="P-anna",
        data_class="internal",
        urgency="action",
        persons=["P-ben"],
        groups=[],
        approval_task=7,
    )


def _deliver(body: object, outbound: list[dict[str, Any]]) -> tuple[Recorder, Tokens, Prefs]:
    """One approval for Ben through the notifier wired as in the stack."""
    env = _stack_env("flow-control")
    tokens, prefs, con = Tokens(), Prefs(body), Recorder()
    http = httpx.AsyncClient(transport=httpx.MockTransport(prefs))
    reader = wiring.prefs_reader(env, tokens, http=http)
    assert reader is not None, "the bundle gives flow-control the address of prefs"
    outbox = Notifications(None, prefs=reader, conversation_channel="assistant")

    async def run() -> None:
        await outbox._deliveries(con, 1, "P-ben", _approval(), outbound, TUESDAY_10)  # noqa: SLF001
        await reader.aclose()

    asyncio.run(run())
    return con, tokens, prefs


def test_ben_prefers_mail_and_gets_a_mail_first() -> None:
    """FLO-38-A1: the preference from the core decides; the task list has the
    entry at once, the mail is due now, the assistant only as the fallback."""
    con, tokens, prefs = _deliver(_answer(), OUTBOUND)
    assert str(prefs.calls[0].url) == "http://prefs:8080/api/v1/preferences/P-ben"
    assert tokens.asked == [(ACCOUNT, "papaia-prefs")]
    assert [(d["channel"], d["due"]) for d in con.deliveries] == [
        ("tasklist", TUESDAY_10),
        ("mail", TUESDAY_10),
        ("assistant", TUESDAY_10 + dt.timedelta(minutes=10)),
    ]
    assert con.deliveries[2]["fallback_of"] == 2


def test_ben_prefers_the_assistant_and_gets_no_mail() -> None:
    """FLO-38-A2: nothing changed in Flow; the next approval goes to the assistant."""
    con, _, _ = _deliver(
        _answer(preferred_channel="chat_window", fallback_channel="none"), OUTBOUND
    )
    assert [d["channel"] for d in con.deliveries] == ["tasklist", "assistant"]


def test_a_switched_off_channel_hands_over_to_the_fallback_at_once() -> None:
    """The mail channel of the installation is off: the fallback is due now,
    with the reason in the warnings of the message."""
    con, _, _ = _deliver(_answer(), [c for c in OUTBOUND if c["name"] != "mail"])
    assert [(d["channel"], d["due"]) for d in con.deliveries] == [
        ("tasklist", TUESDAY_10),
        ("assistant", TUESDAY_10),
    ]
    assert con.warnings == [[{"code": "preferred_unavailable"}]]


def test_without_an_answer_of_prefs_the_defaults_apply() -> None:
    con, _, _ = _deliver({"preferred_channel": "mail"}, OUTBOUND)
    # A person who never saved: the assistant first, mail after 10 minutes.
    assert [d["channel"] for d in con.deliveries] == ["tasklist", "assistant", "mail"]


# -- the status in GET /services -----------------------------------------------------------


def test_the_stack_shows_whether_the_preference_comes_from_the_core() -> None:
    report = connected_services.report(stack=True, model_gateway=True, prefs=True)
    assert report == {
        "mode": "suite",
        "services": [
            {
                "id": "prefs",
                "name": {"de": "Benachrichtigungsvorliebe", "en": "Notification preference"},
                "state": "connected",
                "text": {
                    "de": "Benachrichtigungsvorliebe: Angebunden",
                    "en": "Notification preference: Connected",
                },
            }
        ],
    }


def test_without_prefs_the_stack_says_the_defaults_apply() -> None:
    (line,) = connected_services.report(stack=True, model_gateway=True, prefs=False)["services"]
    assert line["state"] == "absent"
    assert line["text"] == {
        "de": "Benachrichtigungsvorliebe: Nicht vorhanden; es gelten die Voreinstellungen",
        "en": "Notification preference: Not present; the defaults apply",
    }
