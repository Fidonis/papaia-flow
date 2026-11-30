#!/usr/bin/env bash
# End-to-end demo of M1 against the running dev stack (docs/m1/demo.md):
# sign in, validate, plan and activate the file-receipt workflow, drop a PDF
# into the dev file share, wait for the run and show it. Needs `make dev-flow-up`.
set -euo pipefail
# shellcheck source=deploy/compose/dev/demo/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

sign_in
before="$(last_run file-receipt)"
deploy "$here/file-receipt.yaml"

name="invoice-$(date +%Y%m%d-%H%M%S).pdf"
step "drop incoming/$name into the dev file share"
"${compose[@]}" exec -T provider-files sh -c \
    "mkdir -p /data/incoming && printf '%%PDF-1.4 demo\n' > /data/incoming/$name"

step "wait for the run"
run_id="$(wait_run file-receipt "$before" 120)"
echo "run: $run_id"
id="${run_id%% *}"

step "flow run list --workflow file-receipt"
"${flow[@]}" run list --workflow file-receipt

step "flow run get $id"
"${flow[@]}" run get "$id"

step "receipt"
"${compose[@]}" exec -T provider-files cat "/data/processed/incoming/$name.receipt.txt"
echo
[[ "$run_id" == *" succeeded" ]]
