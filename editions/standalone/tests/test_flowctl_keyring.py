"""``./flowctl keyring``: rotating the keyring of the secret store (FLO-53-A4).

``status`` reports the keys and their use; ``rewrap`` first brings the
delivery to its settings (flow-pki-init writes the key of a new
``FLOW_SECRET_ACTIVE_KID`` once, flow-control seals new secrets under it),
then wraps every data key with the active key through ``flow-keyring`` in a
one-off flow-control container. Actor and reason are checked before anything
runs.
"""

from __future__ import annotations

import socket

from harness import Delivery

OK, FAILED, USAGE, REFUSED = 0, 1, 2, 3


def _installed(delivery: Delivery) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = str(probe.getsockname()[1])
    done = delivery.run("install", "--host", "flow.example.com", "--port", port)
    assert done.code == OK, done.err


def _verbs(calls: list[list[str]]) -> list[str]:
    return [next(a for a in call if a in ("up", "run", "down", "exec")) for call in calls
            if any(a in ("up", "run", "down", "exec") for a in call)]  # fmt: skip


def test_rewrap_applies_the_active_kid_then_rewraps_in_flow_control(delivery: Delivery) -> None:
    _installed(delivery)
    before = len(delivery.calls())
    done = delivery.run("keyring", "rewrap", "--actor", "ops.lea", "--reason", "Jahreswechsel 2027")
    assert done.code == OK, done.err
    calls = delivery.calls()[before:]
    assert _verbs(calls) == ["up", "run"]
    run = calls[-1]
    tail = run[run.index("flow-control") :]
    assert tail == [
        "flow-control", "flow-keyring", "rewrap",
        "--actor", "ops.lea", "--reason", "Jahreswechsel 2027",
    ]  # fmt: skip
    assert "--no-deps" in run
    assert "--rm" in run
    # flow-pki-init is the only reader of the secrets of the installation.
    assert all("--env-file" not in call or "secrets.env" not in " ".join(call) for call in calls)


def test_status_changes_nothing(delivery: Delivery) -> None:
    _installed(delivery)
    before = len(delivery.calls())
    done = delivery.run("keyring", "status")
    assert done.code == OK, done.err
    calls = delivery.calls()[before:]
    assert _verbs(calls) == ["run"]
    assert calls[-1][-2:] == ["flow-keyring", "status"]


def test_actor_and_reason_are_checked_before_anything_runs(delivery: Delivery) -> None:
    _installed(delivery)
    before = len(delivery.calls())
    for args in (
        ("rewrap", "--reason", "x"),
        ("rewrap", "--actor", "ops"),
        ("rewrap", "--actor", "-x", "--reason", "x"),
        ("rewrap", "--actor", "ops lea", "--reason", "x"),
        ("rewrap", "--actor", "ops", "--reason", ""),
        ("rewrap", "--actor", "ops", "--reason", "a\nb"),
        ("rewrap", "--actor", "ops", "--reason", "x" * 501),
        ("rotate",),
        (),
    ):
        done = delivery.run("keyring", *args)
        assert done.code == USAGE, args
    assert delivery.calls()[before:] == []


def test_keyring_needs_an_installation(delivery: Delivery) -> None:
    done = delivery.run("keyring", "status")
    assert done.code == REFUSED
    assert delivery.verbs() == []


def test_a_failed_rewrap_is_reported(delivery: Delivery) -> None:
    _installed(delivery)
    delivery.scenario(run=1)
    done = delivery.run("keyring", "rewrap", "--actor", "ops", "--reason", "Test")
    assert done.code == FAILED
    assert "Schlüsselring" in done.err
