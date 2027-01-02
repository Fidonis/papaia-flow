"""The texts of a model or tool call for the traces of debug (ADR 0242).

The worker makes them from the call as it was sent and from its result
(:mod:`papaia_flow_services.trace_preparation`), and judges them by the origins
flow-control handed out with the step (:mod:`papaia_flow_services.trace_sources`).

Left out in every class:

* files: attachments, references to artifacts, base64 and ``data:`` addresses;
  the text read from a file is a text like any other;
* credentials: fields named like one, and what is or may be one in a text
  (:mod:`papaia_flow_services.trace_credentials`), with the settings of the
  connection and the token of the step word by word. The secret of a connection
  never reaches a worker, and the provider takes it out of its answer (AR-60);
* what a call that failed gave back, also where a model is told of it in the next
  round: it can hold a message of the target. Its class and code are enough.

Long texts are shortened before they are encoded, never within a character.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from papaia_flow_contract.trace_content import (
    ARGUMENTS,
    INPUT,
    LIMIT,
    NOT_KNOWN,
    OUTPUT,
    RESULT,
    Content,
    Origin,
    judge,
    known,
    notice,
)
from papaia_flow_services import tool_model, trace_codes, trace_credentials
from papaia_flow_services.input_artifacts import REF
from papaia_flow_services.trace_credentials import Search, TooMuchWorkError, known_values

FILE = "(file left out)"
SECRET = trace_credentials.LEFT_OUT
DATA = "(embedded data left out)"
SHORTENED = "… (shortened)"
# Characters looked at of one call, far more than are shown. A call with more than that
# shows nothing (``TooLongError``).
MOST = 2_000_000
# A longer text is looked through in pieces: one search of a text lets nothing else of
# the worker run.
LONGEST = 2 * LIMIT
# The work for one call and for all calls of a run (``Search.count``). A call that
# fills both of its fields with 200 known values stays below the first. The clock is
# the last resort, for a form of text nobody thought of.
WORK_CALL = 20_000_000
WORK_RUN = 400_000_000
LOOK_S = 5.0
# What a value costs of the characters looked at, however short it is.
EACH = 16
# How deep a value is followed; the contract of Flow allows less.
DEPTH = 64
# How often JSON may be packed into a text of JSON and is still looked into.
PACKED = 16

_COLUMNS = frozenset({"columns", "cols", "fields", "spalten"})
# Names of columns beside rows; alone they can be a list of names and values.
_HEADERS = frozenset({"header", "headers"})
# Lists of names, in which a name is not followed by its value.
_NAMES = _COLUMNS | {"required", "optional", "keys", "names", "properties", "attributes"}
_FILE_KEY = re.compile(r"base64|^attachments?$|^anh[aä]nge?$", re.IGNORECASE)
_ADDRESS = re.compile(
    r"(?<!\w)data:[\w.+*-]{0,80}(?:/[\w.+*-]{0,80})?(?:;[^,;\s\"'<>]{0,80}){0,8},"
    r"(?:\s{0,8}<(?:svg|\?xml).*?(?:</svg>|\Z)|[^\s\"'<>)]*)",
    re.IGNORECASE | re.DOTALL,
)
_BLOB = 1000
_ENCODED_START = re.compile(r"[A-Za-z0-9+/_\r\n-]{1000}")
_ENCODED = re.compile(
    r"(?<![A-Za-z0-9+/_-])"
    r"(?:(?:[A-Za-z0-9+/_-]{60,}+\s{1,4}){2,}+[A-Za-z0-9+/_-]*+|[A-Za-z0-9+/_-]{200,}+)={0,2}"
)


def _parts_a_character(text: str, cut: int) -> bool:
    after, before = text[cut], text[cut - 1]
    return (
        bool(unicodedata.combining(after))
        or after in "‍︎️"
        or "\U0001f3fb" <= after <= "\U0001f3ff"
        or before == "‍"
    )


def shorten(text: str, longest: int) -> str:
    """At most ``longest`` characters of ``text``, whole ones, with a remark."""
    if len(text) <= longest:
        return text
    cut = max(0, longest - len(SHORTENED))
    for _ in range(16):
        if cut <= 0 or not _parts_a_character(text, cut):
            break
        cut -= 1
    return text[:cut] + SHORTENED


class TooLongError(Exception):
    """A value of which a part would not be looked at. Nothing of it is shown: a
    credential that part names may stand without its name before it."""


def _is_blob(text: str) -> bool:
    """The encoded bytes of a file: no text that could be looked through."""
    return len(text) > _BLOB and _ENCODED_START.match(text) is not None and " " not in text


def _is_file(value: Mapping[Any, Any]) -> bool:
    encodings = (value.get("encoding"), value.get("contentEncoding"))
    return bool(REF.match(str(value.get("ref", "")))) or any(
        str(e).lower() == "base64" for e in encodings
    )


@dataclass
class _Limit:
    """Counts what is looked at of one field."""

    left: int = MOST

    def took(self, work: int = 0) -> None:
        self.left -= max(EACH, work)
        if self.left < 0:
            raise TooLongError


@dataclass
class _Trim(_Limit):
    """Copies a value, unless it is more than will be looked at."""

    def value(self, value: Any, depth: int = 0, *, file: bool = False) -> Any:
        if isinstance(value, str):
            if file and _is_blob(value):
                return FILE
            self.took(len(value))
            return value
        self.took()
        if value is None or isinstance(value, bool | int | float):
            return value
        if depth >= DEPTH:
            raise TooLongError
        if isinstance(value, Mapping):
            file = file or _is_file(value)
            return {
                self.value(str(key), depth + 1): self.value(
                    item, depth + 1, file=file or _FILE_KEY.search(str(key)) is not None
                )
                for key, item in value.items()
            }
        if isinstance(value, list | tuple):
            return [self.value(item, depth + 1, file=file) for item in value]
        return self.value(str(value), depth)


@dataclass
class _Cleaner(_Limit):
    """Copies a value without what never leaves Flow."""

    search: Search = field(default_factory=Search)
    # Names of fields come again with each record.
    _names: dict[str, str] = field(default_factory=dict)
    # The columns of the table around that hold a credential.
    _places: frozenset[int] = frozenset()

    def name(self, name: str) -> str:
        if name not in self._names:
            self._names[name] = self.text(name)
        return self._names[name]

    def text(self, text: str, depth: int = 0) -> str:
        packed = self._packed(text, depth)
        if packed is not None:
            return packed
        self.took(len(text))
        # A half character cannot be sent.
        text = text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
        if len(text) <= LONGEST:
            return self._piece(text)
        out: list[str] = []
        for piece in trace_credentials.pieces(text, LONGEST):
            if out and out[-1].rstrip().endswith((SECRET, DATA)):
                break  # it may go on in this one
            out.append(self._piece(piece) if piece else notice(None))
            if out[-1] == notice(None):
                break
        else:
            return "".join(out)
        self.search.doubt = True
        return notice(None)

    def _piece(self, text: str) -> str:
        text = self.search.without(_ADDRESS.sub(DATA, text))
        return _ENCODED.sub(DATA, text)

    def _packed(self, text: str, depth: int) -> str | None:
        """A text that is JSON itself, cleaned as what it holds."""
        start = text[:200].lstrip()[:1]
        if start not in ("{", "[", '"') or len(text) > MOST or depth >= PACKED:
            return None
        self.search.count(len(text))
        try:
            value = json.loads(text)
        except (ValueError, RecursionError):
            return None
        if isinstance(value, str) and value == text:
            return None
        return _encoded(self.value(value, depth + 1))

    def value(self, value: Any, depth: int = 0) -> Any:
        if value is None or isinstance(value, bool | int | float):
            self.took()
            return value
        if isinstance(value, str):
            return self.text(value, depth)
        if depth >= DEPTH:
            raise TooLongError
        if isinstance(value, Mapping):
            return self._mapping(value, depth)
        if isinstance(value, list | tuple):
            return self._list(value, depth)
        return self.text(str(value))

    def _list(self, value: Sequence[Any], depth: int) -> list[Any]:
        """``["Authorization", "…"]``: a name and then its value. Of rows the first
        can name the columns."""
        out: list[Any] = []
        named, places = False, frozenset[int]()
        self.took()
        for number, item in enumerate(value):
            if (places or self._places) and isinstance(item, list):
                out.append(self._row(item, places or self._places, depth))
                continue
            out.append(self.taken(item) if named else self.value(item, depth + 1))
            named = not named and trace_credentials.names_the_next(item)
            if number == 0:
                places = trace_credentials.columns(item)
        return out

    def _row(self, row: list[Any], places: frozenset[int], depth: int) -> list[Any]:
        return [
            self.taken(item) if place in places else self.value(item, depth + 2)
            for place, item in enumerate(row)
        ]

    def _table(self, value: Mapping[Any, Any], within: int = 2) -> frozenset[int] | None:
        """The places of credentials in the rows of ``{"columns": …, "rows": …}``,
        also of ``{"schema": {"columns": …}, "rows": …}``; None without columns."""
        for key, item in value.items():
            if isinstance(item, list) and str(key).lower() in _COLUMNS | _HEADERS:
                return trace_credentials.columns(item)
        if not within:
            return None
        below = [self._table(v, within - 1) for v in value.values() if isinstance(v, Mapping)]
        found = [places for places in below if places is not None]
        return frozenset().union(*found) if found else None

    @staticmethod
    def _heads(name: str, value: Mapping[Any, Any]) -> bool:
        """Whether the list under ``name`` holds names alone."""
        low = name.lower()
        return low in _NAMES or (
            low in _HEADERS
            and any(isinstance(v, list) and v and isinstance(v[0], list) for v in value.values())
        )

    def _names_alone(self, item: list[Any], depth: int) -> list[Any]:
        """Names, which are not the values of the names before them, unless one clearly
        is a value."""
        out: list[Any] = []
        before = ""
        for column in item:
            if before and trace_credentials.is_clearly_a_value(column, before):
                out.append(self.taken(column))
                before = ""
                continue
            out.append(self.value(column, depth))
            before = column if trace_credentials.names_the_next(column) else ""
        return out

    def _mapping(self, value: Mapping[Any, Any], depth: int) -> Any:
        around, own = self._places, self._table(value)
        self._places = around if own is None else own
        try:
            return self._fields(value, depth)
        finally:
            self._places = around

    def _fields(self, value: Mapping[Any, Any], depth: int) -> Any:
        if _is_file(value):
            return self._file(value, depth)
        secret = trace_credentials.pair(value)
        pair = trace_credentials.is_pair(value)
        self.took()
        out: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if item in (None, "", [], {}) or isinstance(item, bool):
                out[self.name(name)] = item
            elif _FILE_KEY.search(name):
                out[self.name(name)] = self._file(item, depth + 1)
            elif name in secret or self._secret(name, item, pair=pair):
                out[self.name(name)] = self.taken(item)
            elif isinstance(item, list) and self._heads(name, value):
                out[self.name(name)] = self._names_alone(item, depth + 2)
            else:
                out[self.name(name)] = self.value(item, depth + 1)
        return out

    def _file(self, item: Any, depth: int) -> str:
        """Nothing of a file is shown. What it holds of credentials is known from then
        on, since a model may repeat it."""
        if depth >= DEPTH:
            raise TooLongError
        if isinstance(item, Mapping):
            secret, pair = trace_credentials.pair(item), trace_credentials.is_pair(item)
            for key, part in item.items():
                name = str(key)
                if name in secret or self._secret(name, part, pair=pair):
                    self.taken(part)
                else:
                    self._file(part, depth + 1)
        elif isinstance(item, list | tuple):
            for part in item:
                self._file(part, depth + 1)
        elif not (isinstance(item, str) and _is_blob(item)):
            self.value(item, depth)
        return FILE

    def taken(self, item: Any) -> str:
        self.search.take(item)
        return SECRET

    @staticmethod
    def _secret(name: str, item: Any, *, pair: bool) -> bool:
        if pair and name.lower() == "key":
            return False  # the name of the pair, judged with it
        return trace_credentials.named(name) and not trace_credentials.counts(name, item)


def _encoded(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


# A field before the known values are taken out: a text, or messages.
_Draft = str | list[dict[str, Any]]


def _finished(draft: _Draft, search: Search, given: Collection[str] = ()) -> str:
    """The field as it may be sent: without the known values, within its limit."""
    whole = draft if isinstance(draft, str) else _encoded(draft)
    cleaned = search.without_known(whole, given)
    if isinstance(draft, str):
        return shorten(cleaned, LIMIT) if cleaned is not None else _encoded(notice(None))
    if cleaned is None:
        part = {"type": "text", "content": notice(None)}
        return _encoded([{"role": draft[0]["role"], "parts": [part]}])
    return _fitted(draft if cleaned == whole else json.loads(cleaned))


def _plain(value: Any, search: Search) -> _Draft:
    return _encoded(_Cleaner(search=search).value(value))


def plain(value: Any, search: Search | None = None) -> str:
    """Arguments or a result as one text."""
    search = search or Search()
    return _finished(_plain(value, search), search)


def _message(message: Mapping[str, Any]) -> dict[str, Any]:
    """A message of the gateway in the form of the contract."""
    parts: list[dict[str, Any]] = []
    text = message.get("content")
    if message["role"] == "tool":
        answer = {"id": str(message.get("tool_call_id")), "response": str(text)}
        return {"role": "tool", "parts": [{"type": "tool_call_response", **answer}]}
    if text:
        parts.append({"type": "text", "content": str(text)})
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        named = {"id": str(call.get("id")), "name": str(function.get("name"))}
        parts.append({"type": "tool_call", **named, "arguments": str(function.get("arguments"))})
    return {"role": message["role"], "parts": parts}


def _shortened(message: dict[str, Any], longest: int) -> dict[str, Any]:
    parts = [
        {k: shorten(v, longest) if isinstance(v, str) else v for k, v in part.items()}
        for part in message["parts"]
    ]
    return {**message, "parts": parts}


def _fitted(messages: list[dict[str, Any]]) -> str:
    """Messages as JSON within the limit: long texts are shortened, and where
    that is not enough the middle is left out."""
    text, longest = _encoded(messages), LIMIT
    while len(text) > LIMIT and longest > 256:  # noqa: PLR2004 - the shortest worth reading
        longest //= 2
        text = _encoded([_shortened(m, longest) for m in messages])
    remark = {"role": "system", "parts": [{"type": "text", "content": SHORTENED}]}
    kept = len(messages)
    while len(text) > LIMIT:
        kept //= 2
        last = messages[-kept:] if kept > 1 else []
        first = messages[:1] if kept else []
        text = _encoded([_shortened(m, longest) for m in (*first, remark, *last)])
    return text


def _told(call: Any) -> Any:
    """A call of an earlier round without the message of its error."""
    if not isinstance(call, Mapping) or "error" not in call:
        return call
    return {**call, "error": trace_codes.words_of(call["error"])}


def asked(config: Mapping[str, Any], search: Search | None = None) -> str:
    """What a model was asked, as the gateway client sent it."""
    search = search or Search()
    return _finished(_asked(config, search), search)


def _asked(config: Mapping[str, Any], search: Search) -> _Draft:
    cleaner = _Cleaner(search=search)
    said = {k: cleaner.value(config[k]) for k in ("system", "prompt", "input") if k in config}
    rounds = config.get("transcript")
    if isinstance(rounds, list):
        said["transcript"] = [
            cleaner.value({**turn, "calls": [_told(call) for call in turn.get("calls") or []]})
            for turn in rounds
            if isinstance(turn, Mapping)
        ]
    return [_message(m) for m in tool_model.round_messages(said)]


def answered(output: Mapping[str, Any], search: Search | None = None) -> str:
    """What a model wrote."""
    search = search or Search()
    return _finished(_answered(output, search), search)


def _answered(output: Mapping[str, Any], search: Search) -> _Draft:
    cleaner = _Cleaner(search=search)
    parts: list[dict[str, Any]] = []
    if output.get("text"):
        parts.append({"type": "text", "content": cleaner.text(str(output["text"]))})
    for call in output.get("tool_calls") or []:
        if isinstance(call, Mapping):
            arguments = _encoded(cleaner.value(call.get("arguments")))
            named = {key: cleaner.text(str(call.get(key))) for key in ("id", "name")}
            parts.append({"type": "tool_call", **named, "arguments": arguments})
    return [{"role": "assistant", "parts": parts}]


def _origin(given: object) -> Origin:
    if isinstance(given, list) and len(given) == 2:  # noqa: PLR2004 - class and before
        return Origin(known(given[0]), given[1] is not False)
    return NOT_KNOWN


def _doubtful(origin: Origin) -> Origin:
    return Origin(None, origin.before)


@dataclass(frozen=True)
class CallContent:
    """A call and its result, with what it takes to judge them. Made by
    :func:`of_call`."""

    model: bool
    went_in: Origin
    came_out: Origin
    given: Any
    # None: the call failed, and what it gave back is not shown.
    gave: Any
    succeeded: bool
    # Settings of the connection, kept for the run, and what goes with this call
    # alone, such as the token of its step.
    settings: frozenset[str]
    alone: frozenset[str]
    # The credentials named in what the run and those connected to it took in, from
    # flow-control (``trace_known``). None: not said.
    known: frozenset[str] | None = None
    # False: too long to be looked at as a whole, so nothing of it is kept.
    whole: bool = True
    # What it takes of ``MOST``, once it is trimmed.
    size: int = 0

    @property
    def fields(self) -> tuple[str, ...]:
        both = (INPUT, OUTPUT) if self.model else (ARGUMENTS, RESULT)
        return both if self.succeeded else both[:1]

    def told(self, answer: Mapping[str, Any]) -> CallContent:
        known = answer.get("known")
        if not isinstance(known, list):
            return self
        return replace(self, known=known_values(known))

    def trimmed(self) -> CallContent:
        """A copy, without its values if it is too long."""
        trim = _Trim()  # one for both
        try:
            given, gave = trim.value(self.given), trim.value(self.gave)
        except TooLongError:
            return replace(self, given=None, gave=None, whole=False)
        return replace(self, given=given, gave=gave, size=MOST - trim.left)

    def look(self, search: Search) -> Content | None:
        """The content of the span. ``search``: what is known of the credentials of
        the run; it learns from this call. Runs in a thread of its own.

        Where a credential could not be taken out of a text, what came out of that
        call and everything after it has no known class: it may repeat it."""
        search.learn(*self.settings, *(self.known or ()))
        in_doubt = search.doubt or search.lost or self.known is None
        search.limit = min(search.work + WORK_CALL, WORK_RUN)
        search.until = time.monotonic() + LOOK_S
        try:
            if not self.whole:
                raise TooLongError
            texts, replaced = self._texts(search)
        except (TooMuchWorkError, TooLongError):
            search.doubt = True
            return not_looked_through(self)
        origins = [self.went_in, self.came_out]
        if in_doubt:
            origins = [_doubtful(origin) for origin in origins]
        elif replaced[0]:
            origins[1] = _doubtful(origins[1])
        found = dict(zip(texts, zip(texts.values(), origins, strict=False), strict=True))
        return judge(found, [key for key, part in zip(texts, replaced, strict=True) if part])

    def _texts(self, search: Search) -> tuple[dict[str, str], list[bool]]:
        """The fields, and in which of them a part was replaced. Each text is
        looked through once; the known values are taken out at the end, because
        one that is named in the result can stand in the arguments without a name."""
        makers: list[Callable[[], _Draft]] = [
            lambda: _asked(self.given, search) if self.model else _plain(self.given, search),
            lambda: _answered(self.gave, search) if self.model else _plain(self.gave, search),
        ]
        drafts: list[_Draft] = []
        replaced: list[bool] = []
        before, search.doubt = search.doubt, False
        for make in makers[: len(self.fields)]:
            drafts.append(make())
            replaced.append(search.doubt)
            before, search.doubt = before or search.doubt, False
        texts = {}
        for number, (key, draft) in enumerate(zip(self.fields, drafts, strict=True)):
            texts[key] = _finished(draft, search, self.alone)
            replaced[number] = replaced[number] or search.doubt
            before, search.doubt = before or search.doubt, False
        # More values than are looked for count as doubt from here on.
        search.doubt = before or len(search.known) > trace_credentials.KNOWN_MOST
        return texts, replaced


def not_looked_through(call: CallContent) -> Content | None:
    """Nothing of it is shown, and neither is what may repeat it."""
    return judge({key: ("", Origin(None)) for key in call.fields})


_ASKED = ("system", "prompt", "input", "transcript")


def _learning(teach: Callable[[], object], search: Search) -> None:
    """One thread does this for all runs, so it may take less work than a look."""
    search.limit = search.work + WORK_CALL // 4
    search.until = time.monotonic() + LOOK_S / 4
    try:
        teach()
    except (TooMuchWorkError, TooLongError, ValueError, RecursionError):
        search.doubt = True


def learn_texts(texts: Collection[str], search: Search) -> None:
    """For flow-control: teaches ``search`` the credentials that values, as JSON, name.
    Where that is not clear it is in doubt."""
    _learning(lambda: [_Cleaner(search=search).value(json.loads(t)) for t in texts], search)


def learn_call(config: Any, search: Search, *, model: bool) -> None:
    """The same for what a call is given."""
    given = _given(config if isinstance(config, Mapping) else {}, model=model)
    _learning(lambda: _asked(given, search) if model else _plain(given, search), search)


def _given(config: Mapping[str, Any], *, model: bool) -> Any:
    if model:
        return {key: config[key] for key in _ASKED if key in config}
    return config.get("input", {})


def of_call(  # noqa: PLR0913 - the facts of one call
    call: Mapping[str, Any],
    origins: object,
    *,
    model: bool,
    output: Any,
    succeeded: bool,
    settings: Any = None,
    given_with: tuple[Any, ...] = (),
) -> CallContent | None:
    """The content of the span of ``call``, to be looked through later; None
    without ``origins``: no content of the run may be recorded. ``settings``: of
    the connection; ``given_with``: what goes with this call alone."""
    if not isinstance(origins, Mapping):
        return None
    found = call.get("config")
    config: Mapping[str, Any] = found if isinstance(found, Mapping) else {}
    given, gave = _given(config, model=model), output
    if model:
        gave = output if isinstance(output, Mapping) else {}
        gave = {key: gave[key] for key in ("text", "tool_calls") if key in gave}
    return CallContent(
        model,
        _origin(origins.get("input")),
        _origin(origins.get("output")),
        given,
        gave if succeeded else None,
        succeeded,
        known_values(settings),
        known_values(*given_with),
    )
