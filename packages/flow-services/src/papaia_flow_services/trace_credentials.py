"""Takes credentials out of texts before they become content of a trace (ADR 0242).

Nobody can find every credential in a free text. So the rule is: what is named
like a credential is taken out where it is clear where its value ends. Where
it is not clear, the whole text is replaced by the notice for an unknown class
(:attr:`Search.doubt`). A text that loses too much is a debug with less in it;
one that loses too little cannot be taken back.

A :class:`Search` also knows values: what the worker was given for a call, such
as the settings of the connection and the token of the step, and every value it
has taken out before. They are looked for word by word, also as Base64 and
encoded for an address. It stands in memory alone. What was changed in another
way, such as spelled backwards, is not found, nor is a password in a sentence
that looks like an ordinary word.

Every search takes a time that grows with the length of the text alone.
"""

from __future__ import annotations

import base64
import html
import json
import math
import re
import time
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, quote_plus, unquote_plus

from papaia_flow_contract.trace_content import notice

LEFT_OUT = "(credential left out)"
# Shorter settings are words such as ``de`` or ``true``.
KNOWN_MIN = 6
# One that follows its name without a sign has at least as many.
BESIDE_MIN = 4
# More values than that in one run: nothing more is looked for, nothing shown.
KNOWN_MOST = 200
# Counted for each text besides its characters.
WORK_EACH = 16
# Where a long text may be cut, how far on both sides no credential may be, and how often
# another place is looked for.
_BREAKS = "\n ,;"
_NEAR = 1000
_TRIES = 32
# A name of a field in a list of pairs, and how the two parts are called.
_NAME_MAX = 64
# A longer value is remembered as a whole only.
_LEARNT_MAX = 1000
# Words looked at for the first that is none of an ordinary sentence.
_FIRST = 20
_APART = re.compile(r"[\s;,<>&\"']+")
_SCHEMES = frozenset({"basic", "bearer", "digest", "negotiate", "token", "apikey", "api-key"})
# The parts of a cookie or of the answer to a challenge, and those that are no credential.
_SETTING = re.compile(r"(?:^|[;,\s])\s{0,8}([\w.$-]{1,80})=\"?([^;,\"\s]++)")
_ORDINARY_WORDS = (
    "path domain expires max-age samesite priority version lang language locale theme secure "
    "httponly partitioned username realm uri algorithm qop nc signedheaders"
)
_ORDINARY = frozenset(_ORDINARY_WORDS.split())
# What names the token that follows.
_HEADER = re.compile(r"auth(?:ori[sz]ation)?[\"']?\s{0,8}[:=]\s{0,8}[\"']?\Z", re.IGNORECASE)
_PAIR_NAMES = frozenset({"name", "key", "field", "header", "id", "parameter", "feld"})
_PAIR_VALUES = frozenset({"value", "val", "content", "data", "text", "wert", "inhalt", "default"})

_COUNTED = r"tokens?(?![a-z])"
_WORD = (
    r"passw|pass[-_ ]?(?:phrase|code)|(?<![a-z])(?:pass|pw)(?![a-z])|kennw(?:o|ö|oe)rt|pwd"
    r"|secret(?!ar)|(?<![a-z])geheimnis"
    r"|(?:api|access|account|private|signing|shared)[-_ ]?keys?(?![a-z])"
    r"|zugangs(?:daten|code|schl)|anmeldedaten|credential|authori[sz]ation|cookie|bearer"
    r"|(?<![a-z])(?:otp|pin|tan|bindpw)(?![a-z])"
    r"|(?:einmal|bestätigungs|sicherheits|wiederherstellungs)[-_ ]?code"
    r"|(?:verification|security|recovery|one[-_ ]?time|login)[-_ ]?code"
    r"|(?:wiederherstellungsschl(?:ü|ue)ssel|recovery[-_ ]?key)|wlan[-_ ]?schl(?:ü|ue)ssel"
    r"|wi-?fi[-_ ]?key|identified\s{1,4}by|signature|x-amz-"
    r"|(?<![a-z])(?:sig|csrf|xsrf)(?![a-z])|session[-_ ]?id|nonce(?![a-z])|"
) + _COUNTED
_NAMED = re.compile(_WORD, re.IGNORECASE)
_ONLY_COUNTED = re.compile(_COUNTED, re.IGNORECASE)
# Names that say it only when they stand alone.
_ALONE = frozenset({"auth", "schlüssel", "sid"})
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_INVISIBLE = dict.fromkeys((0x200B, 0x2060, 0xFEFF, 0x00AD))

