"""The smoke action of the add-on bundle (FLOW-088; FLO-20-A1 to A3, FLO-44-A1).

``flow-smoke`` runs the list of ``flowctl smoke`` against the addresses of
the stack. Here it runs against stand-ins of the network, of the two helpers
(their own tests are those of the standalone edition) and of the chain
check: the list and its order, the protocol line, the exit code, what
depends on what, the check accounts and their file, and that no password
reaches any output.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from papaia_flow_services import addon_smoke

ORDER = [
    "services",
    "readiness",
    "api-without-token",
    "check-persons",
    "code-sign-in",
    "example",
    "webhook-without-token",
    "schedule-without-sa",
    "self-approval",
    "chain",
    "inventory",
]
NAMES = ["check-a", "check-b", "check-c"]
PASSWORDS = ["pw-a-of-the-test-1", "pw-b-of-the-test-2", "pw-c-of-the-test-3"]
ISSUER = "https://auth.example.com/realms/papaia"
REPO = Path(__file__).resolve().parents[3]
# The helpers of the smoke test as the image carries them under /opt/flow-smoke.
HELPERS = REPO / "deploy" / "flow-smoke"


@dataclass
class FakeNet:
    """flow-api, the database and the link to the identity provider."""

    database_up: bool = True
    issuer: str = ISSUER
    asked: list[tuple[str, str | None, str | None]] = field(default_factory=list)

    def get(self, url: str, trust: str | None, host: str | None = None) -> tuple[int, str]:
        self.asked.append((url, trust, host))
        if url == "https://flow-api:8444/healthz":
            return 200, '{"status": "ok"}'
        if url == "https://flow-api:8444/readyz":
            if self.database_up:
                return 200, '{"status": "ready", "checks": {"database": "ok"}}'
            return 503, '{"status": "not_ready", "checks": {"database": "failed"}}'
        if url == "https://keycloak:8443/realms/papaia/.well-known/openid-configuration":
            return 200, json.dumps({"issuer": self.issuer})
        if url == "https://flow-api:8444/api/v1/workflows":
            return 401, '{"code": "FLOW-AUTH-MISSING"}'
        return 0, ""

    def connect(self, host: str, port: int) -> bool:
        if (host, port) == ("flow-db", 5432):
            return self.database_up
        return (host, port) == ("keycloak", 8443)


FLOW_OK = {
    "example": ("passed", "run 101"),
    "webhook-without-token": ("passed", "401"),
    "schedule-without-sa": ("passed", "FLOW-SCHEDULE-NO-SA"),
    "self-approval": ("passed", "FLOW-ACCESS-OWN-WORK, FLOW-APPROVAL-SELF"),
    "inventory": ("passed", "persons 4→4, workflows 2→2, connections 1→1"),
}


@dataclass
class FakeHelpers:
    """sign_in.py and smoke_flow.py as the action calls them."""

    results: dict[str, tuple[str, str]] = field(default_factory=lambda: dict(FLOW_OK))
    refuse: str = ""
    # (code, word) of every sign-in when set: a failure of the helper.
    failure: tuple[int, str] | None = None
    signed: list[tuple[str, str]] = field(default_factory=list)
    flows: list[list[tuple[str, str]]] = field(default_factory=list)

    def sign_in(self, user: str, password: str) -> tuple[int, str]:
        self.signed.append((user, password))
        if self.failure is not None:
            return self.failure
        return (3, "wrong-password") if user == self.refuse else (0, "signed-in")

    def flow(self, accounts: Sequence[tuple[str, str]]) -> dict[str, tuple[str, str]]:
        self.flows.append(list(accounts))
        return self.results

    @property
    def calls(self) -> list[object]:
        return [*self.signed, *self.flows]


class MovedNet(FakeNet):
    """flow-api at an address where no console answers the helpers."""

    def get(self, url: str, trust: str | None, host: str | None = None) -> tuple[int, str]:
        return super().get(url.replace("https://127.0.0.1:9", "https://flow-api:8444"), None, host)


def _chain_ok(env: Mapping[str, str]) -> tuple[int, list[str]]:
    assert env["FLOW_GOVERNANCE_PUBLIC_KEY"] == "/run/flow-smoke/governance.pub"
    assert "FLOW_GOVERNANCE_KEY" not in env
    return 0, ["OK    chain: 9 entries, 1 anchor, intact"]


def _chain_down(env: Mapping[str, str]) -> tuple[int, list[str]]:
    return 2, ["ERROR chain: not checked (OSError)"]


def _accounts(tmp_path: Path, lines: Sequence[str] | None = None, mode: int = 0o600) -> Path:
    path = tmp_path / "accounts"
    shown = (
        lines if lines is not None else [f"{n}:{p}" for n, p in zip(NAMES, PASSWORDS, strict=True)]
    )
    path.write_text("".join(f"{line}\n" for line in shown))
    path.chmod(mode)
    return path


def _env(tmp_path: Path, **more: str) -> dict[str, str]:
    env = {
        "FLOW_SMOKE_API": "https://flow-api:8444",
        "FLOW_SMOKE_API_TRUST": "/run/flow-smoke/api-ca.pem",
        "FLOW_CONSOLE_URL": "https://flow.example.com",
        "FLOW_OIDC_ISSUER": ISSUER,
        "FLOW_SMOKE_IDP": "https://keycloak:8443",
        "FLOW_DSN": "postgresql://flow_owner@flow-db:5432/flow?default_transaction_read_only=on",
        "FLOW_DSN_PASSWORD_FILE": "/run/flow-smoke/db.password",
        "FLOW_GOVERNANCE_PUBLIC_KEY": "/run/flow-smoke/governance.pub",
        "FLOW_CHECK_ACCOUNTS": ",".join(NAMES),
        "FLOW_CHECK_ACCOUNTS_FILE": str(tmp_path / "accounts"),
        "FLOW_SMOKE_HELPERS": "/opt/flow-smoke",
    }
    return env | more


@dataclass
class Done:
    code: int
    out: str
    log: str

    def lines(self) -> list[dict[str, str]]:
        return [json.loads(line) for line in self.log.splitlines() if '"checkpoint"' in line]

    def results(self) -> dict[str, str]:
        return {line["checkpoint"]: line["result"] for line in self.lines()}

    def details(self) -> dict[str, str]:
        return {line["checkpoint"]: line["detail"] for line in self.lines()}


def _run(
    env: dict[str, str],
    capsys: pytest.CaptureFixture[str],
    *,
    net: FakeNet | None = None,
    helpers: FakeHelpers | None = None,
    chain: addon_smoke.Chain = _chain_ok,
) -> Done:
    code = addon_smoke.main(
        [], env, net=net or FakeNet(), helpers=helpers or FakeHelpers(), chain=chain
    )
    captured = capsys.readouterr()
    for password in PASSWORDS:
        assert password not in captured.out + captured.err
    return Done(code, captured.out, captured.err)


def test_the_full_list_passes_in_the_order_of_the_standalone_smoke(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _accounts(tmp_path)
    helpers = FakeHelpers()
    net = FakeNet()
    done = _run(_env(tmp_path), capsys, net=net, helpers=helpers)
    assert done.code == addon_smoke.EX_OK
    assert [line["checkpoint"] for line in done.lines()] == ORDER
    assert set(done.results().values()) == {"bestanden"}
    out = done.out.splitlines()
    assert out[0].startswith("Rauchtest papaia Flow ")
    assert out[1] == "bestanden        Dienste bereit"
    assert out[-1] == "Rauchtest bestanden."
    assert (
        "bestanden        Bestand unverändert: persons 4→4, workflows 2→2, connections 1→1" in out
    )
    # The protocol line of flowctl smoke: the same keys, one JSON object per line.
    first = done.lines()[0]
    assert set(first) == {"checkpoint", "title", "result", "detail", "time"}
    assert json.loads(done.log.splitlines()[0])["smoke"] == "papaia-flow-addon"
    # A, B and C sign in, then act in this order; the passwords only there.
    pairs = list(zip(NAMES, PASSWORDS, strict=True))
    assert helpers.signed == pairs
    assert helpers.flows == [pairs]
    # The issuer is asked at the link under its public name; nothing but GET.
    assert (
        "https://keycloak:8443/realms/papaia/.well-known/openid-configuration",
        None,
        "auth.example.com",
    ) in net.asked


def test_with_the_database_stopped_the_action_fails_and_names_the_checkpoint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """FLO-20-A2: exit code not 0; the affected checkpoint is named failed,
    everything that needs it is not checked, and no person acts."""
    _accounts(tmp_path)
    helpers = FakeHelpers()
    done = _run(_env(tmp_path), capsys, net=FakeNet(database_up=False), helpers=helpers)
    assert done.code == addon_smoke.EX_FAILED
    results = done.results()
    assert results["services"] == "nicht bestanden"
    assert done.details()["services"] == "flow-db"
    assert results["readiness"] == "nicht bestanden"
    assert done.details()["readiness"] == "flow-api (database)"
    assert results["api-without-token"] == "bestanden"
    for name in ORDER[3:]:
        assert results[name] == "nicht geprüft", name
    assert done.details()["check-persons"] == "hängt ab von services, readiness"
    assert "nicht bestanden  Dienste bereit: flow-db" in done.out.splitlines()
    assert done.out.splitlines()[-1] == "Rauchtest nicht bestanden: 10 Prüfpunkt(e)."
    assert helpers.calls == []


def test_without_the_answer_the_person_checkpoints_fail_naming_the_accounts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    helpers = FakeHelpers()
    done = _run(_env(tmp_path, FLOW_CHECK_ACCOUNTS=""), capsys, helpers=helpers)
    assert done.code == addon_smoke.EX_FAILED
    assert done.results()["check-persons"] == "nicht bestanden"
    assert "PAPAIA_FLOW_CHECK_ACCOUNTS" in done.details()["check-persons"]
    for name in ("code-sign-in", "example", "self-approval", "inventory"):
        assert done.results()[name] == "nicht geprüft", name
    # Checkpoints without persons still run.
    assert done.results()["chain"] == "bestanden"
    assert helpers.calls == []


@pytest.mark.parametrize(
    ("lines", "mode", "named"),
    [
        (None, 0o640, "Rechte 0600"),
        (["check-a:pw-a-of-the-test-1", "check-b:pw-b-of-the-test-2"], 0o600, "check-c"),
        (["check-a:pw-a-of-the-test-1", "check-x:pw-b-of-the-test-2"], 0o600, "Zeile 2"),
        (["check-a", "check-b:x", "check-c:y"], 0o600, "Zeile 1"),
        (["check-a:", "check-b:x", "check-c:y"], 0o600, "check-a"),
        (["check-a:x", "check-a:y", "check-c:z"], 0o600, "Zeile 2"),
    ],
)
def test_the_file_of_the_check_accounts_is_checked(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    lines: list[str] | None,
    mode: int,
    named: str,
) -> None:
    _accounts(tmp_path, lines, mode)
    helpers = FakeHelpers()
    done = _run(_env(tmp_path), capsys, helpers=helpers)
    assert done.code == addon_smoke.EX_FAILED
    assert done.results()["check-persons"] == "nicht bestanden"
    assert named in done.details()["check-persons"]
    assert helpers.calls == []


def test_a_missing_file_or_a_link_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    done = _run(_env(tmp_path), capsys)
    assert "fehlt" in done.details()["check-persons"]
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    os.symlink(_accounts(elsewhere), tmp_path / "accounts")
    done = _run(_env(tmp_path), capsys)
    assert "keine Datei" in done.details()["check-persons"]


def test_three_names_are_needed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _accounts(tmp_path)
    for value in ("check-a,check-b", "check-a,check-a,check-c", "check a,check-b,check-c"):
        done = _run(_env(tmp_path, FLOW_CHECK_ACCOUNTS=value), capsys)
        assert done.results()["check-persons"] == "nicht bestanden"
        assert done.details()["check-persons"].startswith("PAPAIA_FLOW_CHECK_ACCOUNTS: genau 3")


def test_a_refused_password_names_the_account_and_stops_the_persons(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _accounts(tmp_path)
    helpers = FakeHelpers(refuse="check-b")
    done = _run(_env(tmp_path), capsys, helpers=helpers)
    assert done.code == addon_smoke.EX_FAILED
    assert done.details()["code-sign-in"] == "check-b: Kennwort abgelehnt"
    assert done.results()["example"] == "nicht geprüft"
    assert [u for u, _ in helpers.signed] == ["check-a", "check-b"]
    assert helpers.flows == []  # no functional checkpoint ran


@pytest.mark.parametrize(
    ("failure", "detail"),
    [
        ((1, "tls"), "check-a: Anmeldung fehlgeschlagen (tls)"),
        ((1, "issuer-refused"), "check-a: Anmeldung fehlgeschlagen (issuer-refused)"),
        ((1, "Not A Word"), "check-a: Anmeldung fehlgeschlagen"),
        ((7, ""), "check-a: Anmeldung fehlgeschlagen"),
        ((4, "more-steps"), "check-a: Anmeldung verlangt weitere Schritte"),
        (
            (4, "more-steps VERIFY_PROFILE"),
            "check-a: Anmeldung verlangt weitere Schritte (VERIFY_PROFILE)",
        ),
        ((4, "more-steps <b>"), "check-a: Anmeldung verlangt weitere Schritte"),
    ],
)
def test_a_failed_sign_in_names_the_reason_word_of_the_helper(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], failure: tuple[int, str], detail: str
) -> None:
    """The word of the helper names the cause in the action's output, so the
    next failure is diagnosed from it; anything but a word is left out."""
    _accounts(tmp_path)
    done = _run(_env(tmp_path), capsys, helpers=FakeHelpers(failure=failure))
    assert done.code == addon_smoke.EX_FAILED
    assert done.details()["code-sign-in"] == detail
    assert detail in done.out


@pytest.mark.usefixtures("helper_modules")
def test_the_image_helpers_pass_on_only_the_words_of_the_helper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The action passes on a word of sign_in.REASONS or of an exit code, never
    another text the helper might return (a password among them)."""
    _accounts(tmp_path)
    env = _env(tmp_path, FLOW_SMOKE_HELPERS=str(HELPERS))
    helpers = addon_smoke.ImageHelpers(addon_smoke.Settings.from_env(env))
    sign_in, _ = helpers._load()
    monkeypatch.setattr(helpers, "_context", lambda: None)
    for given, passed in (
        ("tls", "tls"),
        ("signed-in", "signed-in"),
        (PASSWORDS[0], "failed"),
        ("more-steps VERIFY_PROFILE", "more-steps VERIFY_PROFILE"),
        (f"more-steps {PASSWORDS[0]}", "failed"),
    ):
        monkeypatch.setattr(sign_in, "attempt", lambda *_a, word=given, **_k: (1, word))
        assert helpers.sign_in("check-a", PASSWORDS[0]) == (1, passed)


