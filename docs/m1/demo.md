# M1 demo: file intake end to end

Signs in against the dev realm, validates, plans and activates a workflow,
drops a PDF into the dev file share and shows the run it started. Decisions:
ADR 0039 (API), ADR 0044 (separate `flow-api` process since M2) and ADR 0040 (dev exposure, sign-in, binding).

## Prerequisites

```sh
make dev-flow-up         # PostgreSQL, Keycloak and the Flow services
```

| What | Address |
|---|---|
| REST API | `https://localhost:58443/api/v1` (OpenAPI: `/api/v1/openapi.json`) |
| Keycloak (dev realm `flow-dev`) | `http://localhost:58080/realms/flow-dev/account` |
| Synthetic users | `ulla.user`, `anna.author`, `rita.reviewer`, `otto.operator`, `aude.auditor`, `adam.admin`; password `FLOW_DEV_USER_PASSWORD` in `deploy/compose/dev/.env` |

## One command

```sh
make dev-demo
```

The script is `deploy/compose/dev/demo/demo.sh`; `FLOW_DEMO_USER` chooses
the user (default `adam.admin`, who holds every `flow-*` role).

## Step by step

```sh
export FLOW_API_URL=https://localhost:58443
export FLOW_API_CA=~/.config/papaia-flow/dev-api-ca.pem
export FLOW_ENVIRONMENT=deploy/compose/dev/flow/environment.json
C="docker compose -p papaia-flow-dev -f deploy/compose/dev/docker-compose.yml --profile flow"

# public trust bundle of the API (service CA and root)
$C exec -T flow-api cat /run/flow/api-ca.pem > "$FLOW_API_CA"

# sign in (password grant of the dev client flow-dev-cli; prompts if FLOW_PASSWORD is unset)
uv run --locked flow login --user adam.admin

W=deploy/compose/dev/demo/file-receipt.yaml
uv run --locked flow workflow validate $W
uv run --locked flow workflow plan $W
uv run --locked flow release submit $W      # since M2: level H, slots reviewer and data_owner
#   approve as rita.reviewer (--slot reviewer) and dora.dataowner (--slot data_owner)
uv run --locked flow workflow apply $W      # binds subscription file-receipt.new-pdf

$C exec -T provider-files sh -c 'printf "%%PDF-1.4\n" > /data/incoming/invoice-0001.pdf'

uv run --locked flow run list --workflow file-receipt
uv run --locked flow run get <run_id>
uv run --locked flow run logs <run_id>
$C exec -T provider-files cat /data/processed/incoming/invoice-0001.pdf.receipt.txt

uv run --locked flow logout
```

## What happens

1. `flow-poller` claims the due poll of `file-receipt.new-pdf` at
   `flow-control`, asks `provider-files` for new files in `incoming/` and
   hands the events back; `flow-control` accepts them (deduplication by
   source and id).
2. The consumer starts one run per event on the active deployment.
3. `flow-worker` claims the step `receipt`, calls `files/write_file@1` over
   mTLS with a signed delivery and reports the result.
4. The run ends `succeeded`; the receipt lies under `processed/`.

## Recorded run (2026-11-16)

`make dev-demo` against the dev stack: run 3 `succeeded` 17 s after the
start of the script, step `receipt` with one attempt, receipt of 130 bytes.

An earlier version of the workflow referenced `${trigger.time}`, which the
`files` trigger does not supply; the run failed with an expression error
(`NOT_FOUND: Key not found in map : "time"`). Validation and plan accepted the
reference. Validate and plan now report it before activation
(`FLOW-TRIGGER-FIELD-UNKNOWN` with line and column, ADR 0041).

## Reference workflows A5 and R3

`make dev-demo-a5` activates `deploy/compose/dev/demo/a5-file-intake.yaml`,
drops a PDF into `a5-inbox/` and waits for the run: `files/move_file@1` moves
it to `a5-processed/`. `make dev-demo-r3` activates
`deploy/compose/dev/demo/r3-ticket-digest.yaml` (every minute) and waits for
the next due time: `provider-schedule` delivers it to `flow-ingress`, the
worker calls the `sql` stand-in (`provider-sql`), then the `llm` and
`notify` stand-ins of the worker (ADR 0041).

Recorded on 2026-11-16: A5 run 5 `succeeded`, step `guard/move` with one
attempt, the file under `a5-processed/`. R3 due time 12:02 UTC `succeeded`
with all three steps; the two due times before it failed with
`env.default_model` not found, which led to the fix that hands the
environment values to the interpreter. The R3 demo workflow keeps firing
every minute in the dev stack until it is retired.
