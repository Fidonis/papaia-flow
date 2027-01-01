# Console sign-in

The console (`apps/console`) signs persons in through flow-api (ADR 0147).
flow-api keeps the session; the browser holds only the cookie
`__Host-flow_session`. Without `FLOW_CONSOLE_CLIENT_KEY` flow-api serves no
console and behaves as before.

## Settings of flow-api

| Variable | Meaning |
|---|---|
| `FLOW_CONSOLE_CLIENT_KEY` | PEM of the P-256 client key of `flow-console`; the `kid` is read from `<name>-jwks.json` next to it. Write both with `flow-pki idp-identity <dir> flow-console`; give the JWKS to `flow-idp setup` as `console_client_jwks` |
| `FLOW_CONSOLE_URL` | origin of the console, e.g. `https://flow.example.com` (`https`; `http` only on loopback). The redirect address is `<origin>/auth/callback`, the back-channel logout address `<origin>/auth/backchannel-logout` |
| `FLOW_OIDC_ISSUER` | issuer of the realm |
| `FLOW_CONSOLE_AUTHORIZE_URL` | authorization endpoint as the browser reaches it; from discovery when empty |
| `FLOW_IDP_TOKEN_URL`, `FLOW_OIDC_JWKS_URL` | token endpoint and keys as flow-api reaches them; from discovery when empty; the client assertions of `flow-console` go to this token endpoint and name the issuer as their audience |
| `FLOW_CONSOLE_LOGOUT_URL` | end-session endpoint as flow-api reaches it; from discovery when empty; without it signing out ends the console session only |
| `FLOW_CONSOLE_DIR` | directory of the built console (`make console-build`, `apps/console/dist`); it must hold the Vite manifest `.vite/manifest.json` |
| `FLOW_CONSOLE_CONTACT` | where persons without a `flow-*` role ask for access (at most 200 characters); without it the console says "Ansprechstelle nicht hinterlegt." The help page names it too |
| `FLOW_INSTALLATION_NAME` | name of the installation in the frame without a platform catalog (1 to 60 characters, default `papaia`) |
| `FLOW_INSTALLATION_SUFFIX` | suffix of the brand next to the name without a platform catalog, for example the name of a test installation (at most 60 characters, empty: none); the brand link is named "<name> <suffix>, Übersicht" |
| `FLOW_PLATFORM_CATALOG` | the platform catalog `platform/services.json` (read only); switcher, module names and brand of the frame come from it and are read again on every page (ADR 0148). The logo `brand-logo` next to it is served under `/_kit/brand/logo` when its SHA-256 is the catalog's `branding.logo_sha256` and it is PNG or SVG without script or event handler |
| `FLOW_PREFS_URL` | the core service `prefs` (`http://prefs:8080` in the add-on); set, language and appearance of the console come from there and the frame writes them there (ADR 0178). Empty: standalone, the choices stay in the session |
| `FLOW_PREFS_COOKIE_DOMAIN` | domain of the shared cookie `pk_ui`, e.g. `papaia.example.org` (lower case); empty: a cookie of Flow's host only |

A setting that does not fit stops the start of flow-api with its name. With
`FLOW_OIDC_ISSUER` alone the four endpoints come from the discovery document;
they are checked once it is read.

## Identity provider

Set at the client `flow-console`: valid redirect URI exactly
`<origin>/auth/callback`, web origin exactly `<origin>`, post-logout redirect
URI `<origin>/`, back-channel logout URL `<origin>/auth/backchannel-logout`
with "back-channel logout session required". The scope `aud-flow` is an
optional scope of the client, never a default scope. The end-session
endpoint must accept a `POST` of the client's refresh token with its client
authentication; if it refuses, the browser signs out there without a token
and the identity provider may ask the person to confirm.

## Frame (ADR 0148)

Every page is the frame of the platform kit, rendered by flow-api:

- `/_kit/<kit version>/…` serves the stylesheet, script, symbols and fonts of
  the vendored kit; the reverse proxy passes `/_kit/` to flow-api like `/` and
  `/assets/`.
- `POST /_kit/appearance`, `/_kit/language` and `/_kit/sidebar` are the forms
  of the frame. With `FLOW_PREFS_URL` appearance and language are written to
  `prefs` (`PUT /api/v1/preferences/me` with `If-Match`, the person's token
  exchanged by `flow-console` for `papaia-prefs`), one audit row
  `papaia.audit/1` with the field name and without the value, and the session
  cookie `pk_ui`; without it they stay in the console session. The sidebar is
  the cookie `pk_sidebar`.
- In the stack every page takes language and appearance from `prefs`: read at
  sign-in, read again before the page when `pk_ui` names another etag (a
  change in Mein Bereich or another module), never from a claim. When `prefs`
  does not answer the page renders with the values last read, else with the
  browser's language and the system appearance, and `prefs` is asked again
  after 30 seconds. Before such a read the person's token is renewed when it
  is due; a session the identity provider ended leads to the sign-in.
- The frame writes to `prefs` only with an audit row: flow-api needs its
  database and `PAPAIA_MODE=suite`. Otherwise the start logs `prefs writes
  are not audited` once and the forms answer 503; pages still read `prefs`.
- `/_kit/brand/logo` is the installation's logo from the catalog's folder
  (content policy `sandbox`, nothing else loaded).
- After signing out from the account menu the browser shows `/_kit/signed-out`
  ("Sie sind abgemeldet.").