_TOKENS = re.compile(
    r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----"
    r"|\b(?:bearer|basic)\s+[A-Za-z0-9+/_.~-]{8,}+={0,2}"
    r"|\beyJ[A-Za-z0-9_-]{8,}+\.[A-Za-z0-9_-]++(?:\.[A-Za-z0-9_-]*+)?"
    r"|\b(?:sk|pk|rk|gh[opsu]|github_pat|glpat|xox[abeoprs]|whsec)[-_][A-Za-z0-9_-]{10,}+"
    r"|(?<=://)[^\s/@:\"'<>]{0,200}+:[^\s/@\"'<>]{1,200}+(?=@)"
    r"|\bDigest\s+\w{1,40}+=[^\n]*+"
    r"|(?<!\S)(?:-u|--user)[=\s]\s{0,8}+[^\s:]{1,80}+:\S++",
    re.IGNORECASE,
)
# Addresses whose path is the credential.
_IN_PATH = re.compile(
    r"(hooks\.slack\.com/(?:services|workflows|triggers)/|webhook\.office\.com/webhookb2/"
    r"|discord(?:app)?\.com/api/webhooks/|api\.telegram\.org/(?:file/)?bot)([^\s\"'<>?#]++)",
    re.IGNORECASE,
)
_SHORT_OPTION = re.compile(
    r"(\b(?:mysql\w*|mariadb[\w-]*|sshpass)\b[^\n]{0,100}?\s-p\s{0,8}+)([^\s-]\S*+)", re.IGNORECASE
)
_KEY_END = re.compile(r"-----END [A-Z ]{0,40}-----")
_CLOUD_KEY = re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{12,}")
# Names in an address that are ordinary words elsewhere.
_IN_ADDRESS = re.compile(
    r"([?&](?:key|code|auth|sid|pin)=)(?!\(cred)([^&#\s\"'<>]++)", re.IGNORECASE
)

