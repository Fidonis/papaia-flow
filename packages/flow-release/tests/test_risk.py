"""Risk levels of twelve sample definitions (SE-13, T-61) and the author
ceiling (SE-14, T-02)."""

from __future__ import annotations

from typing import Any

import pytest

from papaia_flow_release.risk import SLOTS, classify


def wf(  # noqa: PLR0913 - one argument per varied field
    *,
    data_class: str = "internal",
    mode: str = "caller",
    triggers: tuple[str, ...] = ("manual@1",),
    steps: tuple[str, ...] = ("end@1",),
) -> dict[str, Any]:
    return {
        "apiVersion": "flow.papaia/v1beta1",
        "kind": "Workflow",
        "metadata": {"name": "w", "folder": "f"},
        "spec": {
            "data_class": data_class,
            "run_as": {"mode": mode},
            "triggers": [{"id": f"t{i}", "type": t} for i, t in enumerate(triggers)],
            "steps": [{"id": f"s{i}", "type": t} for i, t in enumerate(steps)],
        },
    }


READ = ["tool:files/read_file:read", "connection:docs:read"]
WRITE = ["tool:files/move_file:write", "connection:docs:write"]
SEND = ["tool:mail/send:send", "connection:smtp:send"]

# name, definition, capabilities, private, expected level, expected reason
SAMPLES: list[tuple[str, dict[str, Any], list[str], bool, str, str]] = [
    ("private manual read", wf(), READ, True, "G", ""),
    ("private manual nothing", wf(data_class="public"), [], True, "G", ""),
    ("shared folder", wf(), READ, False, "T", "shared_folder"),
    ("schedule", wf(triggers=("schedule/cron@1",)), READ, True, "T", "trigger:schedule/cron@1"),
    ("partner contact", wf(data_class="partner_contact"), READ, True, "T", "data_class:"),
    ("file trigger", wf(triggers=("files/new_file@1",)), READ, True, "T", "not_only_manual"),
    ("notify is an exit", wf(steps=("notify@1",)), [], True, "T", "exit:notify"),
    ("write", wf(), WRITE, True, "H", "effect:write"),
    ("service identity", wf(mode="service"), READ, True, "H", "run_as:service"),
    ("webhook", wf(triggers=("http/webhook@1",)), READ, True, "H", "trigger:http/webhook@1"),
    ("llm with data", wf(), ["llm:local:data"], True, "H", "llm_with_data"),
    ("personal", wf(data_class="personal"), READ, True, "H", "data_class:personal"),
    ("employee", wf(data_class="employee"), READ, True, "K", "data_class:employee"),
    ("send without approval", wf(), SEND, True, "K", "send_without_approval"),
]


@pytest.mark.parametrize(
    ("data", "caps", "private", "level", "reason"),
    [s[1:] for s in SAMPLES],
    ids=[s[0] for s in SAMPLES],
)
def test_samples(
    data: dict[str, Any], caps: list[str], private: bool, level: str, reason: str
) -> None:
    got = classify(data, caps, private_folder=private)
    assert got.level == level
    assert got.slots == SLOTS[level]
    if reason:
        assert any(r.startswith(reason) for r in got.reasons), got.reasons
    else:
        assert got.reasons == ()


def test_at_least_twelve_samples() -> None:
    assert len(SAMPLES) >= 12  # noqa: PLR2004 - T-61 asks for twelve


def test_send_with_approval_step_is_h_not_k() -> None:
    got = classify(wf(steps=("approval@1", "end@1")), SEND, private_folder=True)
    assert got.level == "H"
    assert "send_without_approval" not in got.reasons


def test_highest_trigger_wins_and_reasons_are_ordered() -> None:
    got = classify(
        wf(data_class="special", mode="service", triggers=("schedule/cron@1",)),
        WRITE,
        private_folder=False,
    )
    assert got.level == "K"
    assert got.reasons[0] == "data_class:special"
    assert {"run_as:service", "effect:write", "shared_folder"} <= set(got.reasons)


def test_unknown_data_class_is_k() -> None:
    assert classify(wf(data_class="new"), [], private_folder=True).level == "K"


def test_author_ceiling_raises_to_h() -> None:
    # T-02: a connection without right of use needs an approval of at least H.
    got = classify(wf(), READ, private_folder=True, beyond_ceiling=["docs"])
    assert got.level == "H"
    assert "author_ceiling:docs" in got.reasons


def test_external_provider_raises_to_h() -> None:
    got = classify(wf(), READ, private_folder=True, external_providers=["files"])
    assert got.level == "H"
    assert "provider_external:files" in got.reasons


def test_to_dict() -> None:
    got = classify(wf(), WRITE, private_folder=True).to_dict()
    assert got["level"] == "H"
    assert got["slots"] == ["reviewer", "data_owner"]