@pytest.mark.usefixtures("helper_modules")
def test_the_sign_in_of_the_action_asks_for_the_check_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check accounts of the stack are accounts of the platform realm:
    the sign-in asks flow-api once whether the token names the check group,
    so that a missing group is named at the sign-in and not as a refused task
    list in the middle of the example (ADR 0176)."""
    _accounts(tmp_path)
    env = _env(tmp_path, FLOW_SMOKE_HELPERS=str(HELPERS))
    helpers = addon_smoke.ImageHelpers(addon_smoke.Settings.from_env(env))
    sign_in, _ = helpers._load()
    monkeypatch.setattr(helpers, "_context", lambda: None)
    asked: list[bool] = []

    def attempt(*_args: object, group: bool = False) -> tuple[int, str]:
        asked.append(group)
        return 5, "group-missing"

    monkeypatch.setattr(sign_in, "attempt", attempt)
    assert helpers.sign_in("check-a", PASSWORDS[0]) == (5, "group-missing")
    assert asked == [True]


def test_a_missing_check_group_is_named_at_the_sign_in(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _accounts(tmp_path)
    done = _run(_env(tmp_path), capsys, helpers=FakeHelpers(failure=(5, "group-missing")))
    assert done.code == addon_smoke.EX_FAILED
    assert done.details()["code-sign-in"] == "check-a: Token ohne Prüfgruppe /flow-check"
    assert done.results()["example"] == "nicht geprüft"


def test_results_of_the_functional_helper_are_taken_with_care(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A failed or skipped line of smoke_flow.py and a missing one; an unknown
    line is ignored, a long detail cut."""
    _accounts(tmp_path)
    helpers = FakeHelpers(
        results={
            "example": ("failed", "Aktivieren / activate 403 FLOW-ACCESS-STAGE-G-ONLY"),
            "webhook-without-token": ("passed", "401"),
            "unknown": ("passed", "x"),
            "self-approval": ("skipped", "example"),
            "inventory": ("passed", "x" * 400),
        }
    )
    done = _run(_env(tmp_path), capsys, helpers=helpers)
    results, details = done.results(), done.details()
    assert results["example"] == "nicht bestanden"
    assert details["example"].endswith("FLOW-ACCESS-STAGE-G-ONLY")
    assert results["webhook-without-token"] == "bestanden"
    assert results["schedule-without-sa"] == "nicht geprüft"
    assert details["schedule-without-sa"] == "kein Ergebnis"
    assert details["self-approval"] == "hängt ab von example"
    assert len(details["inventory"]) == addon_smoke.MAX_DETAIL
    assert "unknown" not in done.log