_TAG = re.compile(r"<((?:[\w.-]{1,80}:)?[\w.-]{1,80})((?:\s[^<>]*+)?)>")
# What follows a name: a sign, or a verb. Not the one of an address.
_SIGN = re.compile(
    r"[^\n:=：＝<>]{0,48}?(?:(?P<sign>[:=：＝])(?!//)|\b(?:ist|sind|lautet|lauten|is|are|was|war)\b(?!\s*[:=：＝]))"
)
_QUOTED = re.compile(r"\"(?:[^\"\\]|\\.)*+\"|'(?:[^'\\]|\\.)*+'", re.DOTALL)
_BRACED = re.compile(r"\{[^{}\n\"']*+\}")
_LETTER = re.compile(r"[^\W\d_]")
_NUMBER = re.compile(r"-?\d++(?:[.,]\d++)?(?=[\s,;&}\])\"'.]|$)")
# A name in quotes before a colon: a field, also where the text around is no JSON.
_KEY = re.compile(r"[\"']([\w.-]{1,64})(\\*)[\"']\s{0,8}:\s{0,8}")
_NO_TEXT = re.compile(r"(?:(-?\d{1,40})(?:\.\d+)?|true|false|null|None|True|False)(?=[\s,}\]]|$)")
_SPACE = re.compile(r"[^\S\n]*+")
# The name stands where a value stands: {"name": "X-Api-Key", …
_AS_VALUE = re.compile(r"[\w.-]{0,40}\\*+[\"']\s*+[,}\]]")
# The name heads a column of a table whose rows follow.
_COLUMN = re.compile(r"[\w .-]{0,40}[\"']?[^\S\n]*+(?:[,;\t|]|\r?\n)")
_ROW_BELOW = re.compile(r"\n\s*+\S")
# ``- name: DB_PASSWORD`` and its value in the next line.
_YAML_PAIR = re.compile(
    r"[\w.-]{0,40}[\"']?[^\S\n]*+\n[^\S\n]*+[\"']?(?:value|val|content|wert)[\"']?\s{0,8}(?P<sign>:)",
    re.IGNORECASE,
)
# A number may be written in groups.
_GROUPS = r"\d{2,4}(?:[ -]\d{2,4}){1,3}(?!\w)"
_SAYS = re.compile(r"[^\S\n]++(" + _GROUPS + r"|\S++)")
# ``Passwort (x)``, ``| Passwort | x |``, ``Passwort`` and ``x`` in the next line.
_LAYOUT = re.compile(
    r"[\w-]{0,40}+[*`\"']{0,4}+[\s|/]{1,80}+[(\[`*\"'|]{0,4}+"
    r"(" + _GROUPS + r"|[^\s`|)\]\"'<>]++)"
)
# The name of one password. Whatever word follows it is taken for the password, except
# those of ``FOLLOWERS``.
_PASSWORD = re.compile(
    r"(?:passwor[dt]|passwd|pass|passphrase|pwd|pw|psk|kennw(?:o|ö|oe)rt|geheimnis)(?![\w-])",
    re.IGNORECASE,
)
_BESIDE = re.compile(
    r"(?P<quote>[\"'`*]{0,2})(?:[^\S\n]{1,8}|[^\S\n]{0,8}[|/\u2013-][^\S\n]{0,8}|(?=[(\[]))"
    r"(?P<open>[(\[\"'`*]{0,3})(?=[^\s:=：＝|,;.?)])"
)
_NEXT_LINE = re.compile(
    r"[\"'`*]{0,2}[^\S\n]{0,8}\r?\n\s{0,8}(?P<open>[\"'`*]{0,3})(?=[^\s:=：＝|,;.?)<])"
)
_ONLY_NAME = re.compile(r"[\s#>*_\"'`-]{0,20}[\w.-]{0,40}")
_CLOSED_BY = {"(": ")", "[": "]", '"': '"', "'": "'", "`": "`", "*": "*"}
# Words that follow the word password in ordinary sentences, names of fields and links. The
# list is part of ``credential_cases.json``, which is shared with the workplace.
_FOLLOWERS = (
    "a ab abgelaufen ablaufen aendern again alle als am an and anfordern anlegen anzeigen "
    "are as at auf aufgerufen aus authentication be beantragen before bei beim bitte box "
    "but by can cannot change changed check correct darf das deaktivieren dem den der des "
    "die dient does durch ein eine einer eines eingeben eingegeben einrichten entry "
    "erforderlich ergänzen erhalten erneuern erneut erstellen erzeugen es expired expires "
    "falsch false fehlt festlegen field file for form from funktioniert für gab ganz "
    "geheim gehört gelten gesetzt gespeichert gesperrt geändert gibt gilt habe haben has "
    "hash hashing hat hatte have hint hinterlegen hinterlegt ich if ihr im immer in "
    "incorrect input ins into invalid is ist it ja kann kein keine kommt konnte korrekt "
    "laut lautet leer leider length liegt login lässt manager may mehr mein missing mit "
    "mitteilen muss must nach needs nein neu nicht nie no noch none not notieren "
    "notwendig null nur nötig ob oder of ohne on only optional or pflicht pflichtfeld "
    "policies policy prompt protected protection prüfen recovery required requirements "
    "reset resets richtig rules schicken security sein seit selbst senden setting "
    "settings setzen should sich sicher sie siehe sind so soll sollte speichern steht "
    "stimmt str strength string teilen testen that the then this to too true um unbekannt "
    "und ungültig unter until using vergeben vergessen verloren verwenden via vom von vor "
    "war was wechseln weitergeben wenn werden when where which wichtig wie wieder will "
    "wird with without wo works wrong wurde yes you your zu zum zur zurückgesetzt "
    "zurücksetzen ändern über "
)
FOLLOWERS = frozenset(_FOLLOWERS.split())
_QUOTED_BESIDE = re.compile(r"[\w-]{0,40}+[^\S\n]{1,8}+[`\"']([^\n`\"']{1,200}+)[`\"']")
# The setting of a directory: whatever follows is the password.
_BINDPW = re.compile(r"[^\S\n]++(?![:=])([^\n]++)")
_DIGITS = re.compile(r"\d{4,12}|" + _GROUPS)
_NEXT_PART = re.compile(r"[?&/]")
# What could be a credential by its look: letters with digits, or odd signs.
_ODD = re.compile(r"(?=\S*\d)(?=\S*[^\W\d_])\S{4,}|\S*[#$%^&*@!]\S+")
_AROUND = ".,;:!?\"'()[]{}<>"
_SENTENCE_END = re.compile(r"[.?!;]\s")
_OPTION = re.compile(r"[\w-]{0,40}+[^\S\n]++(\"(?:[^\"\\]|\\.)*+\"|'[^']*+'|[^\s\"'-]\S*+)")
_SEPARATED = re.compile(r"[,;\t|]")


