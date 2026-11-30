#!/usr/bin/env bash
# A 'caller' run in the dev stack (ADR 0055): the person's token goes to
# flow-control with the start, the step runs within the section, the token
# is deleted afterwards. Needs `make dev-flow-up`.
set -euo pipefail
# shellcheck source=deploy/compose/dev/demo/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

sign_in
deploy "$here/caller-note.yaml"

step "flow run start caller-note (as the signed-in person)"
run_id="$("${flow[@]}" run start caller-note --idempotency-key "caller-$(date +%s)-$RANDOM" \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["run_id"])')"
echo "run: $run_id"

step "wait for the run"
for _ in $(seq 1 30); do
    state="$("${flow[@]}" run get "$run_id" | python3 -c 'import json,sys; print(json.load(sys.stdin)["state"])')"
    [[ "$state" == succeeded || "$state" == failed || "$state" == needs_reauth ]] && break
    sleep 2
done
echo "state: $state"

step "subject tokens held by flow-control after the run (expected 0)"
sleep 3
"${compose[@]}" exec -T flow-db psql -U flow_owner -d flow -Atc \
    "SELECT count(*) FROM flow_broker.subject_tokens WHERE run_id = $run_id"
[[ "$state" == succeeded ]]