- `/help` lists Flow's terms from the glossary of the platform and the contact.
- The stylesheets of the console's bundle (`assets/<name>.css`, named for the
  entry in `.vite/manifest.json`) are linked in `main` before the entry
  script. flow-api accepts no other name there and serves no page from such a
  manifest (ADR 0154).
- The editor and the run view are loaded with their page: the graph
  library's stylesheet and the canvas rules come with them, so every other
  page carries the kit's stylesheet alone (ADR 0148).

## Run view (FL-07)

`/runs/{run_id}` shows one run, read with the session from
`GET /api/v1/runs/{run_id}`:

- the header with the workflow, its version, the state, the origin (by hand,
  form, call from outside, schedule, event, module, assistant) and the
  identity the run acts as;
- one row per step with state, duration, identity ("Anna Beispiel" or
  "Dienstkonto svc-flow-events"), attempts and the flag "schreibt" for a step
  whose capability writes or sends. A provider step has the declared effect
  of its capability, an `mcp` step that of its tool; of the built-in steps
  `llm`, `state.get` and `artifact.get` read and all others write. An
  undeclared effect counts as writing, also when the catalogue cannot be
  read; the view then still opens. Only the manifests of the run's
  providers are read.
  Every step acts as the identity of the run record; Flow never switches
  identity within a run;
- the error of a failed step in pattern 8 of the kit: "Zielsystem nicht
  erreichbar." (`FLOW-TARGET-UNREACHABLE`; also for the error class
  `retryable`, which the providers use for a refused or lost connection and
  which does not tell it from a server error of the target), "Keine Berechtigung im
  Zielsystem." (`FLOW-TARGET-FORBIDDEN`) or "Der Schritt … ist
  fehlgeschlagen." (`FLOW-STEP-FAILED`), with the number of attempts, the
  next action and the reference (code and trace id, else the run id). No
  message, detail or trace of the step is shown;
- the payload only with a view into it; otherwise "Nutzdaten: zurückgehalten";
- the run tree (FLOW-066): the steps of the run's version on the computed
  canvas of the editor, laid out as the editor lays them out, each with the
  state it has in this run; a step the run did not pass (a branch not taken,
  an error path that was not needed) says "Nicht durchlaufen". The canvas is
  read only. flow-api gives the block structure as `tree` in the answer of
  `GET /runs/{run_id}`: triggers and steps with id, type and title and the
  nesting of their step lists (`steps`, `cases`, `default`, `catch`,
  `finally`, `branches`, `compensate`), never the settings of a step
  (inputs, conditions, configuration). A definition with more than 500
  steps and triggers has no tree; the list of steps stays;
- "Technische Angaben" (FLO-08-A2, FLOW-066), a closed section at the end,
  for `flow-admin` only: run number, technical state, digest of the
  version, correlation id, trace id, position, the run it retries and the
  first run of the chain, the failed step, error class and code, the cause
  of a hold and the watchdog's finding, and per step its type, connection,
  attempts, attempts not sent, start, end, duration, error class and code.
  They are read from `GET /runs/{run_id}/details`, which answers 404 for a
  run outside the caller's rights and 403 (`FLOW-ACCESS-NO-ROLE`) to
  everyone without the realm role `flow-admin`; `technical: true` in the
  run answer only tells the page whether to ask. The details carry no
  payload: no input, output, message, detail or trace, and a code or class
  that is not a single plain token is left out;
- "Fortsetzen" (a new run from the failed step) and "Abbrechen" (with a
  reason) when flow-api allows them; resuming a writing step, and continuing
  a held run, asks first in the kit's confirmation dialog ("Lauf
  fortsetzen?", focus on "Abbrechen"; Escape sends nothing). One action is
  sent at a time. Both
  are the existing endpoints `POST /runs/{run_id}/retry` and
  `POST /runs/{run_id}/cancel`, which check the right again and are audited
  as before. A run held after the retries of a step ("Angehalten", ADR 0157)
  shows that step with `FLOW-TARGET-UNREACHABLE`; "Fortsetzen" continues the
  same run through `POST /runs/{run_id}/continue` (audit entry `continue`)
  and sends the step again with the same idempotency key.

A run the person may not see shows "Diese Seite gibt es nicht, oder Sie
dürfen sie nicht sehen."; the API answers 404 and names nothing of it. The
duration comes from the start and end of each step, which the execution
layer keeps since migration `0018_step_times.sql`; steps of runs from before
it show "–".

## Library and sharing (ADR 0156)

- `/workflows` is the library ("Abläufe", navigation group "Bauen"): the
  workflows a person may see with status, trigger, last run, owner and
  folder; search over title and description, filters status, trigger and
  folder.
- "Teilen" gives a person or a group "Ausführen", "Bearbeiten" or "Prüfen" on
  one workflow, optionally until a date (end of that day). Nobody grants a
  level or a period beyond their own; the dialog then says "Sie können kein
  Recht vergeben, das Sie selbst nicht haben." Folders are shared over the
  API (`POST /api/v1/shares` with `folder`).
