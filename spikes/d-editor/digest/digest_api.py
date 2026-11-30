"""Definition digest and comment attachment for spike (d), served over HTTP.

The editor never computes the digest itself (spike (d) setup step 2): it posts
the YAML text to this service.

Canonical form (AR-10, as far as the specification fixes it; recorded in MP-d):
  1. Strict parse: anchors, aliases and duplicate keys are rejected.
  2. YAML core types except timestamps (dates stay strings, so a date is not
     re-rendered differently by another library).
  3. The resulting data is serialised as JSON with sorted keys, no whitespace,
     UTF-8 without escaping; the digest is SHA-256 over these bytes.
Comments, key order, quoting style and whitespace are not part of the form.

Comment attachment (own measurement, independent of the editor's YAML
library): every comment is located in the text (a '#' at line start or after
whitespace, outside every scalar) and attached to a node path:
  * trailing comment: the outermost node that ends last on that line before the '#';
  * full-line comment: the outermost node that starts first after it, else "<end>".
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import yaml


class StrictLoader(yaml.SafeLoader):
    pass


# Drop the timestamp resolver: dates and times stay strings.
StrictLoader.yaml_implicit_resolvers = {
    k: [(tag, rx) for tag, rx in v if tag != "tag:yaml.org,2002:timestamp"]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


class DefinitionError(ValueError):
    pass


def _check_events(text: str) -> None:
    for event in yaml.parse(text, Loader=StrictLoader):
        if isinstance(event, yaml.AliasEvent):
            raise DefinitionError(f"alias at line {event.start_mark.line + 1}")
        anchor = getattr(event, "anchor", None)
        if anchor:
            raise DefinitionError(f"anchor &{anchor} at line {event.start_mark.line + 1}")


def _check_duplicates(node: yaml.Node) -> None:
    if isinstance(node, yaml.MappingNode):
        seen: set[str] = set()
        for key, value in node.value:
            if key.value in seen:
                raise DefinitionError(f"duplicate key {key.value!r} at line {key.start_mark.line + 1}")
            seen.add(key.value)
            _check_duplicates(value)
    elif isinstance(node, yaml.SequenceNode):
        for item in node.value:
            _check_duplicates(item)


def canonical(text: str) -> bytes:
    _check_events(text)
    node = yaml.compose(text, Loader=StrictLoader)
    if node is not None:
        _check_duplicates(node)
    data = yaml.load(text, Loader=StrictLoader)  # noqa: S506 - StrictLoader is a SafeLoader
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(canonical(text)).hexdigest()


def _walk(node: yaml.Node, path: str, out: list[tuple[yaml.Node, str]]) -> None:
    out.append((node, path))
    if isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            out.append((key, f"{path}/{key.value}(key)"))
            _walk(value, f"{path}/{key.value}", out)
    elif isinstance(node, yaml.SequenceNode):
        for i, item in enumerate(node.value):
            _walk(item, f"{path}/{i}", out)


def comments(text: str) -> list[tuple[str, str]]:
    root = yaml.compose(text, Loader=StrictLoader)
    nodes: list[tuple[yaml.Node, str]] = []
    if root is not None:
        _walk(root, "", nodes)
    scalar_spans = [
        (n.start_mark.index, n.end_mark.index) for n, _ in nodes if isinstance(n, yaml.ScalarNode)
    ]
    line_starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            line_starts.append(i + 1)

    def line_of(index: int) -> int:
        lo, hi = 0, len(line_starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if line_starts[mid] <= index:
                lo = mid
            else:
                hi = mid - 1
        return lo

    result = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "#" and (i == 0 or text[i - 1] in " \t\n"):
            if not any(start <= i < end for start, end in scalar_spans):
                eol = text.find("\n", i)
                eol = len(text) if eol < 0 else eol
                body = text[i:eol].rstrip()
                line = line_of(i)
                before = text[line_starts[line] : i]
                if before.strip():
                    cands = [
                        (n.end_mark.index, -len(p), p)
                        for n, p in nodes
                        if line_of(max(n.end_mark.index - 1, 0)) == line and n.end_mark.index <= i
                    ]
                    attach = "trail:" + (max(cands)[2] if cands else "<none>")
                else:
                    cands = [(n.start_mark.index, len(p), p) for n, p in nodes if n.start_mark.index > i]
                    attach = "before:" + (min(cands)[2] if cands else "<end>")
                result.append((body, attach))
                i = eol
                continue
        i += 1
    return result


def compare_comments(original: str, saved: str) -> dict[str, Any]:
    a, b = Counter(comments(original)), Counter(comments(saved))
    return {
        "count_original": sum(a.values()),
        "count_saved": sum(b.values()),
        "lost": sorted((a - b).elements()),
        "added": sorted((b - a).elements()),
        "equal": a == b,
    }


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "http://127.0.0.1:56410")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "http://127.0.0.1:56410")
        self.send_header("Access-Control-Allow-Methods", "POST")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw = json.loads(self.rfile.read(length) or b"{}")
        try:
            if self.path == "/digest":
                self._send(200, {"digest": digest(raw["text"])})
            elif self.path == "/comments":
                self._send(200, {"comments": comments(raw["text"])})
            elif self.path == "/compare":
                self._send(200, {
                    "digest_original": digest(raw["original"]),
                    "digest_saved": digest(raw["saved"]),
                    "comments": compare_comments(raw["original"], raw["saved"]),
                })
            else:
                self._send(404, {"error": "not found"})
        except (DefinitionError, yaml.YAMLError) as exc:
            self._send(422, {"error": str(exc)})

    def log_message(self, *args: object) -> None:
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 56401
    print(f"digest API on http://127.0.0.1:{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
