#!/usr/bin/env bash
# Evidence of the 14-day continuous operation of R3 and A5
# (docs/m1/continuous-operation.md). Runs on the reference VM in the
# repository checkout, against the stack of deploy/compose/dev.
#
#   continuous.sh start     record the start, versions and host facts
#   continuous.sh feed      drop one PDF per FEED_INTERVAL_S into a5-feed/ and
#                           write it to the ledger (runs until stopped)
#   continuous.sh collect   write a snapshot of the counts and the verdict
#
# Everything goes to EVIDENCE_DIR (default ./evidence), never into Flow.
# Run states come from the API (the tables of the execution layer stay
# private, AR-03); event ids from the provider tables.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
dev="$root/deploy/compose/dev"
compose=(docker compose -p papaia-flow-dev -f "$dev/docker-compose.yml" --env-file "$dev/.env" --profile flow)
evidence="${EVIDENCE_DIR:-$root/evidence}"
interval="${FEED_INTERVAL_S:-60}"
grace_min="${GRACE_MIN:-15}"   # due times and files younger than this are not judged yet
review_max="${REVIEW_MAX:-0}"  # bound for needs_review (B-05); 0 unless the client sets one

config="${FLOW_CONFIG_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/papaia-flow}"
export FLOW_API_URL="${FLOW_API_URL:-https://localhost:58443}"
export FLOW_API_CA="$config/dev-api-ca.pem"
flow=(uv run --locked --project "$root" flow)

sign_in() {
    mkdir -p "$config"
    # flow-api since M2 (ADR 0044); flow-control before.
    "${compose[@]}" exec -T flow-api cat /run/flow/api-ca.pem > "$FLOW_API_CA" 2>/dev/null \
        || "${compose[@]}" exec -T flow-control cat /run/flow/api-ca.pem > "$FLOW_API_CA"
    FLOW_PASSWORD="${FLOW_PASSWORD:-$(sed -n 's/^FLOW_DEV_USER_PASSWORD=//p' "$dev/.env")}" \
        "${flow[@]}" login --user "${FLOW_EVIDENCE_USER:-adam.admin}" > /dev/null
}

# "<run id> TAB <state>" of every run of a workflow, newest first, over all pages.
runs_of() { # workflow
    local before="" page
    while true; do
        page="$("${flow[@]}" run list --workflow "$1" --limit 500 ${before:+--before "$before"} \
            | python3 -c 'import json,sys
for r in json.load(sys.stdin)["runs"]:
    print(r["run_id"], r["state"], sep="\t")')"
        [[ -n "$page" ]] || break
        printf '%s\n' "$page"
        before="$(printf '%s\n' "$page" | tail -n 1 | cut -f1)"
    done
}

sql() {
    "${compose[@]}" exec -T flow-db psql -U flow_owner -d flow -At -F $'\t' -v ON_ERROR_STOP=1 -c "$1"
}

start() {
    mkdir -p "$evidence"
    [[ -f "$evidence/start.txt" ]] && { echo "already started: $(cat "$evidence/start.txt")" >&2; exit 1; }
    date -u +%Y-%m-%dT%H:%M:%SZ > "$evidence/start.txt"
    {
        echo "commit: $(git -C "$root" rev-parse HEAD)"
        echo "kernel: $(uname -srm)"
        grep -E '^(PRETTY_NAME)=' /etc/os-release 2>/dev/null || true
        echo "cpus: $(nproc 2>/dev/null || sysctl -n hw.ncpu)"
        free -b 2>/dev/null | awk '/^Mem:/ {print "memory_bytes: " $2}' || true
        echo "docker: $(docker version --format '{{.Server.Version}}')"
        echo "compose: $(docker compose version --short)"
        "${compose[@]}" ps -q | xargs docker inspect --format '{{.Name}} {{.Config.Image}} {{.Image}}'
    } > "$evidence/versions.txt"
    : > "$evidence/a5-ledger.tsv"
    echo "started $(cat "$evidence/start.txt"); evidence in $evidence"
}

feed() {
    [[ -f "$evidence/start.txt" ]] || { echo "run start first" >&2; exit 1; }
    while true; do
        name="f-$(date -u +%Y%m%dT%H%M%SZ)-$RANDOM.pdf"
        if "${compose[@]}" exec -T provider-files sh -c \
            "mkdir -p /data/a5-feed && printf '%%PDF-1.4 a5\n' > /data/a5-feed/.$name && mv /data/a5-feed/.$name /data/a5-feed/$name"; then
            printf '%s\ta5-feed/%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$name" >> "$evidence/a5-ledger.tsv"
        else
            printf '%s\tFEED-FAILED\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$evidence/a5-ledger.tsv"
        fi
        sleep "$interval"
    done
}

