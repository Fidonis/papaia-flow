# STUDIO-P01: Shared task inbox and no passthrough on Flow paths

| | |
|---|---|
| Target | `papaia-studio` @ `6156ed9` |
| Status | draft, not filed |
| IDs | Review panel roadmap items 2 and 8, finding 4, decision C6; Flow ADR 0071; T-19 |
| Dependencies | Part 1 needs CORE-P01 (`person_id`). Part 2 has none. |
| Patch | follows when the Studio maintainers agree on the design |

## Part 1: Studio lists Flow's task items

### Problem

Decision C6 makes Studio the home of the shared task inbox. Studio's review
queue (`apps/console/src/features/reviews/ReviewQueuePage.tsx`) lists only
Studio's own reviews. Flow now offers its items as `papaia.task-item/1` at
`GET /api/v1/me/tasks` (Flow ADR 0071).

### Proposal

1. The inbox fetches `GET /api/v1/me/tasks` from Flow:
   - with the person's token, exchanged for Flow's audience (RFC 8693);
   - when the inbox opens, then at most once a minute.

   It merges the items with Studio's own, ordered by `due_at`, then
   `created_at`.
2. An item shows `title` in the user's language, `subject`, `folder`,
   `due_at` and the product (`source`). The link opens `href` relative to
   Flow's console URL.
3. **No decision in Studio.**
   - Studio shows no approve or reject button for an item with
     `decide.one_click: false`.
   - It does not cache item contents beyond the session.
   - It sends no run data back to Flow.
4. If Flow is unreachable, the inbox shows Studio's items and the note "Flow
   ist gerade nicht erreichbar". It does not show an empty Flow list.
5. Studio offers its own items in the same format, so Flow or Manager can
   list them in turn.

### Acceptance criteria

- A person with an open Flow release slot sees it in Studio's inbox. After
  the decision in Flow it is gone at the next refresh.
- The author of a Flow release never sees a slot of it in Studio. The list
  comes from Flow, so this is a contract test against Flow's answer.
- No Flow item has an action button in Studio.

## Part 2: No `legacy_passthrough` on Flow paths

### Problem

`deploy/config-examples/connectors.yaml:17` still offers
`auth_mode: legacy_passthrough`. It is flagged and forbidden from class
`personal` up. With passthrough, the person's token goes to the MCP server
unchanged, including its audience. A connector that reaches Flow's MCP
surface this way would hand Flow a token minted for Studio, and Flow would
have to accept a foreign audience.

### Proposal

- A connector whose `url` points at Flow's MCP surface (`/mcp/use`,
  `/mcp/admin`) must use `token_exchange` to Flow's audience.
- The config-as-code check refuses `legacy_passthrough` for it, whatever the
  data class (`deploy/tests/test_config_as_code.py`).
- Flow keeps refusing tokens whose audience is not `flow` (unchanged).

### Acceptance criteria

- A connector document with a Flow URL and `legacy_passthrough` fails the
  config-as-code check.

## Security impact

- Part 1: the separation of duties and the redaction stay with Flow. Studio
  shows only references.
- Part 2: no token for another audience reaches Flow.
