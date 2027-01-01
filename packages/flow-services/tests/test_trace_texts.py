"""What never stands in the content of a trace, in no class (TEL-20; ADR 0242)."""

from __future__ import annotations

import base64
import html
import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus

import pytest
from trace_contract_support import CLASSES, notice

from papaia_flow_contract.trace_content import ARGUMENTS, INPUT, LIMIT, OUTPUT, RESULT, Content
from papaia_flow_services import tool_model, trace_content, trace_credentials
from papaia_flow_services.trace_content import SHORTENED, answered, asked, of_call, plain
from papaia_flow_services.trace_credentials import Search

MARKER = "ZEBRA-7731"
ENCODED = "WkVCUkEtNzczMQ" * 20
# What flow-control answers for a run whose data names nothing.
NOTHING_NAMED: dict[str, Any] = {"known": []}
OPEN = {"input": ["internal", False], "output": ["internal", False]}


@pytest.mark.parametrize(
    "value",
    [
        {"attachments": [{"name": "a.txt", "content": MARKER}]},
        {"content_base64": MARKER},
        {"encoding": "base64", "content": MARKER},
        {"file": {"ref": "art_" + "0" * 32, "sha256": MARKER, "token": MARKER}},
        {"text": f"see data:text/plain;name=x;base64,{MARKER} there"},
        {"text": f"see data:,{MARKER}"},
        {"text": f'<img src="data:image/svg+xml;utf8,<svg a="1"> <text>{MARKER}</text></svg>">'},
        {"text": "DATA:image/png;base64," + MARKER},
        {"password": MARKER},
        {"apiKey": MARKER},
        {"headers": {"Authorization": "Bearer " + MARKER}},
        {"headers": [{"name": "x", "value": "Bearer " + MARKER}]},
        {"X-Api-Key": [MARKER]},
        {"text": f"password: {MARKER}"},
        {"text": f'{{"client_secret": "{MARKER} {MARKER}"}}'},
        {"url": f"https://erika:{MARKER}@example.org/x"},
        {"url": f"https://example.org/x?access_token={MARKER}&y=1"},
        {"text": f"-----BEGIN RSA PRIVATE KEY-----\n{MARKER}\n-----END RSA PRIVATE KEY-----"},
        {"text": "eyJhbGciOiJIUzI1NiJ9." + MARKER + "." + MARKER},
        {"text": "sk-" + MARKER},
    ],
)
def test_tel_20_files_and_credentials_are_left_out(value: Any) -> None:
    texts = [
        plain({"keep": "harvest", "inner": [value]}),
        asked({"prompt": "harvest", "input": value}),
        asked({"prompt": "harvest", "transcript": [{"text": "x", "calls": [{"result": value}]}]}),
        answered({"text": "harvest", "tool_calls": [{"id": "1", "name": "n", "arguments": value}]}),
    ]
    if isinstance(value.get("text"), str):
        texts += [
            asked({"prompt": "harvest " + value["text"]}),
            answered({"text": "harvest " + value["text"]}),
        ]
    for text in texts:
        assert MARKER not in text, text
    assert "harvest" in texts[0] and "harvest" in texts[1]


LIST = json.loads((Path(__file__).parent / "credential_cases.json").read_text("utf-8"))
CASES, VALUES = LIST["cases"], LIST["values"]
LONG_ONE = "Geheim-4711-Nordwind"


def _everywhere(text: str) -> dict[str, str]:
    """``text`` at every place of a content where it can stand."""
    call = {"id": "1", "name": "n", "arguments": {"t": text}, "result": {"t": text}}
    return {
        "arguments": plain({"t": text}),
        "list": plain([{"a": [text]}]),
        "input": asked({"prompt": "x", "input": {"t": text}}),
        "prompt": asked({"system": text, "prompt": text}),
        "round": asked({"prompt": "x", "transcript": [{"text": text, "calls": [call]}]}),
        "answer": answered({"text": text}),
        "call": answered({"text": "x", "tool_calls": [call]}),
    }


def _holds(content: str, word: str) -> bool:
    """Whether ``word`` stands in it, however often it was packed."""
    packed = word
    for _ in range(4):
        if packed in content:
            return True
        packed = json.dumps(packed, ensure_ascii=False)[1:-1]
    return False


