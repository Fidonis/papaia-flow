"""``flowctl model-gateway``: the operator enters a model gateway (FLO-24-A2, A3).

The setting is an address with the file of its key and the models the
gateway offers. The key is copied into ``secrets/model-gateway`` (0600) and
reaches flow-worker through flow-pki-init, which mounts that directory
read-only; it is never printed or logged. An outside gateway needs https and
is reached through the channel "model" of flow-egress; plain http is taken
only with the local test profile, for a gateway inside the delivery.
"""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest
from harness import Delivery

OK, USAGE, REFUSED = 0, 2, 3
KEY = "k-test-gateway-0123456789abcdef"
URL = "https://models.example.org/v1"
MODELS = "chat-small:local:confidential"
CHANNEL = "http://10.231.23.10:3128"


def _setting(delivery: Delivery, name: str) -> str | None:
    for line in (delivery.home / "config" / "install.env").read_text().splitlines():
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1]
    return None


def _key_file(tmp_path: Path, text: str = KEY + "\n") -> Path:
    path = tmp_path / "gateway.key"
    path.write_text(text)
    path.chmod(0o600)
    return path


def _enter(delivery: Delivery, *extra: str, key: Path, url: str = URL) -> tuple[int, str]:
    done = delivery.run(
        "model-gateway", "--url", url, "--key-file", str(key), "--models", MODELS, *extra
    )
    return done.code, done.out + done.err


def _everything_written(delivery: Delivery) -> str:
    """Output files of flowctl: settings, logs, protocols."""
    texts = []
    for folder in ("config", "logs"):
        for path in sorted((delivery.home / folder).rglob("*")):
            if path.is_file():
                texts.append(path.read_text(errors="replace"))
    return "\n".join(texts)


def test_a_fresh_installation_has_no_gateway_and_an_empty_key_directory(
    delivery: Delivery,
) -> None:
    delivery.install()
    for name in (
        "FLOW_LLM_GATEWAY_URL",
        "FLOW_LLM_GATEWAY_KEY_FILE",
        "FLOW_LLM_GATEWAY_CA_FILE",
        "FLOW_LLM_GATEWAY_MODELS",
        "FLOW_LLM_GATEWAY_PROXY",
        "FLOW_MODEL_TARGET",
    ):
        assert _setting(delivery, name) == "", name
    folder = delivery.home / "secrets" / "model-gateway"
    assert folder.is_dir()
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert list(folder.iterdir()) == []
    done = delivery.run("model-gateway")
    assert done.code == OK
    assert "Modell-Gateway: nicht eingerichtet" in done.out


def test_an_entered_gateway_is_written_and_the_services_restart(
    delivery: Delivery, tmp_path: Path
) -> None:
    """FLO-24-A3: address, key file and models; the key stays secret."""
    delivery.install()
    before = len(delivery.calls())
    code, output = _enter(delivery, key=_key_file(tmp_path))
    assert code == OK, output
    assert _setting(delivery, "FLOW_LLM_GATEWAY_URL") == URL
    assert _setting(delivery, "FLOW_LLM_GATEWAY_KEY_FILE") == "/run/flow/model-gateway.key"
    assert _setting(delivery, "FLOW_LLM_GATEWAY_CA_FILE") == ""
    assert _setting(delivery, "FLOW_LLM_GATEWAY_MODELS") == MODELS
    # An outside gateway: through the channel of flow-egress, to its origin only.
    assert _setting(delivery, "FLOW_LLM_GATEWAY_PROXY") == CHANNEL
    assert _setting(delivery, "FLOW_MODEL_TARGET") == "https://models.example.org:443"
    copied = delivery.home / "secrets" / "model-gateway" / "key"
    assert copied.read_text() == KEY + "\n"
    assert stat.S_IMODE(copied.stat().st_mode) == 0o600
    # The services take the setting at their start.
    later = delivery.calls()[before:]
    assert any(c[:1] == ["compose"] and "up" in c for c in later)
    # Never printed, never logged.
    assert KEY not in output
    assert KEY not in _everything_written(delivery)
    for call in delivery.calls():
        assert KEY not in json.dumps(call)
    record = json.loads((delivery.home / "logs" / "operations.jsonl").read_text().splitlines()[-1])
    assert record["operation"] == "model-gateway"
    assert record["result"] == "done"
    assert "models.example.org" in record["detail"]
    assert "Modell-Gateway: eingetragen" in delivery.run("model-gateway").out


