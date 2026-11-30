# KM-P12: Entry text is author text: bounded and marked as data

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-15 (reframed for static and delegating entries); GW-64 text limits (120 / 1,000 characters); T-30 |
| Dependencies | None. |
| Patch | None. The patch follows when the map maintainers agree on the design. |

## Problem

- Entry texts come from add-on manifests and operator overrides. The
  loader reads them without length or character checks
  (`src/mapstore/loader.py:54-58`, `src/mapstore/loader.py:150-184`).
- `coverage`, `system` and `delegate_when` reach the model verbatim
  (`src/service.py:190-195`, `src/service.py:303-308`, `src/service.py:487-512`).
- One malformed manifest fails the whole reload; the server keeps the last
  good map (`src/mapstore/loader.py:224-236`). A new bad entry therefore
  blocks all other changes silently.

## Proposal

- Limits on load: `system` at most 120 characters; `coverage`,
  `description_human` and `delegate_when` at most 1,000; no control
  characters except newline.
- A violating entry is dropped with a log line and finding code
  `entry_text_invalid`; the other entries load.
- Responses mark author text as data: an `entry_text` note in the tool
  descriptions and in the navigator prompt (`src/service.py:105-129`), and
  author fields grouped so a client can render them as quoted data.

## Acceptance criteria (tests)

- Over-long texts and control characters are refused with
  `entry_text_invalid`; the other entries still route.
- An entry whose coverage contains an embedded instruction appears in the
  answer only inside the field marked as data (part of T-30).

## Security impact

Limits prompt injection and spoofing through manifest text. Applies to
every entry, not only Flow's.