@pytest.mark.parametrize("case", CASES, ids=lambda case: str(case["name"]))
def test_tel_20_the_shared_list_of_credentials(case: dict[str, Any]) -> None:
    """``credential_cases.json`` is the same list as in the workplace."""
    text = "".join(case["text"])
    assert case["expect"] in ("gone", "readable")
    if case["expect"] == "readable":
        for content in _everywhere(text).values():
            assert trace_credentials.LEFT_OUT not in content
            assert notice(None) not in content
        (kept,) = json.loads(answered({"text": text}))[0]["parts"]
        assert kept["content"] == text or json.loads(kept["content"]) == json.loads(text)
        return
    for where, content in _everywhere(text).items():
        for word in case["secret"]:
            assert word not in content, where
        whole = notice(None) in content
        for word in [] if whole else case.get("kept", []):
            assert _holds(content, word), where


@pytest.mark.parametrize("kind", VALUES)
@pytest.mark.parametrize(
    "case",
    [c for c in CASES if LONG_ONE in c.get("secret", ())],
    ids=lambda case: str(case["name"]),
)
def test_tel_20_the_list_with_other_values(case: dict[str, Any], kind: str) -> None:
    """Each way of writing it with short values, words, numbers, umlauts and
    spaces. ``not_for``: where it cannot be told from an ordinary word."""
    if kind in case.get("not_for", ()):
        return
    value = VALUES[kind]
    text = "".join(case["text"]).replace(LONG_ONE, value)
    for where, content in _everywhere(text).items():
        for word in (value, json.dumps(value)[1:-1]):
            assert not _holds(content, word), where


def test_ordinary_words_after_a_password_stay() -> None:
    assert frozenset(LIST["followers"]) == trace_credentials.FOLLOWERS
    for word in LIST["followers"]:
        for text in (f"Passwort {word}", f"password {word}", f"| Passwort | {word} |"):
            assert trace_credentials.LEFT_OUT not in answered({"text": text}), text


@pytest.mark.parametrize("case", [c for c in CASES if "".join(c["text"])[:1] in "{["])
def test_tel_20_the_list_as_values(case: dict[str, Any]) -> None:
    """A provider gets and gives JSON, not its text."""
    try:
        value = json.loads("".join(case["text"]))
    except ValueError:
        return
    call = {"id": "1", "name": "n", "arguments": value, "result": value}
    for content in (
        plain(value),
        asked({"prompt": "x", "input": value, "transcript": [{"text": "x", "calls": [call]}]}),
        answered({"text": "x", "tool_calls": [call]}),
    ):
        for word in case.get("secret", []):
            assert word not in content
        for word in case.get("kept", []):
            assert notice(None) in content or _holds(content, word)
        taken = trace_credentials.LEFT_OUT in content or notice(None) in content
        assert not (taken and case["expect"] == "readable")


@pytest.mark.parametrize("name", ["auth", "schlüssel", "sid", "accessTokenValue"])
def test_tel_20_a_field_of_json_within_a_text(name: str) -> None:
    value = json.dumps({name: MARKER, "city": "Passau"}, ensure_ascii=False)
    whole = answered({"text": f"found {value} there"})
    assert MARKER not in whole and "Passau" in whole
    for hard in (json.dumps(value, ensure_ascii=False)[1:-1], f'{{"{name}": ["{MARKER}"]}}'):
        assert MARKER not in answered({"text": f"found {hard} there"})
    if "Token" not in name:  # a number there counts tokens
        assert "482915" not in answered({"text": f'found {{"{name}": 482915}} there'})
    count = f'found {{"{name}": null, "tokensUsed": 4096}} there'
    assert json.loads(answered({"text": count}))[0]["parts"][0]["content"] == count


@pytest.mark.parametrize("case", LIST["repeated"], ids=lambda case: str(case["name"]))
def test_tel_20_the_word_itself_is_known_later(case: dict[str, Any]) -> None:
    """The line goes on after the credential. ``again``: what is said without its name."""
    later = "".join(case["again"])
    for where in ("text", "field", "value"):
        search = Search()
        text = "".join(case["text"])
        if where == "text":
            _model(text, "harvest", search)
        elif where == "field":
            _look({"config": {"input": {"q": text}}}, {"ok": True}, search)
        elif text.startswith(("{", "[")):
            _look({"config": {"input": {"q": 1}}}, json.loads(text), search)
        else:
            continue
        found = [_model("harvest", later, search), _look({}, {"text": later}, search)]
        for word in case["secret"]:
            assert word not in str(found), where


@pytest.mark.parametrize("case", LIST["unharmed"], ids=lambda case: str(case["name"]))
def test_what_stands_beside_a_credential_stays_later(case: dict[str, Any]) -> None:
    search, again = Search(), "".join(case["again"])
    _model("".join(case["text"]), "harvest", search)
    (message,) = json.loads(_model(again, "harvest", search).fields[INPUT])
    assert message["parts"][0]["content"] == again


