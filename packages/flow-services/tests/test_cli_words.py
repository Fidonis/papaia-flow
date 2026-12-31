"""``flow provider ...`` and ``flow link ...`` in plain words (ADR 0233)."""

from __future__ import annotations

import base64
import io
import json
import string
from typing import Any

import httpx
import pytest

from papaia_flow_services import cli, cli_words

DIGEST = "sha256:" + "a" * 64
PROVIDER: dict[str, Any] = {
    "name": "meter",
    "version": "1.0.0",
    "state": "proposed",
    "endpoint": "https://provider-meter:8443",
    "registered_at": "2026-12-31T16:00:00Z",
    "decision": None,
    "manifest": {
        "spec": {
            "run_context": True,
            "actions": [
                {"name": "read", "effect": "read", "title": {"de": "Zähler ablesen", "en": "Read"}},
                {"name": "bill", "effect": "send", "title": {"de": "Rechnung", "en": "Bill"}},
                {"name": "bare", "effect": "write"},
            ],
            "triggers": [{"name": "alarm", "title": {"de": "Alarm", "en": "Alarm"}}],
        }
    },
}
LINK: dict[str, Any] = {
    "addon": "meter-readings",
    "addon_version": "1.0.0",
    "state": "proposed",
    "pending": True,
    "decision_digest": DIGEST,
    "decision_reason": None,
    "release_requested_by": None,
    "functions": [
        {
            "name": "f",
            "title": "Find",
            "effect": "read",
            "data_class_max": "internal",
            "state": "proposed",
        }
    ],
    "declaration": {
        "events": [
            {
                "name": "new",
                "title": {"de": "Neuer Stand", "en": "New reading"},
                "data_class_max": "internal",
            }
        ]
    },
}


def flow(*args: str, answers: dict[str, Any]) -> tuple[str, list[str]]:
    asked: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(f"{request.method} {request.url.path}")
        return httpx.Response(200, json=answers[asked[-1]])

    http = httpx.Client(transport=httpx.MockTransport(handle), base_url="https://flow.test")
    out, err = io.StringIO(), io.StringIO()
    assert cli.main(args, out=out, err=err, http=lambda _: http) == cli.OK, err.getvalue()
    return out.getvalue(), asked


def test_every_text_has_both_languages_with_the_same_values() -> None:
    fields = string.Formatter().parse
    for german, english in cli_words._TEXTS.values():
        assert german and english
        assert {f[1] for f in fields(german)} == {f[1] for f in fields(english)}


def test_a_program_still_gets_the_json_of_the_api() -> None:
    answers = {
        "GET /api/v1/providers": {"providers": [PROVIDER]},
        "GET /api/v1/links/meter-readings": LINK,
    }
    out, _ = flow("provider", "list", answers=answers)
    assert json.loads(out) == {"providers": [PROVIDER]}
    out, _ = flow("--output", "json", "link", "show", "meter-readings", answers=answers)
    assert json.loads(out) == LINK


def test_a_waiting_provider_says_what_it_can_do_and_what_comes_next() -> None:
    out, _ = flow(
        "--output", "text", "--lang", "de", "provider", "show", "meter",
        answers={"GET /api/v1/providers/meter": PROVIDER},
    )  # fmt: skip
    assert "Stand: wartet auf Freigabe" in out
    assert "- Zähler ablesen (liest nur)" in out
    assert "- Rechnung (schickt etwas hinaus)" in out
    assert "- bare (ändert Daten)" in out
    assert "Abläufe können starten bei:\n    - Alarm\n" in out
    assert "in wessen Namen" in out
    assert "flow provider approve meter --reason" in out
    assert "eine andere Person" in out
    assert "flow-reviewer" in out


def test_register_shows_what_the_approving_person_will_read(tmp_path: Any) -> None:
    manifest = tmp_path / "meter.json"
    manifest.write_text(json.dumps({"metadata": {"name": "meter"}}))
    created = {"name": "meter", "state": "proposed", "manifest_digest": DIGEST}
    answers = {"POST /api/v1/providers": created, "GET /api/v1/providers/meter": PROVIDER}
    out, asked = flow(
        "--lang", "en", "--output", "text", "provider", "register", str(manifest), answers=answers
    )
    assert "waits for approval" in out
    assert len(asked) == 2
    out, asked = flow("provider", "register", str(manifest), answers=answers)
    assert (json.loads(out), len(asked)) == (created, 1)


def test_a_link_shows_the_command_with_the_digest_that_was_read() -> None:
    out, _ = flow(
        "--output", "text", "--lang", "de", "link", "show", "meter-readings",
        answers={"GET /api/v1/links/meter-readings": LINK},
    )  # fmt: skip
    assert "- Find (liest nur, Daten bis: intern, wartet auf Freigabe)" in out
    assert "- Neuer Stand (Daten bis: intern)" in out
    assert f"--digest {DIGEST}" in out
    assert "suspend" not in out


