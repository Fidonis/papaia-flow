# Spike (c): CEL implementation

Throw-away code for M0 spike (c). Record: [`docs/m0/MP-c.md`](../../docs/m0/MP-c.md).

## Layout

| Path | Content |
|---|---|
| `celspike/candidates.py` | uniform adapter over `cel-expr-python`, `common-expression-language`, `cel-python` |
| `celspike/sandbox.py`, `celspike/worker.py` | helper process without environment, killed from outside after 50 ms |
| `celspike/paths.py` | data paths from the syntax tree (protobuf reader for cel-expr-python, lark tree for cel-python) |
| `celspike/expressions.py` | all R1/X1 expressions with the hand-written expected paths |
| `celspike/interp.py` | interpolation grammar (AR-46) |
| `celspike/validator.py`, `cli.py`, `server.py` | one validation function behind the CLI and `POST /v1/validate` |
| `cases/subset.yaml` | own subset test set (not the official conformance suite) |
| `SUBSET.md` | subset description |

## Reproduce

```bash
cd spikes/c-cel
uv sync --locked --group unverified --group dev   # cel-python is only in "unverified"
uv run --locked --group unverified python run_subset.py
uv run --locked --group unverified python run_paths.py
uv run --locked --group unverified python run_timing.py --repeat 30
uv run --locked python bench_validate.py --requests 200
uv run --locked pytest tests                  # thresholds for cel-expr-python
./linux-run.sh linux/arm64                    # same runs in python:3.12-slim
./linux-run.sh linux/amd64                    # emulated; wheel availability
```

License check of the default environment (passes):

```bash
uv sync --locked && uv run --locked python ../../scripts/check_licenses.py \
  --project . --allowlist ../../license-allowlist.toml --ignore spike-c-cel
```

`cel-python` 0.5.0 ships no license metadata (its wheel's `LICENSE` file is
Apache-2.0), so the allowlist check rejects it; it lives in the non-default
group `unverified` until the allowlist has a `[verified]` entry.

## Endpoint contract for the editor prototype (spike d)

`POST http://127.0.0.1:56301/v1/validate` (start: `uv run --locked python -m celspike.server 56301`),
body: the YAML definition (`Content-Type: application/yaml`, ≤ 2 MiB). Answer
`200 application/json`:

```json
{"ok": false,
 "errors": [{"code": "FLOW-EXPR-SYNTAX", "path": "spec.steps[0].when",
             "line": 5, "column": 13, "offset": 38, "message": "…"}],
 "expressions": [{"path": "spec.steps[1].when", "expr": "…", "reads": ["steps.a.output.x"]}]}
```

`line`/`column` locate the YAML scalar (1-based); `offset` is the 0-based
position inside the scalar's value. Codes: `FLOW-YAML-PARSE`,
`FLOW-EXPR-SYNTAX`, `FLOW-EXPR-TYPE`, `FLOW-EXPR-UNDECLARED`,
`FLOW-EXPR-UNTERMINATED`, `FLOW-EXPR-EMPTY`, `FLOW-EXPR-INVALID`. The editor
debounces (proposal: 300 ms after the last keystroke, at most one request in
flight, newer result wins). The CLI `python -m celspike.cli validate FILE`
prints the identical JSON.

## Dependencies (checked at the source: wheel `LICENSE` file and metadata)

| Package | Version | License | Note |
|---|---|---|---|
| cel-expr-python | 0.1.4 | Apache-2.0 (`LICENSE` in wheel, `License-Expression`) | native modules statically link abseil, protobuf, ANTLR4 runtime and RE2 (symbol strings in `cel.*.so`); the wheel ships no license texts for them — SBOM item |
| common-expression-language | 0.10.0 | Apache-2.0 | native module `cel/cel.*.so` (Rust); pulls typer, rich, prompt-toolkit, pygments (and their dependencies) for its CLI |
| cel-python | 0.5.0 | Apache-2.0 (`LICENSE` in wheel; metadata empty) | group `unverified`; needs google-re2 (BSD-3-Clause), lark, pendulum, jmespath, pyyaml |
| pyyaml | 6.0.3 | MIT | libyaml loader used for speed |
| pytest | 9.2.0 | MIT | dev |
