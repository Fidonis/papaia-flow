#!/usr/bin/env bash
# Reference workflow A5 in the dev stack (docs/m1/demo.md): every new PDF in
# a5-inbox/ of the dev file share is moved to a5-processed/ by
# files/move_file. Needs `make dev-flow-up`.
set -euo pipefail
# shellcheck source=deploy/compose/dev/demo/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

sign_in
before="$(last_run a5-file-intake)"
deploy "$here/a5-file-intake.yaml"

name="scan-$(date +%Y%m%d-%H%M%S).pdf"
step "drop a5-inbox/$name into the dev file share"
"${compose[@]}" exec -T provider-files sh -c \
    "mkdir -p /data/a5-inbox && printf '%%PDF-1.4 a5\n' > /data/a5-inbox/$name"

step "wait for the run"
run_id="$(wait_run a5-file-intake "$before" 120)"
echo "run: $run_id"
"${flow[@]}" run get "${run_id%% *}"

step "share after the run"
"${compose[@]}" exec -T provider-files sh -c \
    "test ! -e /data/a5-inbox/$name && ls -l /data/a5-processed/a5-inbox/$name"
[[ "$run_id" == *" succeeded" ]]
