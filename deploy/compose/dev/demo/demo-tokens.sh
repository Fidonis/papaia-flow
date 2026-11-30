#!/usr/bin/env bash
# Per-step tokens and the context assertion in the dev stack (ADR 0056): one
# run as 'caller' (token exchange of the person's token) and one as 'service'
# (client credentials of the service identity). The sql stand-in enforces the
# assertion and records its claims. Needs `make dev-flow-up` and `make dev-idp`.
set -euo pipefail
# shellcheck source=deploy/compose/dev/demo/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

sign_in
status=0
for mode in caller service; do
    deploy "$here/tokens-$mode.yaml"
    step "flow run start tokens-$mode"
    run_id="$("${flow[@]}" run start "tokens-$mode" --idempotency-key "tokens-$(date +%s)-$RANDOM" \
        | python3 -c 'import json,sys; print(json.load(sys.stdin)["run_id"])')"
    for _ in $(seq 1 30); do
        state="$("${flow[@]}" run get "$run_id" | python3 -c 'import json,sys; print(json.load(sys.stdin)["state"])')"
        [[ "$state" == succeeded || "$state" == failed || "$state" == needs_reauth ]] && break
        sleep 2
    done
    echo "run $run_id: $state"
    [[ "$state" == succeeded ]] || status=1
done

step "context assertions verified by the sql stand-in (no token is recorded)"
"${compose[@]}" exec -T provider-sql sh -c 'cat /data/calls/*.json' | python3 -c '
import json, sys
text = sys.stdin.read().replace("}{", "}\n{")
for line in text.splitlines():
    record = json.loads(line)
    if record["key"].startswith("tokens-") and "context" in record:
        c = record["context"]
        print(record["key"].split("-")[1], c["aud"], c["act"]["sub"], c["ty_scope"], "lifetime", c["exp"] - c["iat"], "s")
'
exit "$status"
