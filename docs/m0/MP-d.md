# MP-d: Editor round trip and usability (spike d)

Status: measured 2026-11-16. Code: [`spikes/d-editor/`](../../spikes/d-editor/README.md).
Raw data: [`raw/d/`](raw/d/).

## Hypothesis and question (part 5.3 d, frozen)

The block-structured YAML can be edited graphically without changing comments
or the digest, and can be operated by keyboard only (FA-13, FA-28). Does the
combination of graph library and YAML document model carry this?

## Setup

| Item | Value |
|---|---|
| Host | macOS 26.3, Apple silicon, 16 CPU; not the G0-4 reference VM (layout timing only) |
| Runtime | Node v26.7.0; Chromium 159.0.8154.6 (Playwright 1.65.1, headless) |
| Libraries | `yaml` 2.9.1 (ISC), `@xyflow/react` 12.12.1 (MIT), `@dagrejs/dagre` 3.1.3 (MIT), React 19.3.1 (MIT) |
| Digest API | Python 3.12, PyYAML 6.0.3 (MIT), `digest/digest_api.py`; the browser never computes the digest |
| Corpus | R1 (from part 1.4), X1 (from part 1.7, completed with header), twelve synthetic files `s01`–`s12` with comments in every position (header, footer, trailing on keys and values, between sequence items, inside maps, between key and value, around block and folded scalars, in switch cases, flow collections, after `...`), `big-500.yaml` with 500 steps; 15 files, 152 comments |

### Canonical form and digest (as implemented; AR-10 does not fix every detail)

1. Strict parse: anchors, aliases and duplicate keys are rejected (both in the
   editor and in the API; `tests/strict.test.ts`, 6 cases green).
2. YAML core types without the timestamp resolver (dates stay strings).
3. JSON with sorted keys, no whitespace, UTF-8 unescaped; SHA-256 over it.

Comments, key order, quoting and whitespace are outside the form. The behaviour
digest (AR-66) is not part of this spike.

### Comment attachment (own measurement)

The digest ignores comments, so the API also locates every comment in the text
(a `#` at line start or after whitespace, outside every scalar span reported by
PyYAML) and attaches it to a node path: a trailing comment to the outermost node
that ends last on its line before the `#`, a full-line comment to the outermost
node that starts first after it (else `<end>`). Two texts keep the comments if
the multisets of (comment text, attachment) are equal. The extraction does not
use the editor's YAML library.

### Two editing approaches

- **document**: edits change nodes of the `yaml` Document; the whole Document is
  rendered again (`doc.toString`).
- **source**: the Document (with CST source offsets) only locates nodes; each
  edit is a text patch of the affected lines or scalar; the result is parsed
  again. An unchanged file is saved byte for byte (no re-render).

Edits: insert step, move step (within its list), rename step, change an
expression. R1, X1 and big-500 with chosen targets; the twelve synthetic files
with generic targets (insert at position 1, move first to last, rename first
step, expression only where a `when` exists): 46 edits in total.

## Results

| Measure | Threshold | Measured | Met | Raw data |
|---|---|---|---|---|
| Round trip without change, whole corpus: same definition digest | same digest | source: 15/15; document: 15/15 | yes | `raw/d/roundtrip.json` → `unchanged` |
| Comments after round trip: all kept, same attachment | all, same attachment | source: 15/15 files, 152/152 comments; document: 11/15 files (6 comments re-attached in s02, s05, s09, s12) | yes (source); no (document) | `roundtrip.json` → `unchanged.*.comments` |
| Diff after one edit: only the edited block | only the changed block | source: 46/46 edits local (move: text minus moved block identical); document: 13/46 | yes (source); no (document) | `roundtrip.json` → `edits` |
| R1 up to and including `switch` by keyboard only | without mouse, complete | Playwright test with keyboard input only builds trigger, `classify` (with `system`), `route` (switch, case condition), `archive` and `stop` inside the case; 4 consecutive green runs (1 + `--repeat-each 3`) | yes, for the structure (see limits) | `e2e/keyboard.spec.ts`, `raw/d/keyboard-r1.yaml` |
| Layout of 500 steps | ≤ 1 s | Node: derive + dagre median 63.6 ms, max 77.4 ms (25 runs; parse + model + layout max 106.5 ms). Chromium: 44.4–48.4 ms (5 loads); load until 500 steps in the DOM 363–475 ms | yes | `raw/d/layout-node.json`, `raw/d/layout-browser.json` |
| Test persons: 2 of 3 done in ≤ 45 min, no typed data path | 2 of 3 | not performed (G0-6: no test persons named) | not measured | — |

Further measurements:

- For every edit, the source and document results have the same digest
  (46/46): both approaches change the meaning identically.
- Comment texts survive every edit in both approaches (46/46); for the 19
  scalar edits (rename, expression) the source approach also keeps every
  attachment (19/19).
- Every edit changes the definition digest (46/46), as expected.
- The document approach re-renders untouched parts: comments on a key move to
  the next line, an empty line is added before a footer comment, multi-line
  flow maps are joined, and a comment after `...` moves onto that line. Only 4
  of 15 files are byte-identical after an unchanged save.

## Verdict

**Success (Go)** by the frozen criterion: the first four rows hold, using the
source-preserving approach. The plain Document API of `yaml` does not hold rows
2 and 3; the editor must locate nodes through the Document and write text
patches (the "CST level" path named in 5.3 d). This is a design rule for M3,
not a fallback stage. The keyboard path needed no change to React Flow.

Rerun: see `spikes/d-editor/README.md` (`npx vitest run`, `npx playwright test`).

## Limits and open points

1. Keyboard row covers the structure of R1 up to the switch and scalar fields;
   nested object values (`input`, `output_schema`, `retry`) are not editable by
   keyboard in the prototype. WCAG 2.1 AA (FA-28) was not assessed.
2. The source approach is shown for insert, move within one list, rename,
   scalar change, adding a key to a block map and inserting into an empty flow
   list. Not built: moving between lists, adding keys to flow-style maps,
   deleting steps. Each is a further text-patch rule with its own test.
3. Rename does not update references (`steps.<id>…`) in expressions; with
   reference updates, those blocks change too, which is intended.
4. The comment attachment rule is this spike's own definition; FA-13 needs a
   fixed rule in the format specification.
5. The canonical form above is the spike's reading of AR-10; the behaviour
   digest (AR-66) is untested.
6. Test-person row not done; it is a finding, not an abort criterion.
7. Timings come from a developer laptop, not the reference VM of G0-4.

## Dependencies (licenses checked from package metadata)

npm: 103 packages, all on the allowlist; runtime: `react`, `react-dom`,
`@xyflow/react` and its dependencies (MIT), `yaml` (ISC), `@dagrejs/dagre`
(MIT); dev only includes `lightningcss` (MPL-2.0, build tool, allowed for
build/test) and `typescript` and `@playwright/test` (Apache-2.0). Full list:
`raw/d/npm-licenses.md`. Python: `PyYAML` 6.0.3 (MIT), `raw/d/python-licenses.md`.