class TooMuchWorkError(Exception):
    """A content, or all of a run, takes more work than it may."""


@dataclass
class Search:
    """What is known of the credentials of a run. Lives in memory alone."""

    known: set[str] = field(default_factory=set)
    # A credential stands in a text it could not be taken out of.
    doubt: bool = False
    # A call was not looked through at all. Set beside the thread that looks.
    lost: bool = False
    # Work done so far: characters looked at, and some for each text. Counted, so
    # that the same content is always treated the same, on a slow machine too.
    work: int = 0
    # The work after which to give up, and the last resort by the clock.
    limit: float = math.inf
    until: float = math.inf
    # The spellings of each known value, worked out once.
    _spelled: dict[str, tuple[set[str], set[str]]] = field(default_factory=dict)

    def count(self, work: int) -> None:
        self.work += work + WORK_EACH
        if self.work > self.limit or time.monotonic() > self.until:
            raise TooMuchWorkError

    def learn(self, *values: Any) -> None:
        for value in known_values(*values):
            self.known.add(value)
            for part in value.split() if len(value) <= _LEARNT_MAX else ():
                word = part.strip(_AROUND)
                if len(word) >= KNOWN_MIN and _ODD.fullmatch(word):
                    self.known.add(word)
        if len(self.known) > KNOWN_MOST:
            self.doubt = True

    def take(self, value: Any) -> None:
        """Learns what stood behind the name of a credential. The line may go on after
        it, so the first word that is none of an ordinary sentence counts alone too."""
        todo = [value]
        while todo:
            item = todo.pop()
            if isinstance(item, Mapping):
                todo += item.values()
            elif isinstance(item, list | tuple):
                todo += item
            elif item is not None and not isinstance(item, bool):
                self._take(str(item))  # a number can be a credential as well

    def _take(self, text: str) -> None:
        said = [p.strip(_AROUND + "`*|") for p in _APART.split(text[:_LEARNT_MAX])[:_FIRST]]
        said = [word for word in said if any(c.isalnum() for c in word)]
        unusual = [word for word in said if word.lower() not in FOLLOWERS | _SCHEMES]
        # ``ApiKey 48291375``: of two words the first may name the kind.
        words = unusual if len(said) == 2 else unusual[:1]  # noqa: PLR2004
        for found in _SETTING.finditer(text):
            if found[1].lower() not in _ORDINARY:
                words.append(found[2].rstrip("="))
        self.known |= {word for word in words if len(word) >= KNOWN_MIN}
        self.learn(text)

    def join(self, other: Search) -> None:
        """Takes over what was found in a run that turned out to belong to this one."""
        self.known |= other.known
        self.doubt = self.doubt or other.doubt or len(self.known) > KNOWN_MOST
        self.lost = self.lost or other.lost
        self.work += other.work

    def without(self, text: str) -> str:
        """``text`` without what is named like a credential or has the form of
        one; the notice where that cannot be told apart."""
        self.count(len(text))
        cleaned = _without(text.translate(_INVISIBLE), self)
        if cleaned is None:
            self.doubt = True
            return notice(None)
        return cleaned

    def without_known(self, text: str, given: Collection[str] = ()) -> str | None:
        """A whole field of a content without every known value, in one pass;
        ``given``: values that count for this call alone. None: one stands in
        a longer Base64 text, where it cannot be cut out."""
        for value in self.known:
            if value not in self._spelled:
                self._spelled[value] = _spellings(value)
        alone = {v: _spellings(v) for v in given}
        for value, (plain, inside) in alone.items():
            # What was given for this call stands in it: it may come again later.
            if any(part in text for part in plain | inside):
                self.known.add(value)
        spelled = [*(self._spelled[v] for v in self.known - alone.keys()), *alone.values()]
        self.count(len(text) * (1 + len(spelled) // 32))
        found: list[str] = []
        for plain, inside in spelled:
            if any(part in text for part in inside - plain):
                self.doubt = True
                return None
            found += [part for part in plain if part in text]
        for part in sorted(found, key=len, reverse=True):  # one may hold another
            text = text.replace(part, LEFT_OUT)
        return text


def _spoken(name: str) -> str:
    return _CAMEL.sub("_", name)


def named(name: str) -> bool:
    """Whether a field of this name holds a credential."""
    text = _spoken(name.translate(_INVISIBLE))
    return text.strip().lower() in _ALONE or _NAMED.search(text) is not None


def counts(name: str, value: Any) -> bool:
    """Numbers of tokens: a measurement, no token."""
    rest = _ONLY_COUNTED.sub("", _spoken(name))
    if rest == _spoken(name) or _NAMED.search(rest) is not None:
        return False
    if isinstance(value, Mapping):
        return all(counts(name, item) for item in value.values())
    if isinstance(value, int) and _spoken(name).lower().endswith("token"):
        return len(str(abs(value))) < KNOWN_MIN
    return value is None or isinstance(value, int | float)


def pair(value: Mapping[Any, Any]) -> frozenset[str]:
    """The fields of ``{"name": "X-Api-Key", "value": …}`` that hold the
    credential; empty for any other mapping."""
    names = {str(key): str(key).lower() for key in value}
    for key, low in names.items():
        said = value[key]
        if low in _PAIR_NAMES and isinstance(said, str) and _a_name(said):
            return frozenset(k for k, other in names.items() if other in _PAIR_VALUES)
    return frozenset()


def is_pair(value: Mapping[Any, Any]) -> bool:
    low = {str(key).lower() for key in value}
    return bool(low & _PAIR_NAMES and low & _PAIR_VALUES)


def columns(names: Any) -> frozenset[int]:
    """The places in a row of a table that hold a credential, by the names of
    its columns."""
    if not isinstance(names, list):
        return frozenset()
    found = set()
    for place, name in enumerate(names):
        said = name.get("name") if isinstance(name, Mapping) else name
        if isinstance(said, str) and _a_name(said):
            found.add(place)
    return frozenset(found)


def _a_name(text: str) -> bool:
    return len(text) <= _NAME_MAX and named(text) and not re.search(r"[\s:=]", text.strip())


def names_the_next(item: Any) -> bool:
    """An item of a flat list of names and values."""
    return isinstance(item, str) and _a_name(item)


def is_clearly_a_value(item: Any, name: str) -> bool:
    """Whether ``item`` is the value of the ``name`` before it, in a list that should
    hold names alone."""
    if not isinstance(item, str):
        return False
    words = item.split()
    header = re.search(r"cookie|authori[sz]ation", name, re.IGNORECASE) is not None
    return (
        name.startswith("-")
        or "=" in item
        or any(_ODD.fullmatch(word) or _DIGITS.fullmatch(word) for word in words)
        or (header and len(words) > 1)
    )


def _spellings(value: str) -> tuple[set[str], set[str]]:
    """How a known value can stand in a text: as it is or for an address, and
    inside a longer Base64 text, where it cannot be cut out."""
    raw = value.encode("utf-8", "replace")
    plain = {value, quote(value, safe=""), quote(value), quote_plus(value), html.escape(value)}
    plain.add(json.dumps(value)[1:-1])
    packed = json.dumps(value, ensure_ascii=False)[1:-1]
    # Once as in a text of JSON, and once as in JSON packed into such a text.
    plain |= {packed, json.dumps(packed, ensure_ascii=False)[1:-1]}
    inside = set()
    for before in range(3):
        encoded = base64.b64encode(b"\0" * before + raw).decode()
        # Only the characters that the value alone decides.
        part = encoded[(before * 8 + 5) // 6 : (before + len(raw)) * 8 // 6]
        inside |= {part, part.replace("+", "-").replace("/", "_")}
    return plain, inside


def known_values(*sources: Any) -> frozenset[str]:
    """The texts in ``sources`` that are long enough to look for."""
    found: set[str] = set()
    todo = list(sources)
    while todo:
        value = todo.pop()
        if isinstance(value, Mapping):
            todo += value.values()
        elif isinstance(value, list | tuple):
            todo += value
        elif isinstance(value, str) and len(value) >= KNOWN_MIN:
            found.add(value)
    return frozenset(found)


def pieces(text: str, longest: int) -> Iterator[str]:
    """``text`` in parts of at most ``longest`` characters. None ends within a word or near
    what is taken for a credential; an empty one where that cannot be had."""
    at = 0
    while len(text) - at > longest:
        end = at + longest
        for _ in range(_TRIES):
            found = max(text.rfind(c, end - _NEAR, end) for c in _BREAKS)
            if found < 0:
                found = end
            else:
                near = text[max(at, found + 1 - _NEAR) : found + 1 + _NEAR]
                if _without(near, Search()) == near:
                    break
            end = found - _NEAR // 2
        else:
            yield ""
            return
        yield text[at : found + 1]
        at = found + 1
    yield text[at:]


def _without(text: str, search: Search) -> str | None:
    if _CLOUD_KEY.search(text):
        return None
    cleaned = _cleaned(text, search)
    if cleaned is None:
        return None
    for sign, decode in (("%", unquote_plus), ("&", html.unescape)):
        # What only shows once decoded cannot be cut out of the encoded text.
        plainly = decode(text) if sign in text else text
        if plainly != text:
            other = _cleaned(plainly, search)
            if other is None or other.count(LEFT_OUT) > cleaned.count(LEFT_OUT):
                return None
    return cleaned


def _cleaned(text: str, search: Search) -> str | None:
    found: str | None = _without_tokens(text, search)
    for step in (_without_elements, _without_fields, _without_named):
        found = step(found, search) if found is not None else None
    if found is None:
        return None

    def taken(part: re.Match[str]) -> str:
        search.take(part[2])
        return part[1] + LEFT_OUT

    for form in (_IN_ADDRESS, _IN_PATH):
        found = form.sub(taken, found)
    if " -p" in found:
        found = _SHORT_OPTION.sub(taken, found)
    return found


def _without_tokens(text: str, search: Search) -> str:
    out, at = [], 0
    while (found := _TOKENS.search(text, at)) is not None:
        out += [text[at : found.start()], LEFT_OUT]
        at = found.end()
        if found[0].startswith("-----"):
            end = _KEY_END.search(text, at)
            at = len(text) if end is None else end.end()
        token = text[found.start() : at]
        # ``basic knowledge`` goes here, but is no credential to look for later.
        named = _HEADER.search(text, max(0, found.start() - 40), found.start()) is not None
        sure = named or token[:6].lower() == "digest" or token.split()[-1].isdigit()
        (search.take if sure else search.learn)(token)
    return "".join([*out, text[at:]])


def _without_elements(text: str, search: Search) -> str | None:
    """Elements of XML named like a credential lose their content; None where
    one has no end."""
    if "<" not in text:
        return text
    out, at = [], 0
    while (found := _TAG.search(text, at)) is not None:
        name = found[1]
        if not named(name.rpartition(":")[2]):
            at_next = found.end(1)
            out.append(text[at:at_next])
            at = at_next
            continue
        out += [text[at : found.start()], f"<{name}>{LEFT_OUT}"]
        at = found.end()
        if found[2].endswith("/"):
            continue
        end = text.find(f"</{name}>", at)
        if end < 0:
            return None
        search.take(text[at:end].strip())
        # The end tag is taken along, so that its name is not looked at.
        out.append("</>")
        at = end + len(name) + 3
    return "".join([*out, text[at:]])


def _without_fields(text: str, search: Search) -> str | None:
    """Fields of JSON within a text whose names say it only as the name of a field, such
    as ``auth`` or ``accessTokenValue``; None where the value is no plain text."""
    out, at = [], 0
    seen: dict[str, bool] = {}
    for found in _KEY.finditer(text):
        name = found[1]
        if name not in seen:
            seen[name] = _NAMED.search(name) is None and named(name)
        if not seen[name] or found.start() < at:
            continue
        value = _NO_TEXT.match(text, found.end())
        if value is not None and (value[1] is None or counts(name, int(value[1]))):
            continue
        value = value or (None if found[2] else _QUOTED.match(text, found.end()))
        if value is None:
            return None
        search.take(value[0].strip("\"'"))
        out += [text[at : found.end()], f'"{LEFT_OUT}"']
        at = value.end()
    return "".join([*out, text[at:]])


@dataclass
class _Line:
    """The line of a name, found once for all names in it: a line can be very long."""

    text: str
    start: int = 0
    end: int = -1
    rows_below: bool = False

    def reach(self, word: re.Match[str]) -> None:
        if word.end() > self.end:
            self.start = self.text.rfind("\n", 0, word.start()) + 1
            self.end = _line_end(self.text, word.end())
            self.rows_below = _ROW_BELOW.match(self.text, self.end) is not None

    def heads_a_table(self, name_end: int) -> bool:
        return (
            self.rows_below
            and _COLUMN.match(self.text, name_end) is not None
            and _SEPARATED.search(self.text, self.start, self.end) is not None
        )


def _without_named(  # noqa: PLR0911, PLR0912 - one return per doubt
    text: str, search: Search
) -> str | None:
    """Values that follow a name; None where it is not clear where one ends."""
    out, at, look = [], 0, 0
    line = _Line(text)
    while (word := _NAMED.search(text, look)) is not None:
        look = word.end()
        if text.startswith(LEFT_OUT, word.start() - 1):
            look = word.start() - 1 + len(LEFT_OUT)
            continue
        if _AS_VALUE.match(text, look):
            return None
        line.reach(word)
        if line.heads_a_table(look):
            return None
        option = _option(text, word.start(), look)
        if option is not None:
            search.take(text[option[0] : option[1]].strip("\"'"))
            out += [text[at : option[0]], LEFT_OUT]
            at = look = option[1]
            continue
        sign = _YAML_PAIR.match(text, look) or _SIGN.match(text, look)
        beside = _password_beside(text, line.start, word) or _beside(text, look, word[0])
        if beside is not None and (sign is None or beside[0] < _sign_at(sign)):
            # ``Passwort Hund12! Benutzer: erika``: what follows the sign goes as well.
            search.take(text[beside[0] : beside[1]])
            out += [text[at : beside[0]], LEFT_OUT]
            at = look = beside[1]
            if sign is not None and _sign_at(sign) < beside[1]:
                continue
        if sign is None:
            continue
        if sign["sign"] in ("=", "＝") and _NEXT_PART.search(text, look, sign.start("sign")):
            continue  # of another part of an address
        if sign["sign"] is None:
            says = _SAYS.match(text, sign.end())
            if _SENTENCE_END.search(text, look, sign.end()) or says is None:
                continue
            said = says[1].strip(_AROUND)
            sure = "laut" in sign[0].lower() or _looks(said, word[0])
            if not sure and not (_password(text, word) and _follows(said)):
                continue
            return None  # a sentence that says it
        counted = _ONLY_COUNTED.fullmatch(word[0]) is not None
        # ``token=482915`` is one, ``tokens: 482915`` and ``token_usage: 12`` are counts.
        bare = word[0].lower() == "token" and not _LETTER.search(text, look, sign.start("sign"))
        begin = _SPACE.match(text, sign.end())
        start = sign.end() if begin is None else begin.end()
        end = _value_end(text, start, sign["sign"], counted=counted)
        if end is None:
            return None
        look = max(end, look)
        number = counted and _NUMBER.fullmatch(text, start, end) is not None
        if end > start and not (number and not (bare and end - start >= KNOWN_MIN)):
            search.take(text[start:end].strip().strip("\"'"))
            out += [text[at:start], LEFT_OUT]
            at = end
    return "".join([*out, text[at:]])


def _sign_at(sign: re.Match[str]) -> int:
    return sign.start("sign") if sign["sign"] else sign.end()


def _looks(word: str, name: str) -> bool:
    """Whether a word said of ``name`` looks like a credential. A number said of
    tokens is a count, a long one of a single token is not."""
    if _ODD.fullmatch(word) is not None:
        return True
    if _DIGITS.fullmatch(word) is None:
        return False
    if name.lower() == "token":
        return len(word) >= KNOWN_MIN
    return _ONLY_COUNTED.fullmatch(name) is None


def _password(text: str, word: re.Match[str]) -> re.Match[str] | None:
    return _PASSWORD.match(text, word.start())


def _follows(said: str) -> bool:
    """Whether a word after the name of a password is none of an ordinary sentence."""
    word = said.strip(_AROUND + "`*|_").lower()
    return any(c.isalnum() for c in word) and word not in FOLLOWERS


def _password_beside(text: str, line: int, word: re.Match[str]) -> tuple[int, int] | None:
    """Where a password stands that follows its name without a sign: up to the end of
    the quotes, the brackets, the cell or the line, so that one with spaces goes whole."""
    name = _password(text, word)
    if name is None:
        return None
    found = _BESIDE.match(text, name.end())
    if found is None and _ONLY_NAME.fullmatch(text, line, word.start()) is not None:
        found = _NEXT_LINE.match(text, name.end())
    if found is None:
        return None
    start = found.end()
    if text.startswith(LEFT_OUT, start - 1):
        return None
    end = _line_end(text, start)
    opened = found["open"][-1:]
    closed = text.find(_CLOSED_BY[opened] if opened else "|", start, end)
    end = closed if closed > start else end
    said = text[start:end].split(maxsplit=1)
    if not said or not _follows(said[0]):
        return None
    return start, start + len(text[start:end].rstrip())


def _beside(text: str, end: int, name: str) -> tuple[int, int] | None:
    """Where a value stands that follows its name with no more than signs of a
    layout between them, if it looks like a credential: an ordinary word may be
    one, but ``Passwort vergessen`` is more likely."""
    if name.lower() == "bindpw" and (rest := _BINDPW.match(text, end)) is not None:
        return rest.span(1)
    quoted = _QUOTED_BESIDE.match(text, end)
    if quoted is not None:
        return quoted.span(1)
    found = _LAYOUT.match(text, end)
    if found is None:
        return None
    word = found[1].rstrip(_AROUND + "`*|")
    if len(word) < BESIDE_MIN or not (_looks(word, name) or _ODD.fullmatch(found[1])):
        return None
    return found.start(1), found.end(1)


def _option(text: str, start: int, end: int) -> tuple[int, int] | None:
    """Where the value of an option of a command stands: ``--password x``."""
    begin = start
    while begin > 0 and start - begin < _NAME_MAX and not text[begin - 1].isspace():
        begin -= 1
    if text[begin] != "-":
        return None
    found = _OPTION.match(text, end)
    return None if found is None else found.span(1)


def _line_end(text: str, at: int) -> int:
    end = text.find("\n", at)
    return len(text) if end < 0 else end


def _value_end(  # noqa: PLR0911 - one return per form
    text: str, start: int, sign: str, *, counted: bool
) -> int | None:
    """Where the value at ``start`` ends; ``start`` for none, None for unclear."""
    end = _line_end(text, start)
    line = text[start:end].strip()
    if not line:
        return None if text[end:].strip() else start
    if line in ("|", ">", "|-", ">-", "|+", ">+"):
        return None  # a block of YAML follows
    first = text[start]
    if counted and (number := _NUMBER.match(text, start)) is not None:
        return number.end()
    if first in "\"'":
        quoted = _QUOTED.match(text, start)
        return end if quoted is None else quoted.end()
    if first == "{" and (braced := _BRACED.match(text, start)) is not None:
        return braced.end()
    if first in "{[<":
        return None
    if sign in "=＝":
        stops = [i for i in (text.find(c, start, end) for c in ";&#") if i >= 0]
        return min(stops, default=end)
    return end
