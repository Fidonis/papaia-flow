#!/usr/bin/env bash
# Reference workflow R3 in the dev stack (docs/m1/demo.md) with stand-ins:
# schedule/cron fires every minute, sql/query is the recording sink of
# provider-sql, llm answers a fixed text, notify only logs.
# Needs `make dev-flow-up`.
set -euo pipefail
# shellcheck source=deploy/compose/dev/demo/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

sign_in
before="$(last_run r3-ticket-digest)"
deploy "$here/r3-ticket-digest.yaml"

step "wait for the next due time (up to 150 s)"
run_id="$(wait_run r3-ticket-digest "$before" 150)"
echo "run: $run_id"
"${flow[@]}" run get "${run_id%% *}"

step "records of the sql stand-in"
"${compose[@]}" exec -T provider-sql sh -c 'ls /data/calls | wc -l'
[[ "$run_id" == *" succeeded" ]]