def test_a_chain_that_cannot_be_read_fails_its_checkpoint(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _accounts(tmp_path)
    done = _run(_env(tmp_path), capsys, chain=_chain_down)
    assert done.results()["chain"] == "nicht bestanden"
    assert done.details()["chain"] == "nicht prüfbar (Rückgabewert 2)"
    assert '{"chain": "ERROR chain: not checked (OSError)"}' in done.log.splitlines()


def test_an_issuer_naming_another_address_fails_readiness(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _accounts(tmp_path)
    done = _run(_env(tmp_path), capsys, net=FakeNet(issuer="https://other.example/realms/x"))
    assert done.details()["readiness"] == "issuer"
    assert done.results()["check-persons"] == "nicht geprüft"


def test_the_action_takes_no_argument_and_needs_its_settings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert addon_smoke.main(["--anything"], _env(tmp_path)) == addon_smoke.EX_USAGE
    capsys.readouterr()
    env = _env(tmp_path, FLOW_SMOKE_API="http://flow-api:8444")
    done = _run(env, capsys)
    assert done.code == addon_smoke.EX_FAILED
    assert "FLOW_SMOKE_API" in done.log
    assert done.results()["services"] == "nicht bestanden"


def test_the_helpers_ship_with_the_image() -> None:
    """The helpers are part of the core tree (deploy/flow-smoke), and the
    image copies them to the place the action imports them from
    (deploy/images/flow/Dockerfile); nothing of it comes from an edition
    (ADR 0109)."""
    dockerfile = (REPO / "deploy" / "images" / "flow" / "Dockerfile").read_text()
    context = (REPO / ".dockerignore").read_text().splitlines()
    for name in ("sign_in.py", "smoke_flow.py"):
        assert (HELPERS / name).is_file()
        assert f"deploy/flow-smoke/{name}" in dockerfile
        assert f"!deploy/flow-smoke/{name}" in context
    assert sorted(p.name for p in (HELPERS / "smoke").glob("*.yaml"))
    assert "deploy/flow-smoke/smoke/" in dockerfile
    assert "!deploy/flow-smoke/smoke/" in context
    assert addon_smoke.HELPERS == "/opt/flow-smoke"
    assert f" {addon_smoke.HELPERS}/" in dockerfile
    assert "editions/" not in dockerfile


@pytest.fixture
def helper_modules(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The helpers imported for one test only."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    yield
    for name in ("sign_in", "smoke_flow"):
        sys.modules.pop(name, None)


@pytest.mark.usefixtures("helper_modules")
def test_the_helpers_of_the_image_run_in_the_process_of_the_action(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The real helpers, imported from their folder: nothing answers at the
    console, so the sign-in fails and names the account; no password shows."""
    _accounts(tmp_path)
    trust = tmp_path / "api-ca.pem"
    trust.write_text(ssl_ca())
    env = _env(
        tmp_path,
        FLOW_SMOKE_API="https://127.0.0.1:9",
        FLOW_SMOKE_API_TRUST=str(trust),
        FLOW_SMOKE_HELPERS=str(HELPERS),
    )
    code = addon_smoke.main([], env, net=MovedNet(), chain=_chain_ok)
    captured = capsys.readouterr()
    assert code == addon_smoke.EX_FAILED
    lines = [json.loads(x) for x in captured.err.splitlines() if '"checkpoint"' in x]
    found = {x["checkpoint"]: (x["result"], x["detail"]) for x in lines}
    assert found["check-persons"][0] == "bestanden"
    # Nothing answers at the console's address: the helper's word names it.
    assert found["code-sign-in"] == (
        "nicht bestanden",
        "check-a: Anmeldung fehlgeschlagen (unreachable)",
    )
    for password in PASSWORDS:
        assert password not in captured.out + captured.err


def ssl_ca() -> str:
    """A self-signed CA certificate (PEM) for the trust of the test."""
    import datetime as dt  # noqa: PLC0415

    from cryptography import x509  # noqa: PLC0415
    from cryptography.hazmat.primitives import hashes, serialization  # noqa: PLC0415
    from cryptography.hazmat.primitives.asymmetric import ec  # noqa: PLC0415
    from cryptography.x509.oid import NameOID  # noqa: PLC0415

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "flow-smoke-test-ca")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def test_without_the_helpers_the_sign_in_fails_and_nothing_else_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("sign_in", "smoke_flow"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if not p.endswith("flow-smoke")])
    _accounts(tmp_path)
    env = _env(tmp_path, FLOW_SMOKE_HELPERS=str(tmp_path / "nowhere"))
    helpers = addon_smoke.ImageHelpers(addon_smoke.Settings.from_env(env))
    assert helpers.sign_in("check-a", PASSWORDS[0]) == (addon_smoke.EX_FAILED, "failed")
    assert helpers.flow([("check-a", PASSWORDS[0])]) == {}
    assert capsys.readouterr().out == ""