def test_a_ca_file_of_the_gateway_is_kept_next_to_the_key(
    delivery: Delivery, tmp_path: Path
) -> None:
    delivery.install()
    ca = tmp_path / "gateway-ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n")
    code, output = _enter(delivery, "--ca", str(ca), key=_key_file(tmp_path))
    assert code == OK, output
    assert _setting(delivery, "FLOW_LLM_GATEWAY_CA_FILE") == "/run/flow/model-gateway-ca.pem"
    assert (delivery.home / "secrets" / "model-gateway" / "ca.pem").read_text() == ca.read_text()


def test_plain_http_is_refused_outside_the_local_test_profile(
    delivery: Delivery, tmp_path: Path
) -> None:
    delivery.install()
    settings = (delivery.home / "config" / "install.env").read_text()
    before = len(delivery.calls())
    code, output = _enter(delivery, key=_key_file(tmp_path), url="http://models.example.org/v1")
    assert code == USAGE
    assert "https" in output
    assert (delivery.home / "config" / "install.env").read_text() == settings
    assert delivery.calls()[before:] == []
    assert list((delivery.home / "secrets" / "model-gateway").iterdir()) == []


def test_the_local_test_profile_takes_a_gateway_inside_the_delivery(
    delivery: Delivery, tmp_path: Path
) -> None:
    delivery.install()
    code, output = _enter(
        delivery,
        "--profile",
        "local-test",
        key=_key_file(tmp_path),
        url="http://test-model:8080/v1",
    )
    assert code == OK, output
    assert _setting(delivery, "FLOW_LLM_GATEWAY_URL") == "http://test-model:8080/v1"
    # Inside the delivery: no way out is opened.
    assert _setting(delivery, "FLOW_LLM_GATEWAY_PROXY") == ""
    assert _setting(delivery, "FLOW_MODEL_TARGET") == ""
    assert _setting(delivery, "FLOW_LLM_GATEWAY_PROFILE") == "local-test"
    assert "Testprofil" in output


@pytest.mark.parametrize(
    ("args", "words"),
    [
        (["--url", "https://user@models.example.org/v1"], "--url"),
        (["--url", "https://models.example.org/v1?key=x"], "--url"),
        (["--url", "ftp://models.example.org/v1"], "--url"),
        (["--url", "https://models.example.org:0/v1"], "--url"),
        (["--url", "https://models.example.org:65536/v1"], "--url"),
        (["--url", "https://models.example.org:99999/v1"], "--url"),
        (["--models", "chat-small"], "--models"),
        (["--models", "chat-small:moon:internal"], "--models"),
        (["--models", "chat-small:local:top-secret"], "--models"),
        (["--models", "a:local:internal,a:eu:internal"], "--models"),
        (["--profile", "lab"], "--profile"),
        (["--colour", "blue"], "Unbekannte Angabe"),
    ],
)
def test_a_wrong_value_is_refused_before_any_change(
    delivery: Delivery, tmp_path: Path, args: list[str], words: str
) -> None:
    delivery.install()
    settings = (delivery.home / "config" / "install.env").read_text()
    before = len(delivery.calls())
    values = {"--url": URL, "--key-file": str(_key_file(tmp_path)), "--models": MODELS}
    extra: list[str] = []
    for index in range(0, len(args), 2):
        if args[index] in values:
            values[args[index]] = args[index + 1]
        else:
            extra += args[index : index + 2]
    call = [w for pair in values.items() for w in pair] + extra
    done = delivery.run("model-gateway", *call)
    assert done.code == USAGE, done.out + done.err
    assert words in done.err
    assert (delivery.home / "config" / "install.env").read_text() == settings
    assert delivery.calls()[before:] == []


@pytest.mark.parametrize(
    "text",
    ["", "\n", "two words\n", "line one\nline two\n", "x" * 5000],
)
def test_a_key_file_that_is_no_single_key_is_refused(
    delivery: Delivery, tmp_path: Path, text: str
) -> None:
    delivery.install()
    code, output = _enter(delivery, key=_key_file(tmp_path, text))
    assert code == USAGE
    assert "--key-file" in output
    assert list((delivery.home / "secrets" / "model-gateway").iterdir()) == []


def test_a_missing_key_file_and_a_ca_with_plain_http_are_refused(
    delivery: Delivery, tmp_path: Path
) -> None:
    delivery.install()
    code, output = _enter(delivery, key=tmp_path / "missing.key")
    assert code == USAGE
    assert "--key-file" in output
    ca = tmp_path / "ca.pem"
    ca.write_text("-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n")
    code, output = _enter(
        delivery,
        "--profile",
        "local-test",
        "--ca",
        str(ca),
        key=_key_file(tmp_path),
        url="http://test-model:8080/v1",
    )
    assert code == USAGE
    assert "--ca" in output


