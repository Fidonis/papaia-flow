# Shared part of the dev demos (sourced): paths, the API trust bundle and the
# sign-in. The token and the trust bundle are stored in
# ${FLOW_CONFIG_DIR:-~/.config/papaia-flow}, never in the repository.
# shellcheck shell=bash

here="$(cd "$(dirname "${BASH_SOURCE[1]}")" && pwd)"
dev="$(dirname "$here")"
compose=(docker compose -p papaia-flow-dev -f "$dev/docker-compose.yml" --env-file "$dev/.env" --profile flow)
flow=(uv run --locked flow)
user="${FLOW_DEMO_USER:-adam.admin}"
config="${FLOW_CONFIG_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/papaia-flow}"

export FLOW_API_URL="${FLOW_API_URL:-https://localhost:58443}"
export FLOW_API_CA="$config/dev-api-ca.pem"
export FLOW_ENVIRONMENT="$dev/flow/environment.json"

step() { printf '\n== %s\n' "$*"; }

sign_in() {
    step "trust bundle of the API -> $FLOW_API_CA"
    mkdir -p "$config"
    "${compose[@]}" exec -T flow-api cat /run/flow/api-ca.pem > "$FLOW_API_CA"
    step "flow login --user $user"
    if [[ -z "${FLOW_PASSWORD:-}" ]]; then
        FLOW_PASSWORD="$(sed -n 's/^FLOW_DEV_USER_PASSWORD=//p' "$dev/.env")"
    fi
    rm -rf "$config"/as-*  # approvers sign in again with fresh tokens
    FLOW_PASSWORD="$FLOW_PASSWORD" "${flow[@]}" login --user "$user"
}

# Persons of the dev realm (person_id = Keycloak user id, fixed in
# generate_template.py): the administrator submits, Rita approves as
# reviewer, Dora as data owner.
admin_person="b30c1c4e-6af9-5c2f-87af-7672ef1f47b9"
declare -A approvers=([reviewer]=rita.reviewer [data_owner]=dora.dataowner)
declare -A approver_person=(
    [rita.reviewer]=07393cc6-377c-582d-8ba3-a71e67a79901
    [dora.dataowner]=f76c795a-f617-59c1-8bc9-8e833db2c1f9
)

# Folder /demo with two owners, a reviewer and the data owner designation
# (ADR 0042, 0048). Repeated runs find everything in place.
demo_access() {
    step "folder /demo, bindings and data owner"
    local quiet=(--lang en)
    "${flow[@]}" "${quiet[@]}" access folder /demo >/dev/null 2>&1 || true
    "${flow[@]}" "${quiet[@]}" access bind person "$admin_person" /demo owner >/dev/null 2>&1 || true
    "${flow[@]}" "${quiet[@]}" access bind person "${approver_person[dora.dataowner]}" /demo owner \
        >/dev/null 2>&1 || true
    # An owner is not a reviewer by that (ADR 0042): both approvers review.
    for who in rita.reviewer dora.dataowner; do
        "${flow[@]}" "${quiet[@]}" access bind person "${approver_person[$who]}" /demo reviewer \
            >/dev/null 2>&1 || true
    done
    "${flow[@]}" "${quiet[@]}" access designate data_owner "${approver_person[dora.dataowner]}" /demo \
        >/dev/null 2>&1 || true
    "${flow[@]}" access designations --folder /demo | python3 -c \
        'import json,sys; print("designations:", [(d["kind"], d["person"]) for d in json.load(sys.stdin)["designations"]])'
}

as_user() { # user command...
    local user="$1"
    shift
    local dir="$config/as-$user"
    if [[ ! -f "$dir/token.json" ]]; then
        FLOW_CONFIG_DIR="$dir" FLOW_PASSWORD="$FLOW_PASSWORD" "${flow[@]}" login --user "$user" >/dev/null
    fi
    FLOW_CONFIG_DIR="$dir" "${flow[@]}" "$@"
}