def test_tel_20_the_word_behind_an_unknown_kind_is_known_later() -> None:
    search = Search()
    _model("Authorization: Hausmarke sonnenblume", "harvest", search)
    assert "sonnenblume" not in str(_model("so take sonnenblume", "harvest", search))


def test_tel_20_a_cookie_with_very_many_values_leaves_the_rest_unknown() -> None:
    search = Search()
    text = "Cookie: " + "; ".join(f"c{n}=nordwind{n}" for n in range(300))
    _model(text, "harvest", search)
    assert set(_model("nordwind299", "harvest", search).fields.values()) == {notice(None)}
    search = Search()
    _model("Cookie: sid=" + "nordwind" * 2_000, "harvest", search)
    assert "nordwind" not in str(_model("so " + "nordwind" * 2_000, "harvest", search))


def test_ordinary_words_of_a_header_stay() -> None:
    search = Search()
    _model("It needs basic knowledge.", "harvest", search)
    plain({"cookie": "lang=german; theme=darkness; Path=/harvest"}, search)
    later = _model("german knowledge of darkness in /harvest", "harvest", search)
    assert trace_credentials.LEFT_OUT not in later.fields[INPUT]


def test_tel_20_a_field_with_more_than_the_password() -> None:
    search = Search()
    plain({"password": "sonnenblume bitte aendern"}, search)
    assert "sonnenblume" not in str(_model("harvest", "so take sonnenblume", search))


def test_a_word_said_with_lautet_is_taken_for_a_credential() -> None:
    assert "nordwind" not in answered({"text": "Der API-Key lautet nordwind, bitte ändern"})


@pytest.mark.parametrize("sentence", ["Das Passwort ist ", "Ihr Kennwort lautet ", "password is "])
def test_a_sentence_that_says_a_credential_is_left_out(sentence: str) -> None:
    assert MARKER not in answered({"text": f"Hallo, {sentence}{MARKER}, bitte ändern"})


def _look(
    call: dict[str, Any], output: Any, search: Search, *, model: bool = False, **more: Any
) -> Content:
    taken = of_call(call, OPEN, model=model, output=output, succeeded=True, **more)
    assert taken is not None
    found = taken.told(NOTHING_NAMED).trimmed().look(search)
    assert found is not None
    return found


def _model(asks: str, answer: str, search: Search) -> Content:
    return _look({"config": {"prompt": asks}}, {"text": answer}, search, model=True)


def test_tel_20_a_value_is_looked_for_in_everything_after_it() -> None:
    """Without its name, in the answer and in later calls of the run; an answer
    keeps its class."""
    search = Search()
    first = _model(f"password: {MARKER}\nWhat now?", f"I see {MARKER} there", search)
    assert (first.data_class, first.reason) == ("internal", "")
    assert "I see (credential left out) there" in first.fields[OUTPUT]
    later = _model(f"again {MARKER}", "harvest", search)
    assert MARKER not in str([first, later])
    assert "harvest" in later.fields[OUTPUT]
    # Named in the result alone.
    call = {"config": {"input": {"q": MARKER}}}
    output = {"password": MARKER}
    assert MARKER not in str(_look(call, output, Search()))


def test_tel_20_a_credential_that_cannot_be_taken_out_hides_what_follows() -> None:
    search = Search()
    first = _model(f"Passwort:\n{MARKER}\n", "harvest", search)
    assert (first.reason, first.data_class) == ("data_class", "internal")
    assert first.fields[OUTPUT] == notice(None)
    (message,) = json.loads(first.fields[INPUT])
    assert message["parts"][0]["content"] == notice(None)
    later = _model("what now", "harvest", search)
    assert later.fields[INPUT] == later.fields[OUTPUT] == notice(None)
    # Another run has nothing to do with it.
    assert "harvest" in _model("what now", "harvest", Search()).fields[OUTPUT]


RECORDS = [{"id": n, "name": f"Muster {n}", "city": "Passau", "ok": "ja"} for n in range(1500)]


@pytest.mark.parametrize("values", [0, 23, 103, 200])
def test_many_values_and_many_small_fields_take_little_work(values: int) -> None:
    """Counted and not timed: the same on every machine."""
    search = Search({f"{MARKER}-{n}-{'x' * (n % 40)}" for n in range(values)})
    call = {"config": {"input": {"rows": RECORDS[:500]}}}
    found = _look(call, {"rows": RECORDS}, search, given_with=("a." * 1000,))
    assert "Muster 7" in found.fields[RESULT]
    assert search.work < trace_content.WORK_CALL / 2
    # The token goes with this call alone, and the next one has one of its own.
    assert len(search.known) == values