- A share opens only what its level says: "Ausführen" sees and starts the
  workflow and lets the person handle their own runs; "Bearbeiten" adds
  saving drafts within the reach of an author; "Prüfen" approves the
  release. Operator duties (promotion, triggers outside stage G, kill
  switch, other people's runs) come from bindings only, set by an
  administrator.
- Moving a workflow needs the own right to edit in the target folder and in
  every folder the workflow was in; a share of the workflow is not enough.
- Shares are read on every request; an ended or revoked share works no more
  from the next request. Each share and each revocation is an entry of the
  audit (`share.created`, `share.revoked`).
- Shares of a workflow or folder: `GET /api/v1/shares?workflow=<name>` or
  `?folder=/<path>`; revoke with `POST /api/v1/shares/<id>/revoke`.

## Requests for workflows and Studio (ADR 0234, ADR 0235, ADR 0236)

- `/workflows/requests` ("Anfragen", reached from the library) is the inbox
  of requests for workflows: `flow-author`, `flow-deployer` and `flow-admin`
  accept a request, decline it with a required reason or link the workflow
  that answers it (`GET /api/v1/workflow-requests?state=undecided|all|<state>`,
  `POST /api/v1/workflow-requests/{request}/decision` with `decision`
  `accept`, `decline` or `link`, `reason`, `workflow`). Every person sees her
  own requests below; each step is an entry of the governance chain
  (`workflow_request.submitted`, `.accepted`, `.declined`, `.linked`) without
  the texts.
- A person asks through Studio's relay: `POST /api/v1/workflow-requests`
  (`title`, `description`, `app_ref`; `Idempotency-Key` required; at most 20
  undecided per person), `GET /api/v1/me/workflow-requests` and
  `GET /api/v1/workflow-requests/{request}` (her own request only).
- Studio lists the workflows that use an app with
  `GET /api/v1/studio-apps/{app}/workflows` and those with a step of an
  operation of the catalog with
  `GET /api/v1/catalog-operations/{entry}/{operation}/workflows`: only the
  workflows the person may see, with title, folder, status and the
  referencing steps.
- `GET /api/v1/runs/{run_id}` carries `waiting_step` (`id`, `title`, `kind`:
  `approval`, `form`, `signal`, `timer`, `retry` or `other`) while the run
  waits, else `null`.

## Test run, review and versions (ADR 0163)

- `/workflows/{name}/test`: test run of the stored workflow. The input (a
  JSON object) is prefilled from the input schema of the trigger
  (`GET /api/v1/workflows/{name}/test-run/sample`, ADR 0170): each field with
  its example, else a placeholder of its type such as `2026-05-12`, marked
  "Beispiel" with the fields that carry a placeholder. The author changes the
  input as needed and chooses whether approvals end
  "genehmigt" or "abgelehnt". Nothing is written, sent or deleted: a writing
  step shows "Würde senden: …" with its input, a reading step is read in the
  target in the person's name (below; without a test-run sign-in it needs a
  sample output), a failing step is red with a plain sentence and the steps after it
  are "Nicht erreicht". The result carries the label "Probelauf"; it is no
  run and appears only in the audit trail (`workflow.test_run`, `mode: test`).