@pytest.mark.parametrize(
    ("change", "state"),
    [
        ({}, "wartet auf Freigabe"),
        ({"state": "active", "pending": False}, "freigegeben"),
        ({"state": "active", "pending": True}, "eine Änderung wartet"),
        ({"state": "suspended"}, "angehalten"),
        ({"state": "proposed", "pending": False}, "abgelehnt"),
        ({"release_requested_by": "p"}, "eine zweite fehlt"),
        ({"awaiting": "second_person"}, "eine zweite fehlt"),
    ],
)
def test_the_state_of_a_link_in_words(change: dict[str, Any], state: str) -> None:
    assert state in cli_words.links({"links": [{**LINK, **change}]}, "de")
    assert state in cli_words.link_decided({**LINK, **change}, "de")


def test_nothing_entered_is_said_in_words() -> None:
    assert cli_words.providers({"providers": []}, "de") == "Es ist kein Anbieter eingetragen.\n"
    assert "No add-on" in cli_words.links({"links": []}, "en")
    assert (
        cli_words.provider_decided({"name": "meter", "state": "accepted"}, "en")
        == "meter: approved.\n"
    )


def test_foreign_text_hides_no_line_and_adds_none() -> None:
    evil = {"name": "x", "effect": "read", "title": "a\x1b[2J\nState: approved"}
    shown = {**PROVIDER, "manifest": {"spec": {"actions": [evil]}}}
    out = cli_words.provider(shown, "en")
    assert "\x1b" not in out
    assert "\nState: approved" not in out


def test_what_waits_stands_first_in_the_list() -> None:
    rows = [{"name": "docs", "state": "accepted"}, {"name": "meter", "state": "proposed"}]
    out = cli_words.providers({"providers": rows}, "en")
    assert out.index("meter: waits for approval") < out.index("docs: approved")


def test_a_step_of_unknown_effect_says_so_and_an_event_has_none() -> None:
    spec = {
        "actions": [{"name": "a"}, {"name": "b", "effect": "format"}],
        "triggers": [{"name": "t"}],
    }
    out = cli_words.provider(PROVIDER | {"manifest": {"spec": spec}}, "de")
    assert out.count("Wirkung unbekannt") == 2
    assert "- t\n" in out


def test_foreign_text_is_short_and_pushes_nothing_out_of_sight() -> None:
    assert cli_words.clean("Read" + " " * 300 + "(reads only)") == "Read (reads only)"
    long = cli_words.clean("x" * 5000)
    assert (len(long), long[-1]) == (cli_words.TEXT_MAX, "…")
    assert cli_words.clean(f"a{chr(0x202E)}b\nc") == "a b c"


def test_an_error_of_the_api_stays_one_line_per_part() -> None:
    data = {
        "code": "FLOW-X\x1b[1m",
        "detail": "gone\nmeter: approved.",
        "issues": ["no object", {"path": "/a\r", "message": "m"}],
    }
    lines = cli.render_problem(data, "en").split("\n")
    assert "  gone meter: approved." in lines
    assert not any(c in "".join(lines) for c in "\x1b\r")


@pytest.mark.parametrize("body", ["[]", '"no"', "null"])
def test_a_refusal_that_is_no_object_is_an_error_and_no_traceback(body: str) -> None:
    http = httpx.Client(
        base_url="https://flow.test",
        transport=httpx.MockTransport(lambda _: httpx.Response(502, text=body)),
    )
    with pytest.raises(cli.CliError):
        cli.Client(http, "en").call("GET", "/providers")


ACTING = (
    ["provider", "approve", "meter", "--reason", "r"],
    ["provider", "reject", "meter", "--reason", "r"],
    ["link", "approve", "meter-readings", "--reason", "r", "--digest", DIGEST],
    ["link", "reject", "meter-readings", "--reason", "r", "--digest", DIGEST],
    ["link", "suspend", "meter-readings", "--reason", "r"],
    ["provider", "register", "-"],
)


@pytest.mark.parametrize("command", ACTING, ids=lambda c: " ".join(c[:2]))
def test_a_command_that_acts_names_the_person_before_it_acts(
    command: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    body = base64.urlsafe_b64encode(b'{"preferred_username": "anna"}').rstrip(b"=").decode()
    monkeypatch.setenv("FLOW_TOKEN", f"h.{body}.s")
    monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
    err, seen = io.StringIO(), []

    def handle(_: httpx.Request) -> httpx.Response:
        seen.append(err.getvalue())
        return httpx.Response(200, json=PROVIDER | LINK | {"name": "meter"})

    real = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **_: real(base_url="https://flow.test", transport=httpx.MockTransport(handle)),
    )
    args = ["--api", "https://flow.test", "--lang", "de", "--output", "text", *command]
    assert cli.main(args, out=io.StringIO(), err=err) == cli.OK
    assert "Angemeldet als anna." in seen[0]


def test_a_command_that_only_reads_names_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    http = httpx.Client(
        base_url="https://flow.test",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"providers": []})),
    )
    err = io.StringIO()
    assert cli.main(["provider", "list"], out=io.StringIO(), err=err, http=lambda _: http) == cli.OK
    assert not err.getvalue()