collect() {
    [[ -f "$evidence/start.txt" ]] || { echo "run start first" >&2; exit 1; }
    local since snap
    since="$(cat "$evidence/start.txt")"
    snap="$evidence/$(date -u +%Y%m%dT%H%M%SZ)"
    mkdir -p "$snap"

    # Host and daemon restarts: boot time and container start times.
    { uptime -s 2>/dev/null || true; echo "boot_id: $(cat /proc/sys/kernel/random/boot_id 2>/dev/null || echo n/a)"; } > "$snap/host.txt"
    docker info --format 'daemon_started_containers={{.ContainersRunning}} docker={{.ServerVersion}}' >> "$snap/host.txt"
    "${compose[@]}" ps -q | xargs docker inspect \
        --format '{{.Name}}	started={{.State.StartedAt}}	restarts={{.RestartCount}}	health={{if .State.Health}}{{.State.Health.Status}}{{else}}-{{end}}' \
        > "$snap/containers.tsv"

    # Run states from the API.
    sign_in
    runs_of r3-continuous > "$snap/r3-runs.tsv"
    runs_of a5-continuous > "$snap/a5-runs-state.tsv"
    cat "$snap/r3-runs.tsv" "$snap/a5-runs-state.tsv" | cut -f2 | sort | uniq -c > "$snap/runs-by-state.txt"

    # R3: every due minute from start to now - grace needs one event and one
    # succeeded run.
    sql "WITH due AS (
           SELECT 'r3-continuous.every-minute/' || to_char(t AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') AS id
           FROM generate_series(date_trunc('minute', '$since'::timestamptz) + interval '1 minute',
                                date_trunc('minute', now() - interval '$grace_min minutes'),
                                interval '1 minute') AS t)
         SELECT d.id, coalesce(e.run_id::text, '-') FROM due d
         LEFT JOIN flow_providers.events e ON e.event_id = d.id AND NOT e.dropped
         ORDER BY 1" > "$snap/r3-due.tsv"
    awk -F'\t' 'NR == FNR {state[$1] = $2; next}
                 state[$2] != "succeeded" {print $1 "\t" ($2 == "-" ? "no event" : state[$2])}' \
        "$snap/r3-runs.tsv" "$snap/r3-due.tsv" > "$snap/r3-missing.tsv"
    sql "SELECT event_id, count(*) FROM flow_providers.events
         WHERE event_id LIKE 'r3-continuous.%' AND NOT dropped
         GROUP BY 1 HAVING count(*) > 1" > "$snap/r3-duplicate-events.tsv"

    # A5: every ledger file older than the grace needs one succeeded run.
    # The envelope may be stored as a JSON document or as a JSON string that
    # holds the document (stacks before the fix of the double encoding).
    sql "WITH e AS (
           SELECT CASE WHEN jsonb_typeof(envelope) = 'string' THEN (envelope #>> '{}')::jsonb
                       ELSE envelope END AS env, run_id
           FROM flow_providers.events WHERE NOT dropped)
         SELECT env->'data'->>'path', coalesce(run_id::text, '-') FROM e
         WHERE env->'data'->>'path' LIKE 'a5-feed/%'" > "$snap/a5-events.tsv"
    awk -F'\t' 'NR == FNR {state[$1] = $2; next} {print $1 "\t" state[$2]}' \
        "$snap/a5-runs-state.tsv" "$snap/a5-events.tsv" | sort > "$snap/a5-runs.tsv"
    local cutoff
    cutoff="$(date -u -d "-$grace_min min" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -v-"$grace_min"M +%Y-%m-%dT%H:%M:%SZ)"
    awk -F'\t' -v c="$cutoff" '$2 != "FEED-FAILED" && $1 <= c {print $2}' "$evidence/a5-ledger.tsv" | sort > "$snap/a5-expected.txt"
    awk -F'\t' '$2 == "succeeded" {print $1}' "$snap/a5-runs.tsv" | sort | uniq > "$snap/a5-succeeded.txt"
    comm -23 "$snap/a5-expected.txt" "$snap/a5-succeeded.txt" > "$snap/a5-missing.txt"
    awk -F'\t' '{print $1}' "$snap/a5-runs.tsv" | sort | uniq -d > "$snap/a5-duplicate-runs.txt"
    "${compose[@]}" exec -T provider-files sh -c 'ls /data/a5-feed 2>/dev/null | wc -l; find /data/a5-done -type f 2>/dev/null | wc -l' \
        > "$snap/a5-share.txt"

    # Calls per key at the sql stand-in (repeats of a safe read are allowed).
    "${compose[@]}" exec -T provider-sql sh -c \
        'cat /data/calls/*.json 2>/dev/null | grep -o "\"calls\": [0-9]*" | sort | uniq -c' \
        > "$snap/sql-standin.txt"
    awk -F'\t' '$2 == "needs_review"' "$snap/r3-runs.tsv" "$snap/a5-runs-state.tsv" > "$snap/needs-review.tsv"

    local r3_missing r3_dup a5_missing a5_dup review verdict=PASS
    r3_missing="$(wc -l < "$snap/r3-missing.tsv" | tr -d ' ')"
    r3_dup="$(wc -l < "$snap/r3-duplicate-events.tsv" | tr -d ' ')"
    a5_missing="$(wc -l < "$snap/a5-missing.txt" | tr -d ' ')"
    a5_dup="$(wc -l < "$snap/a5-duplicate-runs.txt" | tr -d ' ')"
    review="$(wc -l < "$snap/needs-review.tsv" | tr -d ' ')"
    (( r3_missing == 0 && a5_missing == 0 )) || verdict=FAIL
    (( r3_dup == 0 && a5_dup == 0 )) || verdict=FAIL
    (( review <= review_max )) || verdict=FAIL
    {
        echo "since: $since"
        echo "snapshot: $(basename "$snap")"
        echo "r3_lost_runs: $r3_missing"
        echo "r3_duplicate_events: $r3_dup"
        echo "a5_lost_runs: $a5_missing"
        echo "a5_duplicate_runs: $a5_dup"
        echo "a5_files_expected: $(wc -l < "$snap/a5-expected.txt" | tr -d ' ')"
        echo "needs_review: $review (bound $review_max)"
        echo "verdict: $verdict"
    } | tee "$snap/summary.txt"
}

case "${1:-}" in
    start) start ;;
    feed) feed ;;
    collect) collect ;;
    *) echo "usage: $0 start|feed|collect" >&2; exit 2 ;;
esac
