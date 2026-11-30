# MP-c: CEL implementation (spike c)

Status: measured 2026-11-16. Code: [`spikes/c-cel/`](../../spikes/c-cel/README.md).
Raw data: [`raw/c/`](raw/c/). Subset: [`SUBSET.md`](../../spikes/c-cel/SUBSET.md).

## Hypothesis and question (part 5.3 c, frozen)

One of the Python libraries carries a documented CEL subset with a hard time
limit in its own process and exposes the syntax tree (AR-07, AR-08, SE-30,
F12). Which implementation, which deviations, which limit? Can the validator
read from the syntax tree which fields of `trigger` and `steps` an expression
reads (AR-47, FA-29)?

## Setup

| Item | Value |
|---|---|
| Hosts | macOS 26.3 arm64 (reference host, see README); `python:3.12-slim` linux/arm64 (native in the Docker VM); `python:3.12-slim` linux/amd64 (emulated, wheel check only — timings not representative) |
| Runtime | Python 3.12, uv 0.11.28, Docker 29.2.1 |
| Candidates | `cel-expr-python` 0.1.4, `common-expression-language` 0.10.0, `cel-python` 0.5.0 |
| Test set | own set `cases/subset.yaml`, 84 cases (literals, arithmetic, comparison, logic with error absorption, conditional, select/index/`has`/`size`/`in`, string functions, timestamps/durations, parse errors). **Not the official CEL conformance suite** (no network access in the spike); interpolation cases (AR-46) in `tests/test_interp.py` |
| Helper process | `celspike/worker.py`, started with only `PATH` and `PYTHONPATH`; parent waits with `select` for 50 ms, then `SIGKILL`, `waitpid`, respawn |
| Long-running expression | `input.l.all(a, !input.s.contains('zz'))`, list of 5000, string of 4 MB (about 90 ms on the host); 30 runs |
| Regex bomb (T-33) | `input.s.matches('(a+)+$')` with `'a' * n + '!'`, n = 30, 10 000, 1 000 000; 5 runs each |
| Paths | 31 expressions of R1 and X1 with hand-written expected paths (`celspike/expressions.py`) plus 3 extra cases |
| `validate` | 500 steps, 2000 expressions, 200 requests after 5 warm-up, client and server on the same host |

## Reproduce

```bash
cd spikes/c-cel
uv sync --locked --group unverified --group dev
uv run --locked --group unverified python run_subset.py
uv run --locked --group unverified python run_paths.py
uv run --locked --group unverified python run_timing.py --repeat 30
uv run --locked python bench_validate.py --requests 200
uv run --locked pytest tests
./linux-run.sh linux/arm64
./linux-run.sh linux/amd64
```

## Results against the thresholds

| Measure | Threshold | cel-expr-python | common-expression-language | cel-python | Raw data |
|---|---|---|---|---|---|
| Subset test set | 100 %, deviations documented | 84/84 (all hosts) | 82/84 | 80/84 | `subset-*-<os>-<arch>.json` |
| Regex bomb | abort within limit | ends normally, max 2.5 ms (arm64) | max 2.6 ms (arm64) | max 2.4 ms (arm64) | `timing-*.json` → `regex_bomb` |
| Time limit 50 ms, abort ≤ 100 ms | met | max 61.6 ms macOS / 54.9 ms linux arm64 | 61.6 / 55.8 ms | 61.4 / 59.0 ms | `timing-*.json` → `heavy` |
| Paths from syntax tree, R1+X1 | 100 % | 31/31 (+3/3 extra) | 2/31 (no tree, root names only) | 31/31 (+3/3) | `paths.json`, `paths-matched-*.txt` |
| `validate` 500 steps, p95 | ≤ 150 ms | 91.6 ms macOS, 93.3 ms linux arm64 | — | — | `validate-*.json` |
| Codes CLI vs. endpoint | equal, same position | byte-identical JSON for 3 definitions | — | — | `tests/test_validate.py`, `pytest-*.txt` (146 tests, all pass on both linux arches) |

`validate` was built only for the recommended candidate. On emulated
linux/amd64 the p95 was 174 ms, helper spawn 144 ms and the abort max 65 ms; emulation, not a
measurement of amd64 hardware (open item).

### Deviations found

- `common-expression-language`: `size('ä€')` returns 5 (bytes, not code
  points); `string(true)` is undefined; `1 == 1.0` is `true`.
  `references()` gives only root names; no syntax tree.
- `cel-python`: `rows[-1]` returns the last element instead of an error;
  `has(steps.unknown.output)` returns `false` instead of an error;
  `has(trigger)` is accepted; `string(true)` gives `"True"`. No license
  metadata (wheel `LICENSE` is Apache-2.0) → fails C4-03.
- `cel-expr-python`: mixed int/double literals (`1 + 1.0`, `1 == 1.0`) are
  compile errors (type check); comprehensions stop with
  `Iteration budget exceeded` after 10 000 iterations (also for nested loops:
  100 × 100 fails; `Options` exposes only `enable_pratt_parser`). The C++
  library logs an RE2 parse line to stderr on invalid patterns.
- `1 == 1.0` is not in the test set because the three candidates disagree;
  the subset forbids mixing int and double.

### Further observations

- Helper start: 33 ms macOS, 19 ms linux arm64 (cel-expr-python); 100–111 ms
  for the other two. Respawn after kill is the same cost.
- Latency per R1/X1 expression in the helper, p95: 0.07 ms (macOS),
  0.10 ms (linux arm64).
- The time from `SIGKILL` to reaped process stays below 4 ms; the abort total
  is dominated by the 50 ms wait.
- Helper environment: test checks `/proc/<pid>/environ` on linux, no
  inherited variable (`test_helper_has_no_secrets_in_environment`).
- `validate`: libyaml loader needed (pure-Python composer alone took 82 ms
  of 169 ms); path reading via the protobuf reader takes ~50 ms for 2000
  expressions and is the next optimisation point.

## Step (6): editor call

Endpoint and contract exist (README, `POST /v1/validate`, debounce proposal
300 ms). The call from the editor prototype of spike (d) is **not
demonstrated** in this spike.

## Step (7): wheels and licenses

Wheels (binary only, `--only-binary=:all:`) installed for linux/arm64 and
linux/amd64 for all three candidates and google-re2 (`wheels-*.txt`).
Licenses read from the wheel `LICENSE` file and `METADATA`: cel-expr-python
Apache-2.0; common-expression-language Apache-2.0; cel-python Apache-2.0
(file only). `cel.*.so` of cel-expr-python contains abseil, protobuf,
ANTLR4 runtime and RE2 symbols; no license texts for them in the wheel. The
primary source (repository) was not checked: no network access in the spike.

## Verdict

**Go** with `cel-expr-python` 0.1.4: it meets all thresholds that the spike
can measure on its own. Conditions: editor call (step 6) together with
spike (d); amd64 timing on real hardware; license texts of the statically
linked libraries for the SBOM; pin the version (0.1 series, no outside
contributions); iteration budget documented in the subset.
