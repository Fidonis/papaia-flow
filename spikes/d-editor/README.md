# Spike (d): editor round trip and usability

Throw-away code for M0 spike (d). Result: [`docs/m0/MP-d.md`](../../docs/m0/MP-d.md).

| Path | Content |
|---|---|
| `corpus/` | R1, X1, twelve synthetic definitions with comments at every position, `big-500.yaml` (500 steps, from `scripts/gen-big.mjs`) |
| `fixtures/empty.yaml` | start definition of the keyboard-only test |
| `src/doc.ts` | load (strict), editor model, edits on the `yaml` Document (approach "document") |
| `src/textedit.ts` | source-preserving edits: locate nodes via the Document, patch the text (approach "source") |
| `src/graph.ts` | derived edges and computed dagre layout |
| `src/App.tsx` | editor prototype (React Flow), keyboard map in the file header |
| `digest/digest_api.py` | digest and comment-attachment HTTP API (PyYAML, independent of the editor's library) |
| `tests/` | round trip, diff locality, strict parser, layout timing (vitest) |
| `e2e/` | keyboard-only build of R1 up to the switch; layout timing in Chromium (Playwright) |
| `scripts/licenses.mjs` | npm license listing checked against `license-allowlist.toml` |

## Reproduce

```bash
cd spikes/d-editor
npm ci
uv sync --locked
npx vitest run            # rows 1-3 and 5 (Node); writes docs/m0/raw/d/roundtrip.json, layout-node.json
npx playwright test       # row 4 and row 5 (browser); writes docs/m0/raw/d/keyboard-r1.yaml, layout-browser.json
node scripts/licenses.mjs ../../docs/m0/raw/d/npm-licenses.md
npm run dev               # editor at http://127.0.0.1:56410/?file=r1 (needs: uv run python digest/digest_api.py)
```

Ports: 56410 (Vite), 56401 (digest API), both on 127.0.0.1.

The `funding` fields were removed from `package-lock.json` (they carry sponsor
URLs that the wording check rejects); `npm ci` works without them.
