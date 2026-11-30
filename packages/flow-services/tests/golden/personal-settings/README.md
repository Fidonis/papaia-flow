# Recorded answers of the personal settings

Each file is one exchange with the module API of the personal area in
version 2 of its contract (ADR 0124, ADR 0142), recorded by
`../../test_me_settings_golden.py` against Flow's own test app (API over ASGI,
test database, tokens signed with the test key). The settings area replays
copies of these files in its tests, so a change of a shape breaks a test on
both sides. Regenerate after an intended change:

```sh
FLOW_UPDATE_GOLDEN=1 FLOW_TEST_DSN=<dsn> uv run pytest \
    packages/flow-services/tests/test_me_settings_golden.py -p no:cacheprovider
```

Shape of a file:

```json
{"request": {"method": "...", "path": "...", "headers": {"if-match": "...", "idempotency-key": "..."}, "body": {}},
 "status": 200,
 "headers": {"content-type": "...", "cache-control": "...", "etag": "...", "retry-after": "...", "location": "..."},
 "body": {}}
```

`request.headers` holds only `if-match` and `idempotency-key`, and only when
sent; `request.body` only when a body was sent. `headers` holds the five
response headers above when present; `get-401.json` is sent without a token.

Placeholders for what changes from run to run:

| Placeholder | Stands for |
|---|---|
| `"<etag>"` (with quotes) | any entity tag Flow sent |
| `<today+N>` | the day N days after today (UTC) |
| `<item-N>` | the id of the N-th item created in the recording, as a whole value or a whole path segment |
| `<operation-id>` | the `operation_id` of a write |
| `<correlation-id>` | the `correlation_id` of a refusal |

The recording: Anna (`P-anna`) owns `/sales`; the directory holds
`P-anna`, `P-bea`, `P-xaver` (display name `Xaver Ernst`, login `xaver.ernst`;
the search shows `Xaver Ernst (xa…st)`),
`P-zoe` and `P-u-1` (no display name: shown as `Person P-u-1`); the channel
`mail` is on and `chat` is off. The delegations of Anna (`<item-3>`) and Bea
(`<item-4>`) are granted under a fixed clock (2026-11-02 09:00 UTC) with the
default lifetime (90 / 180 days), so their times are recorded as values.

| File | Exchange |
|---|---|
| `get.json` | `GET /me/settings` |
| `get-401.json` | `GET /me/settings` without a token |
| `put-428.json` | `PUT` of `notifications` without `If-Match` |
| `put-200.json` | `PUT` of the whole group under the tag read |
| `put-412.json` | the same `PUT` again under the old tag |
| `put-422.json` | `PUT` with a channel not offered, a wrong type and a key missing |
| `item-create-403-step-up.json` | naming a deputy without a fresh sign-in |
| `item-create-201.json` | naming `P-xaver` for 14 days with a fresh sign-in |
| `item-create-409-conflict.json` | the key of the naming again with another body |
| `items.json` | `GET …/deputies/items` |
| `item-renew-201.json` | renewing the item for 30 days under its tag |
| `item-end-200.json` | ending the renewed item under its tag |
| `persons.json` | `GET …/deputies/persons?q=xa` |
| `persons-400.json` | `GET …/deputies/persons?q=x` (too short) |
| `summary.json` | `GET /me/data/summary` (retention from the default periods) |
| `delegations.json` | `GET /me/delegations` |
| `delegation-get.json` | `GET /me/delegations/<item-3>` |
| `delegation-revoke-404.json` | `DELETE /me/delegations/<item-4>/flow.run` (Bea's delegation) |
| `delegation-revoke-200.json` | `DELETE /me/delegations/<item-3>/flow.run` without a fresh sign-in |
