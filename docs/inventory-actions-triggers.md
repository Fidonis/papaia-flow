# Inventory of actions, triggers and connections

Status: 2026-12-21, branch `feat/expert-depth`. Built by reading the code;
"proven" means run end to end on a standalone test installation, not only
by unit tests. Fixed on this branch: see [Fixed](#fixed-on-this-branch).

Legend: SA = standalone edition (`editions/standalone`), AO = add-on
(`deploy/papaia-addon`), HB = `editions/standalone/docs/handbuch.md`.
Type names are spelled as the templates write them.

## Provider actions and triggers

| provider | kind | type | SA | AO | proven | unit tests | HB | templates | gaps (one line each) |
|---|---|---|---|---|---|---|---|---|---|
| files | trigger | `files/new_file@1` | yes | yes | yes | test_files, test_files_flow | no name | a5, r8 | fixed G1/G3: `subfolders`, `exclude`, lock and hidden files skipped; `pattern`/`exclude` ignore case; G2 fires on change too; connection `root` ignored, `FLOW_FILES_ROOT` decides |
| files | action | `files/write_file@1` | yes | yes | yes | test_files | :1319 | a10, s6 | takes text, Base64 or an artifact of the run; no append; conflict only overwrite yes/no; no content fails (`content_missing`) |
| files | action | `files/move_file@1` | yes | yes | – | test_files | no | a5, r8 | – |
| files | action | `files/read_file@1` | yes | yes | – | test_files | no | – | fixed G4: hands the file to the run as an artifact |
| docs | action | `docs/pdf_text@1` | yes | yes | yes | test_docs, test_exports | generic | a1 | page range, OCR; no text layer fails (`no_text_layer`) unless `allow_empty` |
| docs | action | `docs/csv_read@1` | yes | yes | – | test_docs, test_exports | generic | – | delimiter detected (`;`, `,`, tab, pipe) when none is given |
| docs | action | `docs/csv_write@1` | yes | yes | – | test_docs | generic | a10, a3 | `encoding`: `utf-8-sig` for Excel, `cp1252`/`latin-1` as bytes |
| docs | action | `docs/docx_fields@1` | yes | yes | yes | test_docx_template | generic | – | the values a Word template needs, as JSON Schema; a section with names inside is read as a list |
| docs | action | `docs/docx_fill@1` | yes | yes | yes | test_docx_template | generic | s6 | text only: no pictures as values, no PDF output, contents lists are updated by Word |
| docs | action | `docs/cited_text@1` | yes | yes | – | test_cited_text | generic | s7 | compares words only: whether a paragraph follows from its quotation is for a person to decide |
| docs | action | `docs/xml_read@1`, `docs/xlsx_read@1` | yes | yes | – | test_docs | generic | – | – |
| http | action | `http/get@1` | yes | yes | yes | test_http_provider | :995 | – | fixed G5: `as_artifact` keeps the answer as an artifact; answer headers not returned |
| http | action | `http/request@1` | yes | yes | – | test_http_provider | :995 | – | no form-urlencoded/multipart; no "do not fail on 4xx"; timeout fixed 30 s |
| http | action | `http/event@1` | yes | yes | – | test_http_provider, test_http_internal_target | :997 | – (notification channels) | – |
| mail | trigger | `mail/received@1` | yes | yes | yes | test_mail_inbox (live parts gated) | :968 | a1, a12, r1 | **G6** password login only (no OAuth2 for M365/Google); filters `from`, `subject_contains`, `with_attachment`, `skip_automatic` in the provider |
| mail | action | `mail/send@1` | yes | yes | – | test_mail | :968 | a12, a7, r1 | attachments inline base64 only, no `artifact` input; `body` is an undeclared alias of `text` |
| mail | action | `mail/move@1` | yes | yes | – | test_mail_inbox (live gated) | :971 | r1 | no mark-as-read action |
| mail | action | `mail/attachment@1` | yes | yes | yes | test_mail_inbox | :971 | a1 | – |
| schedule | trigger | `schedule/cron@1` | yes | yes | yes | test_schedule* | "Zeitplan" | a10, a3, a9, a7, r3 | fixed: `L`, `LW` (ADR 0208), `every_min` (ADR 0206); no start/end date, no `#`/`W` |
| soap | action | `soap/call@1` | yes | yes | yes | test_soap | :1015 | a10 | no WS-Security UsernameToken |
| soap | action | `soap/lookup@1` | yes | yes | yes | test_soap | :1035 | – | – |
| sql | action | `sql/query@1` | yes | yes | yes (PostgreSQL, TLS) | test_sql, test_sql_tls (live gated) | :1045 | many | PostgreSQL only (ADR 0090) |
| sql | action | `sql/execute@1` | yes | yes | – | test_sql | :1045 | many | RETURNING rows capped at 10 000 while `row_count` is the full count; no bulk insert |
| webhook | trigger | `webhook/receive@1` | yes | yes (ADR 0207) | standard v1a, hmac | test_webhook*, test_hook_relay | :1067 | a8, s3 | oidc/mtls not proven; mtls served by neither edition; fixed: named query parameters (`query`), form fields (`data.form`); multipart not accepted; injected `answer` not in the schema |
| modbus | trigger + 2 actions | `modbus/registers@1`, `modbus/read@1`, `modbus/write@1` | no | no | – | test_modbus | no | – | dev stack only; `readable` accepts `type`/`min`/`max` that have no effect |
| mqtt | trigger + action | `mqtt/message@1`, `mqtt/publish@1` | no | no | – | test_mqtt (broker gated) | no | – | dev stack only; publish without `timeout` |
| mcp bridge | actions (derived) | from the approved manifest | no | no | – | test_mcp_bridge | no | – | no compose sets `FLOW_PROVIDER=mcp` |
| link bridge | actions (derived) | `<addon>/<action>@N` | no | opt-in `flow-link` | – | test_link_bridge | no (docs/providers/links.md) | r2, s2, s4 | add-on events without `events:receive`/flow-link-in (known) |

## Built-in steps and triggers

| kind | type | proven | tests | gaps / oddities (by reading) |
|---|---|---|---|---|
| trigger | `manual@1` | yes | many | fixed (ADR 0202): `POST /runs` starts only workflows with a start by a person and checks a start by hand against the manual trigger |
| trigger | `api@1`, `mcp@1` | – | test_mcp*, test_llm_gate | the start check takes `triggers[0].input_schema`, the MCP listing the `mcp@1` one |
| trigger | `form@1` | – | test_my_tasks_forms | named `config.form` locked at release; the console page reads `input_schema` (?) |
| trigger | `webhook@1` (person's token) | – | test_person_webhooks | no template |
| trigger | `workflow@1`, `workflow/event@1` | – | test_recovery_api, test_workflow_events | no template uses `workflow/event@1` |
| control | `switch@1`, `repeat@1`, `try@1`, `end@1` | via templates | test_planner | fixed: `when`/`until` must be one whole expression (FLOW-EXPR-NOT-EXPRESSION) |
| control | `for@1` | – | test_planner | `max_parallel` in schema and form, never read |
| control | `parallel@1` | – | test_planner | runs branches one after another (ADR 0030); the palette says "Gleichzeitig" |
| control | `block@1` | – | test_validator, test_sections | form offers four identity modes, only `service` passes; `of` read nowhere |
| control | `batch@1` | – | test_planner, test_batches | – |
| wait | `wait@1` | – | test_planner | fixed: a fixed `until` needs ISO with zone (FLOW-WAIT-UNTIL-TIME); an expression that is no time fails the step cleanly |
| wait | `wait_signal@1` | – | test_planner | – |
| step | `subflow@1` | – | test_subflows | the form cannot produce a digest-pinned subflow |
| step | `validate@1` | yes | test_planner, test_approvals | `review` silently ignored with `on_reject: fail` |
| step | `set@1`, `transform@1`, `data@1` | – | test_planner, test_dataops | no template uses `transform`/`data` |
| model | `llm@1` | yes (LiteLLM) | test_llm_* | `prompt` not required |
| model | `llm.tools@1` | – | test_llm_tools | writing tools without `assignees` refused only at run time; duplicate tool names not refused |
| step | `mcp@1` | – | test_mcp_runtime | – |
| wait | `approval@1` | yes | test_approvals and more | escalation help mentions "reassign", which does not exist (`assignees: {}` refused now) |
| step | `notify@1` | – | test_notifications | – (`to: {}` refused now) |
| step | `answer@1` | – | test_answer, test_webhook_answers | FLOW-ANSWER-OFF untested; form allows status codes the schema refuses |
| step | `artifact.put@1`, `artifact.get@1`, `state.get@1`, `state.set@1`, `emit@1` | – | unit only | `media_type` free in the schema, refused at run time |

## Connections

| # | finding | proposal |
|---|---|---|
| C1 | `POST /connections` required `hosts`; a webhook connection verifies inbound calls and has no target, so the sender was entered and became a needless way out. | fixed (ADR 0201): no hosts needed; a host only for the key set of an oidc hook |
| C2 | Connection fields have no form texts (`form_texts.py` covers step inputs only). | add labels and hints for the connection form |

## Proposals, by benefit for small and medium companies

1. ~~G4 `files/read_file@1`~~ done.
2. ~~G5 http answers as artifacts~~ done.
3. G6 OAuth2 for IMAP and SMTP (Microsoft 365, Google). L.
4. ~~Folder trigger: subfolders, exclude pattern~~ done; "new only" (G2) open.
5. ~~Mail trigger: filters (from, subject, attachment, automatic)~~ done.
6. ~~Schedule: last (work) day of the month, interval~~ done (ADR 0208, 0206).
7. ~~Validator: whole expressions, non-empty principals, `wait.until`~~ done.
8. ~~Webhook in the add-on edition~~ done (ADR 0207); ~~query parameters and form fields in the event~~ done.

Need proof on the test installation: `mail/send@1`, oidc and mtls hooks,
`answer@1`, `notify@1` channels, `http/event@1`, link actions, `mail/move@1`.

## Fixed on this branch

- FLOW-DEF-HOST took `schema.table` in a SQL statement for a host.
- `POST /connections/{name}/use-rights` granted a right for an unknown connection.
- `llm.tools@1`: a `type` in a tool's `with` replaced the declared type at run time, past the release check of its effect.
- `mqtt/publish@1` could not redeem the secrets of its connection when hosted.
- Tests for refusals without one (http, docs, soap); stale handbook line on `http/get@1`.
- ADR 0201: a webhook connection needs no hosts (C1).
- ADR 0202: `POST /runs` starts only a workflow with a start by a person, and checks the input of a start by hand.
