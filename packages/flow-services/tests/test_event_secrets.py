"""Signing secrets of add-on events that the platform core provisions (ADR 0184)."""

from __future__ import annotations

import asyncio
import base64
from typing import Any

import pytest

from papaia_flow_services import event_secrets, links

A = base64.b64encode(b"a" * 32).decode()
B = base64.b64encode(b"b" * 32).decode()
UNTIL = 1_800_000_000


def test_one_link_with_its_secret() -> None:
    found, problems = event_secrets.parse(f"paperless-documents:{A}")
    assert problems == []
    assert found == {"paperless-documents": event_secrets.Provisioned(b"a" * 32)}
    assert found["paperless-documents"].secrets(UNTIL) == (b"a" * 32,)


def test_the_previous_secret_counts_until_the_window_ends() -> None:
    found, problems = event_secrets.parse(f"paperless-documents:{B}:{A}:{UNTIL};other:{A}")
    assert problems == []
    rotated = found["paperless-documents"]
    assert rotated.secrets(UNTIL - 1) == (b"b" * 32, b"a" * 32)
    assert rotated.secrets(UNTIL) == (b"b" * 32,)
    assert found["other"].secrets(0) == (b"a" * 32,)


def test_empty_means_no_link() -> None:
    assert event_secrets.parse("") == ({}, [])
    assert event_secrets.parse(" ; ") == ({}, [])


@pytest.mark.parametrize(
    ("value", "problem"),
    [
        (f"Paperless:{A}", "item 1: no link name"),
        (f"paperless-documents:{A[:-4]}", "link paperless-documents has no valid secret"),
        ("paperless-documents:" + base64.b64encode(b"a" * 16).decode(), "has no valid secret"),
        (f"paperless-documents:{A}:{B}", "has no valid secret"),
        (f"paperless-documents:{A}:{B}:soon", "has no valid secret"),
        (
            f"paperless-documents:{A};paperless-documents:{B}",
            "item 2: link paperless-documents named twice",
        ),
    ],
)
def test_a_malformed_item_is_left_out_and_named_without_its_value(value: str, problem: str) -> None:
    found, problems = event_secrets.parse(value)
    assert len(problems) == 1
    assert problem in problems[0]
    assert A not in problems[0] and B not in problems[0]
    # Only the first of a doubled link counts.
    assert found in ({}, {"paperless-documents": event_secrets.Provisioned(b"a" * 32)})


def test_too_many_links_are_refused_whole() -> None:
    value = ";".join(f"l{n}:{A}" for n in range(event_secrets.ITEMS_MAX + 1))
    found, problems = event_secrets.parse(value)
    assert found == {}
    assert problems == [f"{event_secrets.VARIABLE}: more than {event_secrets.ITEMS_MAX} links"]


class _NoStore:
    async def read(self, *_args: Any) -> Any:  # pragma: no cover - must not be asked
        raise AssertionError("the stored secret of a provisioned link is not read")


def test_a_provisioned_secret_replaces_the_stored_one() -> None:
    found, _ = event_secrets.parse(f"paperless-documents:{B}:{A}:{UNTIL}")
    now = [UNTIL - 10.0]
    registry = links.Links(
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        _NoStore(),  # type: ignore[arg-type]
        provisioned=found,
        clock=lambda: now[0],
    )
    assert asyncio.run(registry.signing_secrets("paperless-documents")) == (b"b" * 32, b"a" * 32)
    now[0] = UNTIL
    assert asyncio.run(registry.signing_secrets("paperless-documents")) == (b"b" * 32,)


def test_a_link_the_core_does_not_provision_keeps_the_stored_secret() -> None:
    found, _ = event_secrets.parse(f"paperless-documents:{A}")
    registry = links.Links(None, None, None, provisioned=found)  # type: ignore[arg-type]
    # Without a store: no stored secret, as before.
    assert asyncio.run(registry.signing_secrets("crm")) == ()