def test_the_gateway_is_removed_with_its_key(delivery: Delivery, tmp_path: Path) -> None:
    delivery.install()
    assert _enter(delivery, key=_key_file(tmp_path))[0] == OK
    done = delivery.run("model-gateway", "--remove")
    assert done.code == OK, done.err
    for name in ("FLOW_LLM_GATEWAY_URL", "FLOW_LLM_GATEWAY_KEY_FILE", "FLOW_MODEL_TARGET"):
        assert _setting(delivery, name) == "", name
    assert list((delivery.home / "secrets" / "model-gateway").iterdir()) == []
    assert "Modell-Gateway: nicht eingerichtet" in delivery.run("model-gateway").out


def test_remove_stands_alone(delivery: Delivery, tmp_path: Path) -> None:
    delivery.install()
    assert _enter(delivery, key=_key_file(tmp_path))[0] == OK
    settings = (delivery.home / "config" / "install.env").read_text()
    before = len(delivery.calls())
    for extra in (["--profile", "local-test"], ["--profile=standard"], ["--url", URL]):
        done = delivery.run("model-gateway", "--remove", *extra)
        assert done.code == USAGE, extra
        assert "--remove" in done.err
    assert (delivery.home / "config" / "install.env").read_text() == settings
    assert delivery.calls()[before:] == []


def _restarts(calls: list[list[str]]) -> tuple[bool, bool]:
    """Whether flow-pki-init ran again and flow-worker was recreated afterwards."""
    pki_at = next(
        (
            i
            for i, c in enumerate(calls)
            if c[:1] == ["compose"] and "run" in c and "flow-pki-init" in c
        ),
        None,
    )
    if pki_at is None:
        return False, False
    worker = any(
        c[:1] == ["compose"]
        and "up" in c
        and "--force-recreate" in c
        and "flow-worker" in c
        and "flow-api" in c
        for c in calls[pki_at + 1 :]
    )
    return True, worker


def test_a_new_key_for_the_same_gateway_reaches_the_worker(
    delivery: Delivery, tmp_path: Path
) -> None:
    """Only the key changes: compose sees no difference, so flowctl hands the
    key on again and recreates the services that read the gateway."""
    delivery.install()
    assert _enter(delivery, key=_key_file(tmp_path))[0] == OK
    other = tmp_path / "rotated"
    other.mkdir()
    new_key = "k-rotated-gateway-fedcba9876543210"
    before = len(delivery.calls())
    code, output = _enter(delivery, key=_key_file(other, new_key + "\n"))
    assert code == OK, output
    assert (delivery.home / "secrets" / "model-gateway" / "key").read_text() == new_key + "\n"
    assert _restarts(delivery.calls()[before:]) == (True, True)
    assert new_key not in output
    assert new_key not in _everything_written(delivery)


def test_a_removed_gateway_is_taken_from_the_worker(delivery: Delivery, tmp_path: Path) -> None:
    delivery.install()
    assert _enter(delivery, key=_key_file(tmp_path))[0] == OK
    before = len(delivery.calls())
    assert delivery.run("model-gateway", "--remove").code == OK
    assert _restarts(delivery.calls()[before:]) == (True, True)


def test_a_failed_handover_of_the_key_fails(delivery: Delivery, tmp_path: Path) -> None:
    delivery.install()
    delivery.scenario(run_failing=["flow-pki-init"])
    code, output = _enter(delivery, key=_key_file(tmp_path))
    assert code == 1
    assert "logs/" in output
    record = json.loads((delivery.home / "logs" / "operations.jsonl").read_text().splitlines()[-1])
    assert record["result"] == "failed"


def test_the_command_needs_an_installation(delivery: Delivery, tmp_path: Path) -> None:
    code, _ = _enter(delivery, key=_key_file(tmp_path))
    assert code == REFUSED
    assert delivery.verbs() == []


def test_a_failed_start_names_the_log_and_fails(delivery: Delivery, tmp_path: Path) -> None:
    delivery.install()
    delivery.scenario(up=1)
    code, output = _enter(delivery, key=_key_file(tmp_path))
    assert code == 1
    assert "logs/" in output
    record = json.loads((delivery.home / "logs" / "operations.jsonl").read_text().splitlines()[-1])
    assert record["result"] == "failed"