# Test-set run of the language-model steps of a release (ADR 0083): a
# worker answers it; approval waits for a passed run.
evaluate() { # release id
    step "flow release evaluate $1 (test set against the pinned route)"
    "${flow[@]}" release evaluate "$1" --idempotency-key "eval-$1-$(date +%s)" >/dev/null
    local state=queued
    for _ in $(seq 1 60); do
        state="$("${flow[@]}" release evaluation "$1" | python3 -c \
            'import json,sys; print(json.load(sys.stdin)["state"])')"
        [[ "$state" == passed || "$state" == failed ]] && break
        sleep 1
    done
    echo "test set: $state"
    [[ "$state" == passed ]]
}

deploy() { # definition
    step "flow workflow validate"
    "${flow[@]}" workflow validate "$1"
    step "flow workflow plan"
    "${flow[@]}" workflow plan "$1" | python3 -c \
        'import json,sys; d=json.load(sys.stdin); print("ok:", d["ok"]); print("capabilities:", d["capabilities"]); print("deployment:", d["deployment_digest"])'
    demo_access
    step "flow release submit (risk level and approvals, SE-13)"
    local release
    # A new key per demo run: the same text again is a new submission.
    if release="$("${flow[@]}" --lang en release submit "$1" \
        --idempotency-key "demo-$(date +%s)-$RANDOM" 2>&1)"; then
        local id slots
        id="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])' <<<"$release")"
        slots="$(python3 -c 'import json,sys; print(" ".join(json.load(sys.stdin)["slots"]))' <<<"$release")"
        python3 -c 'import json,sys; d=json.load(sys.stdin); print("release:", d["id"], "level:", d["risk_level"], "slots:", d["slots"], "reasons:", d["risk_reasons"])' <<<"$release"
        if [[ "$release" == *llm_step* ]]; then
            evaluate "$id"
        fi
        for slot in $slots; do
            step "flow release approve $id --slot $slot (as ${approvers[$slot]})"
            as_user "${approvers[$slot]}" release approve "$id" --slot "$slot" | python3 -c \
                'import json,sys; print("state:", json.load(sys.stdin)["state"])'
        done
    elif [[ "$release" == *FLOW-RELEASE-NOT-NEEDED* ]]; then
        echo "no approval needed (level G or a change outside the behaviour)"
    else
        echo "$release" >&2
        return 1
    fi
    step "flow workflow apply"
    "${flow[@]}" workflow apply "$1" | python3 -c \
        'import json,sys; d=json.load(sys.stdin); print("state:", d["state"]); print("release:", d.get("release"), "level:", d.get("risk_level")); print("subscriptions:", d["subscriptions"])'
}

# Highest run id of a workflow so far (0 without runs).
last_run() { # workflow
    "${flow[@]}" run list --workflow "$1" --limit 1 | python3 -c \
        'import json,sys; r=json.load(sys.stdin)["runs"]; print(r[0]["run_id"] if r else 0)'
}

# Prints "<run id> <finished> <state>" of the oldest run of a workflow after
# the given run id, or nothing. Runs are found by their metadata: payloads of
# trigger runs are not shown to anyone without a payload right (SE-17).
find_run() { # workflow after-run-id
    "${flow[@]}" run list --workflow "$1" | python3 -c \
        'import json,sys
after=int(sys.argv[1])
runs=[r for r in json.load(sys.stdin)["runs"] if r["run_id"] > after]
if runs:
    r=min(runs, key=lambda r: r["run_id"]); print(r["run_id"], r["finished"], r["state"])' "$2"
}

wait_run() { # workflow after-run-id seconds
    local found=""
    for _ in $(seq 1 $(( $3 / 2 ))); do
        found="$(find_run "$1" "$2")"
        if [[ "$found" == *" True "* ]]; then break; fi
        sleep 2
    done
    [[ -n "$found" ]] || { echo "no run of $1 after run $2 within $3 s" >&2; return 1; }
    echo "$found"
}