- Starting a test run signs the person in silently at `flow-engine`
  (ADR 0179): `POST /auth/test-run` keeps the request (workflow, input,
  approval choice, the editor's definition) in flow-api's memory and answers
  the address of the authorization endpoint for `flow-engine` with
  `prompt=none`, scope exactly `openid`, PKCE `S256`, `state` and `nonce`. The
  identity provider answers at `/auth/test-run/callback` without a sign-in
  page. flow-api checks state, session and person and hands code and
  verifier to flow-control (`redeem_trial_code`), which redeems them with
  `private_key_jwt` of `flow-engine`: only an ID token for `flow-engine` with
  the nonce and the session's `sub`, an access token with at most one
  audience and without `offline_access`; a refresh token is discarded, an
  offline one revoked and the sign-in refused. flow-control holds the access
  token in memory, keyed by a random trial id and bound to the person, until
  `end_trial` after the test run or its expiry (240 s, test profile 60 s);
  never in the database, a log, the audit row or a cookie. The redemption is
  one `papaia.audit/1` row `workflow.test_run_sign_in` (`mode: test`, the
  correlation id of the start; `denied` with `FLOW-TRIAL-SIGN-IN-FAILED`).
  The page comes back at `/workflows/{name}/test?trial=<id>` and reads the
  result once (`GET /auth/test-run/<id>`, only the same session).
  `login_required` or `interaction_required` shows "Bitte melden Sie sich
  erneut an. Der Probelauf wurde nicht gestartet." with a link to sign in
  again (`FLOW-TRIAL-SIGN-IN-REQUIRED`, 401); nothing starts and nothing
  falls back to a delegation. Any other answer names its error class only
  (`FLOW-TRIAL-SIGN-IN-FAILED`, 502).
- Reading steps of a test run run under the person on a worker (ADR 0180).
  flow-api queues each reading step at flow-control (`trial_read`) and waits
  for it (`trial_read_wait`) within the step's timeout, at most the rest of
  the token's life. flow-control queues only a step whose action the
  provider declares as `read` and only for the person of the test run; a
  step of a service account is read only when that account is among the
  person's rights of use (FLO-27-A5, checked by flow-api and again by
  flow-control), otherwise it is red ("Es gab keinen Zugang in Ihrem
  Namen.") and nothing is exchanged or called; a
  worker claims it with `/worker/v1/trials/claim` (job kind `trial_read`,
  version 1), gets the token exchanged for exactly the step's audience and a
  context assertion with `ty_mode: test`, marks its one attempt, calls the
  provider on its own network and reports the output or the class of the
  error. A worker refuses a claim that is not a direct read, and a provider
  refuses any action but a reading one under a test run. The page marks a
  read step "Gelesen in Ihrem Namen"; a failed read is red with a plain
  sentence ("Das Zielsystem hat keine Daten geliefert.", "… nicht
  rechtzeitig geantwortet.", "Es gab keinen Zugang in Ihrem Namen.") and the
  steps after it are "Nicht erreicht". Each exchange is one
  `papaia.audit/1` row (purpose `flow.trial`, audience, time, correlation
  id; no content) that Me lists under "In meinem Namen". A test run is no
  run: it appears only as `workflow.test_run` (`mode: test`, with the number
  of reads) and never counts for the active version. Reads live in
  flow-control's memory only; a restart of flow-control ends the test run.
- `/tasks/releases/{id}` (the link of the review task): status line
  ("Wartet auf Prüfung seit …", "Geprüft, aber noch nicht aktiv", "Aktiv seit
  … (Version …)", "Abgelehnt von …" with the reason), what changes and a text
  compare against the version active before. Steps whose value or condition
  reads the answer of a model step are listed under "Modellabhängige
  Schritte" with the notice "Diese Schritte verwenden die Antwort eines
  Modells als Wert oder Bedingung. …", each with the badge "modellabhängig"
  and "Antwort von: <model step>" (FLO-45-A9; flow-api derives the list from
  the check of the version, ADR 0159). "Freigeben" or "Ablehnen"
  (reason required); while four eyes hold (setting on or profile `kritis`),
  the author sees no buttons but
  "Sie können Ihre eigene Version nicht prüfen. Es wurde nichts geändert." /
  "Bitten Sie eine zweite Person mit der Rolle Flow-Prüfer um die Prüfung.".
  A reviewed version is activated with "Jetzt aktivieren"; running runs end
  on their start version. A version with a model step has the card
  "Prüfsatz-Lauf des Modells" (ADR 0083, #262): whether the run is
  missing, waits, runs, passed or did not pass, and the test cases that failed
  with the check each missed; an answer of the model is never shown. Whoever
  may edit the workflow starts the run with "Prüfsatz-Lauf starten"; everybody
  else reads who can. The page follows the run by itself. Until it passed,
  "Freigeben" and "Jetzt aktivieren" are disabled and say why; "Ablehnen"
  stays possible. Where no run can help (no model route, a prompt that reads
  run data, no test set) the card says what to change instead of offering one.
  The editor links the page of a submitted version with "Zur Prüfseite".
- `/workflows/{name}/versions`: every version without a time limit, compare
  of two versions, "Wiederherstellen" submits the content of a version as a
  new draft under a new number that needs a review; the active version stays
  active until then (ADR 0170). The confirmation names the number: "Version 2
  wird als neuer Entwurf 6 angelegt. Die aktive Version bleibt aktiv, bis 6
  geprüft und aktiviert ist." The list shows the new number as "Entwurf" with
  "Wiederhergestellt aus Version 2", or as "Abgelehnt" when its review
  rejected it (its content can be restored again); the earlier versions stay
  unchanged, and deployments and runs keep the number they were activated or
  started under, also when a rollback brings the same content back while the
  restore waits.
- Every writing action asks first. The dialog names the workflow (and the
  submitting person for a decision), the focus starts on "Abbrechen", Escape
  and a click beside the dialog cancel without a change.

## Submit for review (FLOW-092, ADR 0163 addendum)

- The editor shows "Zur Prüfung einreichen" next to "Testen" ("Neu
  einreichen" after a rejection, with the band "Abgelehnt von … am …"); the
  library row menu has the same action. Both open one dialog.
- The action first saves pending changes, then sends the stored definition
  to `POST /api/v1/workflows/plan`. Its answer carries the read-only block
  `submission`: `allowed`, `reason`, `risk_level`, `risk_reasons`, `slots`,
  `deputy_required`, `deputy`, `four_eyes`, `change_class`, `changes`,
  `compare`. It is computed by the same `prepare` and the same checks as
  `POST /api/v1/releases` and writes nothing (no release, chain entry,
  deputy or command to flow-control).
- A caller without `edit_draft` in every folder of the workflow gets only
  `reason: no_edit_right` (no level, slot, deputy or compare); a caller who
  may not see the active version gets no compare against it.
- Reason codes: `no_edit_right`, `deputy_missing`, `class_outside_role`,
  `service_account_not_selectable`, `already_in_review`,
  `definition_invalid`, `review_not_needed` (level G or a cosmetic change
  that needs no release; flow-control would answer
  `FLOW-RELEASE-NOT-NEEDED`), `no_draft` (library rows only). Each has a
  plain text in the console; a disabled action carries it through
  `aria-describedby`.
- Library rows (`GET /api/v1/library`, `GET /api/v1/workflows`) carry
  `may_submit` and `reason`.
- Submitting stays `POST /api/v1/releases` with `definition`,
  `change_note` and `deputy`. A refusal is shown in the dialog with the
  catalogue title and code; nothing typed is lost.
- The slot "self" is shown only while four eyes are off.

## Guided start, templates and administration (ADR 0165)

- `/` (overview): the welcome "Willkommen in Flow" with "Geführt einrichten",
  "Aus Vorlage" and "Leer beginnen" for persons with the role `flow-author`,
  `flow-deployer` or `flow-admin`. "Nicht mehr anzeigen" hides it in this
  browser; "Hilfe › Begrüßung erneut zeigen" shows it again. Below it, every
  person sees "Meine Aufgaben" (the first five open tasks, the count and "Alle
  Aufgaben") and "Läufe mit Problem": the five newest runs the person may see
  in the state failed, held (`paused`), waiting for a review or with a failed
  undo, read through `GET /api/v1/runs?state=…`. A person to whom flow-api
  shows no runs (401 or 403) gets no such block. Persons without one of the
  roles above also see the workflows they can start.
- `/start`: four questions ("Wann soll der Ablauf starten?", "Was fragt das
  Formular?", "Wer entscheidet?", "Wer erfährt das Ergebnis?"), then title,
  short name, folder and, where needed, the service account. "Entwurf anlegen"
  stores a draft like every other draft (`POST /api/v1/start/drafts`).
- `/templates`: the gallery. A template whose block this installation does
  not have is "Gesperrt" with the reason. The weekly overview needs the
  provider `schedule`. "Neues Dokument verschlagworten" needs the archive
  link and a model gateway, and reads the model from the installation value
  `default_model`.
- `/admin/settings` ("Einstellungen", "Angebundene Dienste") and
  `/admin/service-accounts` ("Dienstkonten") are for `flow-admin`. Anyone
  else gets "Kein Zugang"; the API answers 403. The frame offers the group
  "Verwaltung" only to `flow-admin`.
- "Telemetrie" on `/admin/settings` and on the page of a workflow
  (`/workflows/<name>/versions`) sets what its runs send to the collector of
  traces: "Qualität" or "Aus" (ADR 0240). Without an OTLP endpoint the card is not
  there. The installation is for `flow-admin`, a workflow for `flow-admin` as
  owner of its folder; others who see the workflow read its mode. On the settings page it
  also says how many traces of erased runs the collector has not deleted yet (ADR 0243).
- "War das Ergebnis hilfreich?" on `/runs/<id>` takes a thumb up or down for a run
  that succeeded with a model (ADR 0245). Whoever sees its result sees the one
  rating and can change it or take it back ("Zurücknehmen"). It is there only with a receiver of ratings
  and while the traces of the workflow are on.
- "Debug" on the page of a workflow asks for, releases and ends debug of its
  traces (ADR 0241). `/workflows/<name>/debug` shows this card alone: the message
  about a request leads there, and a data protection officer needs no role in the
  folder for it.
- While debug is on, `/forms/<name>`, `/tasks/approvals/<id>` and `/runs/<id>` carry a
  notice at the top (ADR 0246). It cannot be closed. What is entered without it is not
  recorded with its content. The page of a run says whether its content is recorded.
- Debug with content is meant for an installation with one `flow-worker`, as the bundle
  has it. Several workers do not know each other's connection settings. A text
  that holds a credential in a form that is not clear hides itself and the rest of the
  run (ADR 0242).

## Deliveries

Both deliveries ship the console; it opens after a fresh installation
without a step by hand.

- Image: a build stage compiles `apps/console` from its lock file with a
  pinned node image; the runtime image carries only the built files under
  `/opt/flow-console` and sets `FLOW_CONSOLE_DIR`.
- Keys: flow-pki-init makes the P-256 key of `flow-console` once in
  flow-api's own directory (`/run/flow/flow-console.pem` with
  `flow-console-jwks.json`); only flow-api mounts it, read-only. The client
  has no secret.
- Add-on: the manifest declares the public key under `client_keys`
  (`keys/flow-console.jwks.json` of the add-on's configuration folder), next
  to the key of `flow-engine`, which takes the delegations and the silent
  sign-in of test runs; the core's realm sync registers both. The console's
  origin is `FLOW_HOST`. The
  sign-in addresses come from `client_addresses` (contract generation 18):
  `flow-console` gets `/auth/callback`, the web origin, `/` after logout and
  `/auth/backchannel-logout`; `flow-engine` gets `/auth/delegation/callback`
  and `/auth/test-run/callback`, all on the host of `integration.nginx`.
  Nobody enters an address in the realm.
- Standalone: `flow-idp setup --console-url <FLOW_PUBLIC_URL>` (run by
  `flowctl install`) creates `flow-console` with its key and sets redirect,
  web origin, post-logout and back-channel logout addresses exactly, and the
  redirects `/auth/delegation/callback` and `/auth/test-run/callback` of
  `flow-engine`. With an external issuer the operator registers the clients
  (handbook).
- Browser test against a running delivery: `make console-e2e-delivery` with
  `FLOW_DELIVERY_URL`, `FLOW_DELIVERY_USER`, `FLOW_DELIVERY_PASSWORD` and
  `FLOW_DELIVERY_NAME`.

## Editor and drafts (ADR 0166)

- `/workflows/new` ("Neuer Ablauf" in the library, "Leer beginnen" on the
  overview): title, short name and folder, then the editor. The workflow is
  stored with the first save that gives a valid definition; until then the
  status line says it is not saved yet.
- `/workflows/{id}/edit` (the title of a row in the library): the newest
  stored version. The editor saves one second after the last change
  ("Wird gespeichert …", "Gespeichert <Uhrzeit>") with `PUT
  /api/v1/workflows/{id}/draft` under the revision it read (`If-Match`).
  If someone stored a newer version in between, the editor shows
  "<Name> hat diesen Entwurf inzwischen geändert." with "Neu laden" and
  keeps the change in the window.
- Opening a workflow takes its edit lock for 120 s; the open editor renews
  it every 30 s and ends it when the page is left. While a person holds it,
  everyone else sees "Wird von <Name> bearbeitet." and only reads; every
  draft save of that workflow by someone else is refused (409
  `FLOW-DRAFT-LOCKED`). A lock of a closed browser ends by itself after
  120 s.
- A block of an integration the person may not use (no right of use for any
  of its connections) is locked in the palette with the reason; a draft that
  names such a connection is refused with 403 `FLOW-ACCESS-NO-USE-RIGHT`.
  Grant the right of use to let the person build with it.

## Words, titles and the navigation (FLOW-051)

- Triggers are shown by their kind, as the run identity names them: "Von
  Hand", "Formular", "Zeitplan", "Aufruf von außen", "Aus einem Modul",
  "Ereignis". The trigger filter of the library is a choice of these kinds;
  `GET /api/v1/library?trigger=` takes a kind as well as a trigger type.
- `GET /api/v1/runs`, `GET /api/v1/runs/{run_id}` and
  `GET /api/v1/approvals/{task}` carry `workflow_title`, the title from the
  definition of the run's deployment (`null` without one); the pages show it
  instead of the name. It is metadata of the definition, not payload.
- Durations read "0,4 s", "1 min 30 s", "1 h", "3 d 2 h".
- The approval page lists under "Antrag" what the step carries besides its own
  settings (assignees, outcomes, quorum, due, escalation, form, app): the
  values `GET /api/v1/approvals/{task}` gives the assignee and the decision's
  hash covers. Nothing else is read.
- The library is a table from 1100 px on and a list below; an empty folder is
  "–".
- On a run page the navigation marks "Läufe" (since FLOW-052; before, it
  marked "Abläufe"); task pages mark "Meine Aufgaben". The page "Meine Aufgaben" has the frame's title as its one
  heading.
- The appearance button names the appearance it switches to ("Dunkler
  Modus" while the light appearance shows, "Heller Modus" while the dark one
  shows). The kit shell sets it on every page, also while the person follows
  the system and on flow-api's own pages (`/help`, `/_kit/specimen`).

## Run list (FLOW-052)

`/runs` lists the runs the person may see, newest first, under "Arbeiten" →
"Läufe". It reads `GET /api/v1/runs` with the session; flow-api checks the
right "view run metadata" for every run and leaves out the others, so the
list never shows a run the run view would refuse. There is no new endpoint,
role or scope. Each run of `GET /api/v1/runs` names who it ran as in the
shape of the run view, `identity: {kind, subject, name}` with the display
name of the directory (`Person <first 8 characters>` without one), not the
D-06 record with the initiator; a run without a known identity has
`identity: null` and shows "Nicht benannt".

- Filters: state, workflow (a choice of the workflows of the library) and the
  first and last day of the start. They are part of the page's address
  (`/runs?state=failed&workflow=leave-request&from=2026-11-01&to=2026-11-20`),
  so a filtered list can be bookmarked or passed on. The page checks every
  value before it asks flow-api: an unknown state, a name that is not a
  workflow name, a date that is no day, an unknown parameter or a first day
  after the last day is not applied and the page says so. The days are whole
  days in the browser's time zone; flow-api gets them as `since` and `until`
  with a time zone.
- Each run shows the workflow title (link to `/runs/{run_id}`), its number,
  its state, the start and who it ran as (the person's name or the service
  account). From 900 px on the list is a table, below a list of rows.
- 25 runs per page; "Weitere Läufe laden" continues after the last run
  flow-api looked at (`before`). flow-api names that run also when the
  person may see none of the page, and also on its last page: the page then
  says "Unter den neuesten Läufen ist keiner, den Sie sehen dürfen." (with
  filters: "… passt keiner zu den Filtern.") and offers "Ältere Läufe
  laden"; it says "Es gibt keine Läufe, die Sie sehen dürfen." only at the
  end of the scan. A further page that brings nothing ends the list with
  "Es gibt keine weiteren Läufe."
- A person without the right to see runs gets "Sie haben keine Einsicht in
  Läufe." and no run.
- A sent form links to the run it started ("Stand des Laufs ansehen",
  `/runs/{run_id}` from the `run_id` of the answer) and to the run list when
  flow-api names no run. The overview's block "Läufe mit Problem" links to
  the run list ("Alle Läufe").

## Reverse proxy

Pass `/`, `/auth/`, `/_kit/` and `/assets/` to flow-api. Limit the rate of `/auth/` per client address, for example 10 requests per
second with a burst of 20. Both deliveries do this: the edge of the
standalone edition with `limit_req` (10 r/s, burst 20, `429`), the way in of
flow-api for the core's proxy itself (`FLOW_API_EDGE_PORT`, the address from
the last entry of `X-Forwarded-For`), because the core's proxy takes no
limit. Neither passes the probes, the metrics or another `/.well-known/`
address. `GET /auth/login` needs no session and keeps a
pending sign-in for ten minutes; flow-api holds at most 10,000 and drops the
oldest first, so without the limit a flood of requests could make the
sign-ins of persons fail ("Die Anmeldung ist fehlgeschlagen").

## Behaviour

- Sessions, pending sign-ins and decisions live in the table
  `flow_api.console_state` (migration 0045, ADR 0178), shared by every
  replica of flow-api: a load balancer needs no sticky sessions, and a
  restart keeps the sessions. A row is found by the SHA-256 of the cookie,
  `state` or result id and is sealed (AES-256-GCM) with a key derived from a
  cookie only the browser holds; the table holds no token, code verifier or
  cookie in clear. Ended rows are removed by the next write of their kind.
- A session ends after the idle time of the identity provider without a call;
  an active session lives on, at most 12 hours after the sign-in.
- Signing out ends the session at the identity provider from flow-api; no
  token reaches the browser or an address.
- Signing out in another module ends the console session through the back
  channel; a session whose refresh is refused ends at the next call.
- A person without a `flow-*` role sees "Kein Zugang"; the API answers 403.

## Editor blocks (ADR 0161)

- The palette of the editor lists what `GET /api/v1/catalogue` returns: a block
  of a newly approved add-on link appears without a change in the console.
  Locked blocks are counted with their reason ("1 Baustein ist ausgeblendet:
  …").
- Labels and help of a block's settings come from its schema (`x-title`,
  `x-description` in `de` and `en`). A required field without both is a defect
  of the add-on's declaration.
- A catalogue entry needs an English title; without a German one the palette
  shows the English title.
- A stored setting the form cannot show (an expression in a yes/no or number
  field, a list, an object) is shown read-only and kept when the form is
  applied.
- `make check-validation-texts` (part of `make lint`) fails when a code of the
  API's check (`flow-definition` and the trigger field check of
  `flow-release`) has no plain text in
  `apps/console/src/i18n/validation.{de,en}.json`. Codes of release planning
  (`FLOW-REL-*`) are not part of it.

## Accessibility and narrow windows

- The console content passes axe-core with the rule tags of the kit baseline
  (WCAG 2.1 A and AA) without a violation: the start page in every state and
  the editor at rest, with an open menu, block choice or note, while moving a
  step, read-only and in a narrow window (`apps/console/test/a11y.test.tsx`).
  Violations of lower impact that cannot be fixed at once go with their
  ticket into `ui/a11y-known.yaml`, the known list of the kit's `pk-audit`;
  the list is empty.
- The editor can be operated by keyboard alone: Tab and Shift+Tab move
  through the toolbar and the workflow from the top, Enter opens a menu or the
  block choice, the arrow keys move inside it, Escape closes it and puts the
  focus back on the button that opened it.
- "Kompakt" in the toolbar shows the editor with less room and no ornament:
  lower cards closer together without the colour bar and the kind line, the
  palette as a plain list, the settings of a step dense in the small size.
  The choice is kept in the browser. The canvas keeps its insert points, menus and notes,
  each a button named by its place in the workflow ("Schritt nach … einfügen").
- When the context column beside an open step is too narrow for readable
  cards, it lists the steps in workflow order with the same insert points.
- In a window narrower than 1024 CSS pixels the editor shows "Zum Bauen wird
  ein breiteres Fenster gebraucht." and a link back to the workflows instead
  of the canvas; the draft and its undo history stay while the window is
  narrow.

## Meine Aufgaben and forms (FL-08, FL-09, FL-23)

Under "Arbeiten" the console shows "Meine Aufgaben" (`/tasks`),
"Formulare" (`/forms`) and "Läufe" (`/runs`, see "Run list").

- `GET /auth/tasks` is the one list of the signed-in person with one count:
  Flow's own tasks (read in process from `GET /api/v1/me/tasks` and
  `/api/v1/me/tasks/summary`) and the tasks of Data and Studio, merged by
  `pk_tasks.collect()` of papaia-kit. For Data and Studio the client
  `flow-console` exchanges its own token of the person for exactly one of the
  audiences `papaia-data` and `papaia-studio` (RFC 8693, `private_key_jwt`
  with the key of `FLOW_CONSOLE_CLIENT_KEY`; the assertion names the issuer
  as its audience and is posted to `FLOW_IDP_TOKEN_URL`, so an issuer with a
  fixed public host name accepts it at its internal address) and reads only
  their two task routes. Data and Studio are found by audience in `FLOW_PLATFORM_CATALOG`;
  without a catalog the list is Flow's own. A module that is stopped or does
  not answer is left out with the line "<Modul> ist gerade nicht erreichbar.
  Aufgaben aus <Modul> sind gerade nicht abrufbar."; the count counts the
  modules that answered.
- The realm must let `flow-console` exchange its own tokens for
  `aud-papaia-data` and `aud-papaia-studio` (RE-71, set by the realm sync of
  the platform). Nothing else is needed in Flow.
- `GET /api/v1/me/tasks/summary` answers `{open, overdue, revision}` with
  `Cache-Control: private, max-age=20`, so a counter polling every 30 s shows
  a decision within 60 s.
- An approval task of another person, and one that does not exist, is
  answered with 403 `FLOW-APPROVAL-NOT-ASSIGNED` (FLO-09-A2). The console
  page says "Diese Seite gibt es nicht, oder Sie dürfen sie nicht sehen." for
  it. A task that is the person's own through a role or a short group name,
  on a folder they hold no role on, is answered with 403
  `FLOW-APPROVAL-FOLDER-ROLE`, and the page shows the catalogue's text for
  it. Every other refusal of a decision (for example
  `FLOW-APPROVAL-SCOPE-REQUIRED`, `FLOW-APPROVAL-SELF`,
  `FLOW-APPROVAL-STALE`) is shown on the page with the catalogue's text,
  cause and next action in the page's language (`Accept-Language`).
- A decision from the console needs the scope `flow:approval.decide`
  (SE-48 b), which the session never carries. The page sends the decision
  (`task`, `outcome`, `parameter_hash`, optional `form` and `comment`; no
  other field, at most 32 KiB) with the session's synchronizer token and an
  `Idempotency-Key` to `POST /auth/decision`. flow-api keeps it for at most
  five minutes, bound to the session, and answers the address of the
  identity provider with the scope `openid aud-flow flow:approval.decide`;
  the session of the identity provider answers without a password. The
  callback checks that the token is the same person's and carries the
  scope, sends the one decision to `POST /api/v1/approvals/{task}/decision`
  with the page's key and correlation id, and forgets the tokens. The page
  comes back to `/tasks/approvals/{task}?decision=<id>` and reads the answer
  once at `GET /auth/decision/<id>` (two minutes); the id leaves the address.
- `flow-console` must be among the decision clients of the realm: the
  manifest declares `decision_clients: [flow-console]` for the realm sync of
  the core, and both realm setups of Flow name it (`decision_clients`). If
  the identity provider refuses the scope (`invalid_scope`) or leaves it out,
  the page says `FLOW-APPROVAL-NOT-SET-UP` (the installation is not set up; the
  person is sent to the administration), flow-api logs a warning, and nothing
  is sent. `flow-doctor realm` names the missing scope or assignment.
- flow-api accepts a token with `flow:approval.decide` on the three
  decisions only (`/approvals/{task}/decision`, `/tasks/{task}/decision`,
  `/tasks/{task}/form`); every other route answers 403
  `FLOW-APPROVAL-SCOPE-DECISION-ONLY`. Both MCP surfaces refuse such a
  token outright (403, `FLOW-APPROVAL-SCOPE-DECISION-ONLY`).
- flow-api checks the client of every decision itself (FLO-30-A6): it
  accepts the decision clients of `FLOW_DECISION_CLIENTS` (comma separated,
  default `flow-console`; the add-on and the standalone edition fix it to
  `flow-console`, the dev stack to `flow-dev-cli`) and, on
  `/tasks/{task}/decision` and `/tasks/{task}/form`, the module clients the
  relay contract names for these routes (Studio's gateway). Any other
  client gets 403 `FLOW-APPROVAL-CLIENT-REFUSED`, with or without the
  scope; the run waits on. The setting takes Flow clients only and not
  `flow` or `flow-engine`; another value stops the start of flow-api.
- A decision may carry a comment (FLO-09-A1): the field "Kommentar (Pflicht
  bei Ablehnung)" of the approval page, at most 1,000 characters, line breaks
  kept. The console asks for a reason before it sends a rejection; flow-api
  keeps the comment optional for every outcome, because Studio apps decide
  through `/tasks/{task}/decision` with outcome and parameter hash only and
  must still be able to reject. flow-api and flow-control refuse a comment
  that is no text, longer than 1,000 characters or holds control characters
  other than line break and tab (400 `FLOW-API-INVALID-REQUEST`). The
  comment is kept with the vote, in
  the data class of the run: the run view lists the decisions of the run
  ("Entscheidungen": who, how, when, as whose deputy) and shows the comment
  to whoever sees the run's payload, to everyone else "Kommentar
  zurückgehalten". It is erased with the run's payload, is part of the
  person's own data export, and is never part of the run's output, so no
  later step hands it to a model. The audit chain names its SHA-256 only
  (`comment_sha256` of `approval.decided`); the platform audit row carries
  no detail, as for every action.
- An approval whose escalation stage added a person (`add`) appears in that
  person's list as "Eskaliert: Freigabe im Ablauf „<Ablauf>“" with the due
  date the task was given (FLO-09-A4); the approval page shows "Eskaliert"
  and "Ursprünglich fällig". `GET /api/v1/approvals/{task}` answers
  `escalated` for the caller. The original assignees see the task as before.
- The editor shows a preview of a built-in form (FLO-10-A1): "Vorschau" at a
  form trigger, and beside the settings of a step with a form. It is drawn
  by the same component as the form page from the same fields, can be
  switched to 320 px ("Schmal (320 px)") and checks like the page; nothing
  is sent from it.
- A form is a `form@1` trigger. `GET /api/v1/forms` lists the forms the
  person may start; `POST /api/v1/forms/{name}/submissions` with
  `{"input": {...}}` checks every field and answers 422 `FLOW-FORM-INVALID`
  with `errors: [{field, rule, min?, max?}]` before any run starts. A form not
  shared with the person and one that does not exist get the same 403. The
  run starts with the person as `started_by` and trigger `form`; the
  `Idempotency-Key` of the page makes a double click one run.
- A send that is refused keeps the entries on the page and says why (#268):
  the text, next step and code of flow-api's error, or that Flow is not
  reachable. "Diese Seite gibt es nicht, oder Sie dürfen sie nicht sehen."
  stands for 403 and 404 only. When the session ended (401, or a sign-in in
  another tab), "Erneut anmelden" leads to the sign-in and back to the form:
  the entries and the `Idempotency-Key` wait in the session storage of the tab,
  bound to the account, and are removed as soon as the form is open again.
  Secret entries are never stored. Nothing is sent by itself; the key makes the
  second send start at most one run.
- A field whose property in the `input_schema` carries `writeOnly: true` is
  "geheim" (FLO-53-A6): `GET /api/v1/forms` lists it with `"secret": true`,
  the page masks it while it is filled in (`type="password"`, no autofill),
  and the run works with the value, but flow-api never shows it again: in the
  run view (input, output, outputs and errors of the steps), in the journal
  and audit rows of `/runs/{id}/logs` and in `/audit`, every text that holds
  it shows `[geheim]` instead, however a step passed it on. A value shorter
  than 4 characters is replaced only where it is the whole text. The value is
  redacted before the payload view shapes the run, so not even its hash is
  shown.