def test_a_full_call_with_every_value_is_looked_through() -> None:
    search = Search({f"{MARKER}-{n}-{'x' * (n % 40)}" for n in range(200)})
    full = ["harvest " * 15_000] * 8
    found = _look({"config": {"input": full}}, full, search)
    for content in found.fields.values():
        assert "harvest" in content


@pytest.mark.parametrize("limit", ["WORK_CALL", "WORK_RUN"])
def test_what_takes_too_much_work_is_replaced(monkeypatch: pytest.MonkeyPatch, limit: str) -> None:
    monkeypatch.setattr(trace_content, limit, 50)
    search = Search()
    found = _model(f"harvest {MARKER}", f"harvest {MARKER}", search)
    assert set(found.fields.values()) == {notice(None)}
    assert (found.data_class, found.reason) == (None, "data_class")
    monkeypatch.undo()
    assert _model("harvest", "harvest", search).fields[OUTPUT] == notice(None)


def _long(named: Any) -> list[Any]:
    """Results with ``named`` behind all that is looked at."""
    deep: Any = named
    for _ in range(trace_content.DEPTH):
        deep = [deep]
    return [
        "harvest " * (trace_content.MOST // 8) + str(named),
        {"text": ["harvest " * 8_000] * 32, "last": named},
        {**{f"k{n}": n for n in range(trace_content.MOST // 32)}, "last": named},
        [*([1] * (trace_content.MOST // 16)), named],
        deep,
    ]


@pytest.mark.parametrize("place", range(len(_long(""))))
@pytest.mark.parametrize("failed", [False, True])
def test_tel_20_what_is_too_long_to_be_looked_at_shows_nothing(place: int, failed: bool) -> None:
    """A credential named behind the limit may stand without its name before it, in
    the other field and in every later call."""
    value = _long({"password": MARKER})[place]
    search = Search()
    given = {"q": f"harvest {MARKER}"}
    first = (
        of_call({"config": {"input": value}}, OPEN, model=False, output=None, succeeded=False)
        if failed
        else of_call({"config": {"input": given}}, OPEN, model=False, output=value, succeeded=True)
    )
    assert first is not None
    kept = first.trimmed()
    assert (kept.given, kept.gave) == (None, None)  # no large value waits
    for call in (first, kept):  # the thread does not rely on the copy
        found = call.look(search)
        assert found is not None
        assert set(found.fields.values()) == {notice(None)}
        assert (found.data_class, found.reason) == (None, "data_class")
    later = _model("harvest", f"so take {MARKER}", search)
    assert set(later.fields.values()) == {notice(None)}


def test_tel_20_without_the_word_of_flow_control_nothing_shows() -> None:
    """What the run took in before is not known then."""
    call = {"config": {"input": {"q": "harvest"}}}
    taken = of_call(call, OPEN, model=False, output="harvest", succeeded=True)
    assert taken is not None
    for one in (taken, *(taken.told(said) for said in ({}, {"known": None}, {"known": "x"}))):
        found = one.look(Search())
        assert found is not None
        assert set(found.fields.values()) == {notice(None)}


def test_tel_20_what_flow_control_names_is_looked_for() -> None:
    call = {"config": {"input": {"q": "so take geheimhund"}}}
    taken = of_call(call, OPEN, model=False, output="geheimhund", succeeded=True)
    assert taken is not None
    search = Search()
    said = taken.told({"runs": [1], "known": ["geheimhund"]})
    for found in (said.look(search), _model("geheimhund", "geheimhund", search)):
        assert found is not None
        assert "geheimhund" not in str(found)


def test_tel_20_a_token_that_came_back_stays_known() -> None:
    search, call = Search(), {"config": {"input": {"q": "harvest"}}}
    _look(call, {"note": "opaque-token-a"}, search, given_with=("opaque-token-a",))
    _look(call, {"note": "harvest"}, search, given_with=("opaque-token-b",))
    later = _model("opaque-token-a harvest opaque-token-b", "harvest", search)
    assert "opaque-token-a" not in str(later)
    # One that stayed away is not remembered: each call has its own.
    assert "opaque-token-b" in later.fields[INPUT]


@pytest.mark.parametrize(
    "file",
    [
        {"encoding": "base64", "content": ENCODED * 5, "password": "geheimhund"},
        {"ref": "art_" + "0" * 32, "name": "a.pdf", "password": "geheimhund"},
        {"ref": "art_" + "0" * 32, "note": "password: geheimhund"},
        {"attachments": [{"name": "a.txt", "content": "password: geheimhund"}]},
        {"attachments": [{"name": "password", "value": "geheimhund"}]},
    ],
)
def test_tel_20_a_credential_beside_or_in_a_file_is_known_afterwards(file: Any) -> None:
    search = Search()
    found = _look({"config": {"input": {"q": "harvest"}}}, {"report": file}, search)
    assert "file left out" in found.fields[RESULT]
    assert "a.pdf" not in str(found) and "a.txt" not in str(found)
    assert "geheimhund" not in str(_model("so take geheimhund", "geheimhund", search))


@pytest.mark.parametrize(
    "value",
    [
        {"note": f"see {MARKER}", "rows": RECORDS * 6, "password": MARKER},
        f"see {MARKER}. " + "harvest 4711. " * 100_000 + f"password: {MARKER}",
        {"note": f"see {MARKER}", "text": "Muster 7\n" * 150_000 + f"password: {MARKER}\n"},
        [{"note": f"see {MARKER}"}, *RECORDS * 6, {"name": "password", "value": MARKER}],
    ],
    ids=["rows", "text", "text in a field", "list"],
)
def test_tel_20_far_more_is_looked_through_than_shown(value: Any) -> None:
    """A credential named behind all that is shown is known in front, and later."""
    search = Search()
    found = _look({"config": {"input": {"q": "x"}}}, value, search)
    assert (found.data_class, found.reason) == ("internal", "")
    assert len(found.fields[RESULT]) <= LIMIT
    assert "see (credential left out)" in found.fields[RESULT]
    later = _model("harvest", f"so take {MARKER}", search)
    assert "so take" in later.fields[OUTPUT] and MARKER not in str([found, later])


@pytest.mark.parametrize(
    "case", [c for c in CASES if c["expect"] == "gone"], ids=lambda case: str(case["name"])
)
def test_tel_20_a_text_is_cut_beside_credentials(
    monkeypatch: pytest.MonkeyPatch, case: dict[str, Any]
) -> None:
    """Wherever in a long text a credential stands, no piece ends within it."""
    longest = 4_000
    monkeypatch.setattr(trace_content, "LONGEST", longest)
    text = "".join(case["text"])
    step = max(1, len(text) // 12)
    for before in range(longest - len(text) - 20, longest + 10, step):
        whole = "ab " * (before // 3) + "\n" + text + "\n" + "cd " * 900
        search = Search()
        content = answered({"text": whole}, search)
        for word in case["secret"]:
            assert not _holds(content, word), (before, search.doubt)


@pytest.mark.parametrize("start", ['password: "', "-----BEGIN PRIVATE KEY-----\n", "password: "])
def test_tel_20_a_credential_longer_than_a_piece_is_not_shown(start: str) -> None:
    """No piece after the first says what its words are."""
    search = Search()
    found = _model("harvest", "harvest " * 500 + start + "nordwind ostwind " * 20_000, search)
    assert "nordwind" not in str(found)
    assert set(_model("harvest", "ostwind", search).fields.values()) == {notice(None)}


def test_the_pieces_of_a_text_are_the_text() -> None:
    for text in ("ab cd\n" * 5_000, "ab,cd;" * 5_000, "x" * 999 + " " + "y" * 999 + " "):
        parts = list(trace_credentials.pieces(text, 1_000))
        assert "".join(parts) == text
        assert max(map(len, parts)) <= 1_000  # noqa: PLR2004
    # Nowhere to cut, or a name everywhere.
    assert list(trace_credentials.pieces("x" * 5_000, 1_000))[-1] == ""
    assert list(trace_credentials.pieces("password x " * 5_000, 1_000))[-1] == ""


def test_tel_20_a_long_file_does_not_hide_the_rest() -> None:
    files = {
        "content_base64": "x" * trace_content.MOST,
        "report": {"encoding": "base64", "content": "x" * trace_content.MOST},
    }
    found = _look({"config": {"input": {"q": "harvest"}}}, {**files, "name": "harvest"}, Search())
    for content in found.fields.values():
        assert "harvest" in content
    assert found.fields[RESULT].count("(file left out)") == 2  # noqa: PLR2004


def test_tel_20_a_known_value_at_the_cut_is_not_shown_in_part() -> None:
    value = "opaque" + MARKER * 3
    for before in range(LIMIT - 60, LIMIT, 7):
        text = "w " * (before // 2) + value + " w" * 100
        assert MARKER not in answered({"text": text}, Search({value}))
        assert MARKER not in plain({"text": text}, Search({value}))


def test_tel_20_a_value_taken_out_is_looked_for_as_a_whole_and_in_its_words() -> None:
    search = Search()
    plain({"password": "geheimhund", "authorization": f"Token {MARKER}7"}, search)
    later = plain({"q": f"geheimhund and {MARKER}7"}, search)
    assert later.count(trace_credentials.LEFT_OUT) == 2  # noqa: PLR2004
    assert "geheimhund" not in later and MARKER not in later


def test_tel_20_an_answer_with_a_part_replaced_says_why() -> None:
    found = _model("what now", f"Passwort:\n{MARKER}\n", Search())
    assert (found.data_class, found.reason) == ("internal", "data_class")
    assert "what now" in found.fields[INPUT]


@pytest.mark.parametrize(
    "value",
    [
        {"headers": ["X-Api-Key", "sonnenblume"]},
        {"header": ["Host", "example.org", "Authorization", "Bearer sonnenblume"]},
        {"headers": ["Authorization", "Hausmarke sonnenblume"], "rows": [["a", "b"]]},
        {"fields": ["--password", "sonnenblume"]},
        {"keys": ["password", "sonnenblume7"]},
        {"headers": ["user", "password"], "data": {"rows": [["erika", "sonnenblume"]]}},
        {"headers": [["Cookie", "sid=sonnenblume"], ["Host", "example.org"]]},
    ],
)
def test_tel_20_a_value_among_names_is_found(value: Any) -> None:
    assert "sonnenblume" not in plain(value)


def test_tel_20_the_names_of_columns_stay() -> None:
    value = {"columns": ["password", "user"], "rows": [[MARKER, "erika"]]}
    content = plain(value)
    assert MARKER not in content
    assert json.loads(content)["columns"] == ["password", "user"]
    assert "erika" in content


def test_tel_20_a_reference_to_a_file_is_left_out_whole() -> None:
    value = {"ref": "art_" + "0" * 32, "name": "harvest.pdf"}
    assert "harvest" not in plain({"report": value})


def test_tel_20_the_token_of_the_step_is_looked_for_in_its_call() -> None:
    token = "opaque-" + MARKER
    call = {"config": {"input": {"q": f"with {token} in it"}}}
    found = _look(call, {"echo": token}, Search(), given_with=(token, None, {"a": "x"}))
    assert MARKER not in str(found)


def test_tel_20_settings_of_a_connection_are_looked_for_in_later_calls() -> None:
    search = Search()
    _look({"config": {"input": {"q": 1}}}, {"ok": True}, search, settings={"host": MARKER})
    assert MARKER not in str(_model(f"at {MARKER}", "harvest", search))


def test_short_values_are_not_looked_for() -> None:
    search = Search()
    _model("pin=1234 token: abc", "harvest", search)
    assert "1234 and abc" in _model("1234 and abc", "harvest", search).fields[INPUT]


def test_a_run_with_very_many_credentials_shows_nothing_more() -> None:
    search = Search()
    plain({f"password{n}": f"{MARKER}-{n}" for n in range(300)}, search)
    assert search.doubt


SETTING = "erp-host.example.org/päth?x=1"


@pytest.mark.parametrize(
    "text",
    [
        f"call {SETTING} now",
        "call " + quote(SETTING, safe="") + " now",
        "call " + quote_plus(SETTING) + " now",
        "call " + html.escape(SETTING) + " now",
        *(base64.b64encode(("x" * n + SETTING + "yz").encode()).decode() for n in range(4)),
        base64.urlsafe_b64encode(SETTING.encode()).decode(),
        json.dumps({"a": json.dumps({"b": SETTING})}),
    ],
)
def test_tel_20_what_the_worker_was_given_is_looked_for(text: str) -> None:
    search = Search()
    search.learn({"host": SETTING, "port": 5432, "tls": "on"}, None, ["x"])
    assert search.known == {SETTING}
    for found in (plain({"text": text}, search), answered({"text": text}, search)):
        assert trace_credentials.LEFT_OUT in found or notice(None) in found
        assert SETTING not in found and text not in found


# Cut to the longest that is looked through, below.
ENDLESS: list[Any] = [
    "password: " * 50_000,
    "password" * 60_000,
    "password = " * 50_000,
    "<password>" * 50_000,
    "<a" * 200_000,
    "<" * 400_000,
    "\\" * 400_000,
    'password\\"' * 50_000,
    'password="' * 50_000,
    "token token " * 50_000,
    'name", "' * 50_000,
    "%70" * 130_000,
    "&lt;" * 100_000,
    "pass;" * 80_000,
    "pass;" * 26_000 + "\n",
    "pass " * 26_000 + "\nx",
    "eyJ" * 130_000,
    "://a:" * 80_000,
    "[" * 400_000,
    "Passwort " * 50_000,
    "Passwort | " * 40_000,
    "password\n" * 50_000,
    "-p " * 130_000,
    "mysql " * 70_000,
    "Digest a=" * 50_000,
    "a.b-c_" * 70_000,
    "password," * 50_000,
    "name: password\n" * 30_000,
    '"' * 400_000,
    "PIN 12 34 " * 40_000,
    "a" * 400_000,
    "data:" * 80_000,
    "data:x;" * 60_000,
    "data:image/svg+xml,<svg " * 20_000,
    "-----BEGIN PRIVATE KEY-----" * 20_000,
    "a-" * 200_000,
    ("A" * 61 + "\n") * 5_000,
    "://" * 130_000,
    "Passwort geheimhund " * 20_000,
    "Passwort\ngeheimhund\n" * 20_000,
    "Passwort vergessen " * 20_000,
    "Passwort (" * 40_000,
    "bindpw " * 60_000,
    "Passwort lautet " * 30_000,
    ["password"] * 16_000,
    [{"a": {"b": {"columns": "x"}}}] * 1_800,
    [{"name": "password", "value": "x"}] * 3_000,
]
LONG = [v[: trace_content.LONGEST] if isinstance(v, str) else v for v in ENDLESS]


@pytest.mark.parametrize("value", LONG, ids=range(len(LONG)))
def test_credentials_are_looked_for_in_time(value: Any) -> None:
    search = Search({"abcdefgh", "pass;pass;x"})
    taken = of_call({"config": {"input": value}}, OPEN, model=False, output=value, succeeded=True)
    assert taken is not None and taken.trimmed().whole
    started = time.monotonic()
    _look({"config": {"input": value}}, {"text": value}, search)
    took = time.monotonic() - started
    print(f"took {took:.3f}")  # noqa: T201 - shown with -s
    assert took < 2  # noqa: PLR2004 - far above what it takes


@pytest.mark.parametrize("end", ["", "==", " and more", "\n" + ENCODED + "\n" + ENCODED])
def test_tel_20_long_encoded_data_is_left_out(end: str) -> None:
    assert ENCODED not in plain({"text": "start " + ENCODED + end})


def test_ordinary_text_stays() -> None:
    value = {
        "text": "Metadata: a, b. Order 4711 (password-free) for https://example.org/a?b=c",
        "max_tokens": 5,
        "token_usage": {"total": 7},
        "done": True,
        "none": None,
        "secretary": "E. M.",
    }
    kept = json.loads(plain(value))
    assert kept["text"] == value["text"]
    assert (kept["max_tokens"], kept["done"], kept["none"]) == (5, True, None)
    assert kept["secretary"] == "E. M."


@pytest.mark.parametrize("unit", ["ä ", "👩‍👩‍👧 ", "é ", '" ', "\\ ", "\x07 "])
def test_tel_20_long_texts_are_shortened_to_whole_characters(unit: str) -> None:
    long = unit * (trace_content.LONGEST // len(unit))
    for text in (plain({"text": long}), asked({"prompt": long}), answered({"text": long})):
        assert len(text) <= LIMIT
        assert SHORTENED in text
        before = text.split(SHORTENED)[0].encode().decode()
        assert not before.endswith(("‍", "👩"))
    json.loads(asked({"prompt": long}))
    json.loads(answered({"text": long}))


def test_half_characters_do_not_leave() -> None:
    for text in (plain({"text": "a\ud83db\x00"}), answered({"text": "a\ud83db\x00"})):
        assert text.encode()
        assert "\\u0000" not in text


@pytest.mark.parametrize("rounds", [1, 40, 200])
def test_many_messages_fit_and_stay_messages(rounds: int) -> None:
    call = {"id": "c", "name": "look_up", "arguments": {"q": "w " * 50}, "result": "r " * 200}
    config = {"system": "be brief", "prompt": "find it", "input": {"a": 1}}
    found = json.loads(asked({**config, "transcript": [{"text": None, "calls": [call]}] * rounds}))
    assert len(json.dumps(found, ensure_ascii=False, separators=(",", ":"))) <= LIMIT
    assert {m["role"] for m in found} <= {"system", "user", "assistant", "tool"}
    assert found[0]["parts"][0]["content"] == "be brief"
    for message in found:
        assert {p["type"] for p in message["parts"]} <= {
            "text",
            "tool_call",
            "tool_call_response",
        }


def test_what_a_model_was_asked_is_what_was_sent() -> None:
    call = {"id": "c", "name": "look_up", "arguments": {"q": 1}, "result": {"found": "x"}}
    config = {
        "system": "be brief",
        "prompt": "find it",
        "input": {"a": 1},
        "transcript": [{"text": "first", "calls": [call]}],
    }
    sent, found = tool_model.round_messages(config), json.loads(asked(config))
    assert [m["role"] for m in found] == [m["role"] for m in sent]
    assert found[1]["parts"] == [{"type": "text", "content": sent[1]["content"]}]
    assert found[2]["parts"][1]["arguments"] == '{"q": 1}'
    assert found[3]["parts"][0]["response"] == sent[3]["content"]


@pytest.mark.parametrize(
    "value",
    [
        "a" * 4_000_000,
        "data:" * 400_000,
        "data:x;" * 400_000,
        "data:image/svg+xml,<svg " * 100_000,
        "-----BEGIN PRIVATE KEY-----" * 100_000,
        "password" * 300_000,
        "a-" * 1_000_000,
        ("A" * 61 + "\n") * 50_000,
        "://" * 900_000,
        ["x"] * 1_000_000,
        {str(n): "y" for n in range(300_000)},
    ],
    ids=range(11),
)
def test_a_large_value_does_not_hold_up_the_worker(value: Any) -> None:
    """The copy is given up in the loop, and nothing of the value waits."""
    started = time.monotonic()
    taken = of_call({"config": {"input": value}}, OPEN, model=False, output=value, succeeded=True)
    assert taken is not None
    kept = taken.trimmed()
    assert time.monotonic() - started < 0.5  # noqa: PLR2004 - far above what it takes
    assert (kept.given, kept.gave, kept.whole) == (None, None, False)


def _content(output: Any = None, *, origins: object = OPEN, **more: Any) -> Content | None:
    call = {"config": {"input": {"a": MARKER}, "connection": "c1", "server": "s"}}
    given: dict[str, Any] = {"model": False, "succeeded": True, **more}
    found = of_call(call, origins, output=output, **given)
    return None if found is None else found.told(NOTHING_NAMED).look(Search())


def test_tel_20_an_error_of_a_target_is_no_content() -> None:
    found = _content({"class": "permanent", "message": "no such user"}, succeeded=False)
    assert found is not None
    assert set(found.fields) == {ARGUMENTS}
    asked_model = _content({"class": "x"}, succeeded=False, model=True)
    assert asked_model is not None
    assert set(asked_model.fields) == {INPUT}


def test_tel_20_a_model_told_of_an_error_shows_its_class_alone() -> None:
    """Class and code from the lists of Flow; a provider can write anything."""
    known = {"class": "forbidden", "code": "FLOW-TARGET-FORBIDDEN"}
    for given, shown in (
        ({"class": "permanent", "detail": {**known, "message": MARKER, "x": [MARKER]}}, known),
        (
            {"class": "permanent", "detail": {"class": MARKER, "code": MARKER}},
            {"class": "permanent"},
        ),
        ({"class": MARKER, "code": "FLOW-" + MARKER}, {"class": "other"}),
        (MARKER, {"class": "other"}),
        (None, {"class": "other"}),
    ):
        call = {"id": "c", "name": "look_up", "arguments": {}, "error": given}
        text = asked({"prompt": "harvest", "transcript": [{"text": "x", "calls": [call]}]})
        assert MARKER not in text
        assert json.loads(json.loads(text)[-1]["parts"][0]["response"]) == {"error": shown}


def test_only_the_input_of_a_call_is_shown() -> None:
    found = _content({"ok": True})
    assert found is not None
    assert json.loads(found.fields[ARGUMENTS]) == {"a": MARKER}
    assert json.loads(found.fields[RESULT]) == {"ok": True}


@pytest.mark.parametrize(
    "origins",
    [
        {},
        {"input": "internal", "output": None},
        {"input": ["internal"], "output": ["internal", False, 1]},
        {"input": ["INTERNAL", False], "output": [["internal"], False]},
        {"input": ["internal", None], "output": ["internal", 0]},
    ],
)
def test_tel_20_an_origin_that_makes_no_sense_hides_the_text(origins: object) -> None:
    found = _content({"b": MARKER}, origins=origins)
    assert found is not None
    assert MARKER not in str(found.attributes)
    assert found.reason


def test_tel_05_without_origins_there_is_no_content() -> None:
    assert _content({"b": MARKER}, origins=None) is None


@pytest.mark.parametrize("data_class", CLASSES)
def test_tel_20_a_model_call_by_class(data_class: str) -> None:
    origins = {"input": [data_class, False], "output": [data_class, False]}
    found = _content({"text": MARKER}, origins=origins, model=True)
    assert found is not None
    assert set(found.fields) == {INPUT, OUTPUT}
    assert (MARKER in str(found.attributes)) == (data_class in ("public", "internal"))
    assert trace_content.LONGEST == 2 * LIMIT
