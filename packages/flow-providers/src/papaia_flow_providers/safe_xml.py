"""XML of foreign systems, read without the parser's dangerous features.

Documents with a document type declaration are refused outright: no
internal or external entities, so no entity expansion and no reading of
files or URLs through the parser. Size and depth are limited. Used by the
shipped providers ``soap`` and ``docs``.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET  # noqa: S405 - tree only, parsing below
from typing import Any
from xml.parsers import expat as pyexpat

from papaia_flow_sdk import ActionFailure

XML_MAX_BYTES = 10 * 1024 * 1024
MAX_DEPTH = 64


class _Refused(Exception):  # noqa: N818 - internal signal
    pass


def _name(raw: str) -> str:
    """``ns}local`` of expat to ElementTree's ``{ns}local``."""
    return "{" + raw if "}" in raw else raw


def parse(data: bytes, *, limit: int = XML_MAX_BYTES) -> ET.Element:
    """Root element of ``data``; ``invalid_input`` for anything unsafe or broken.

    Built with pyexpat directly, so the handlers that refuse a document type
    and entities are certain to be installed."""
    if len(data) > limit:
        raise ActionFailure("invalid_input", f"XML larger than {limit} bytes")
    builder = ET.TreeBuilder()
    expat = pyexpat.ParserCreate(namespace_separator="}")

    def refuse(*_args: Any) -> None:
        raise _Refused

    def start(tag: str, attrs: dict[str, str]) -> None:
        builder.start(_name(tag), {_name(k): v for k, v in attrs.items()})

    def end(tag: str) -> None:
        builder.end(_name(tag))

    expat.StartDoctypeDeclHandler = refuse
    expat.EntityDeclHandler = refuse
    expat.UnparsedEntityDeclHandler = refuse

    def refuse_entity(*_args: Any) -> int:
        raise _Refused

    expat.ExternalEntityRefHandler = refuse_entity
    expat.StartElementHandler = start
    expat.EndElementHandler = end
    expat.CharacterDataHandler = builder.data
    try:
        expat.Parse(data, True)
        root = builder.close()
    except _Refused as exc:
        raise ActionFailure("invalid_input", "XML with a document type is not accepted") from exc
    except (pyexpat.ExpatError, AssertionError) as exc:
        raise ActionFailure("invalid_input", f"XML not well-formed: {exc}") from exc
    if _depth(root) > MAX_DEPTH:
        raise ActionFailure("invalid_input", f"XML nested deeper than {MAX_DEPTH}")
    return root


def _depth(element: ET.Element) -> int:
    deepest = 0
    stack = [(element, 1)]
    while stack:
        node, level = stack.pop()
        deepest = max(deepest, level)
        if level <= MAX_DEPTH:
            stack.extend((child, level + 1) for child in node)
    return deepest


def local(tag: str) -> str:
    """Tag without its namespace."""
    return tag.rsplit("}", 1)[-1]


def to_value(element: ET.Element) -> Any:
    """Plain value of an element: text for a leaf, else an object of its
    children by local name; repeated names become lists. Attributes go under
    ``@name``."""
    children = list(element)
    if not children and not element.attrib:
        return (element.text or "").strip()
    out: dict[str, Any] = {f"@{local(k)}": v for k, v in element.attrib.items()}
    for child in children:
        name = local(child.tag)
        value = to_value(child)
        if name in out:
            if not isinstance(out[name], list):
                out[name] = [out[name]]
            out[name].append(value)
        else:
            out[name] = value
    text = (element.text or "").strip()
    if text:
        out["#text"] = text
    return out
