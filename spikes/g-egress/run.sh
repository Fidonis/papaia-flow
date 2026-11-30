#!/usr/bin/env bash
# Spike (g): reproduce every measurement of docs/m0/MP-g.md.
# Usage: spikes/g-egress/run.sh   (writes docs/m0/raw/g/*)
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
raw="$here/../../docs/m0/raw/g"
mkdir -p "$raw"
cd "$here"

base=(docker compose -p flow-spike-g -f docker-compose.yml)
iso=(docker compose -p flow-spike-g -f docker-compose.yml -f docker-compose.isolated.yml)

probe() { # label [extra]
  local label="$1"; shift
  for p in alpha beta; do
    "${base[@]}" exec -T "provider-$p" python probe.py "$p" --label "$label" "$@" || true
  done
}
doctor() { local rc=0; uv run --locked python src/doctor.py "$@" || rc=$?; echo "exit=$rc"; }

{
  echo "# environment"
  docker version --format 'docker server {{.Server.Version}} {{.Server.Os}}/{{.Server.Arch}}'
  docker info --format 'kernel {{.KernelVersion}} os {{.OperatingSystem}}'
  date -u +%FT%TZ
} > "$raw/environment.txt"

uv run --locked python src/gen_targets.py manifests "$raw/egress-config.json" \
  > /dev/null 2> "$raw/gen-targets-rejected.txt"

# --- scenario A: provider networks `internal: true` only ------------------
"${base[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
"${base[@]}" up -d --build --wait >/dev/null
sleep 3
probe baseline-internal > "$raw/probes-a-baseline.jsonl"
doctor > "$raw/doctor-a-baseline.txt"
"${base[@]}" down >/dev/null

# --- scenario B: internal + gateway mode isolated --------------------------
"${iso[@]}" up -d --wait >/dev/null
sleep 3
probe isolated-initial > "$raw/probes-b-initial.jsonl"
doctor > "$raw/doctor-b-initial.txt"

"${iso[@]}" restart >/dev/null
sleep 5
probe isolated-after-compose-restart > "$raw/probes-b-after-restart.jsonl"

"${iso[@]}" down >/dev/null
"${iso[@]}" up -d --wait >/dev/null
sleep 3
probe isolated-after-down-up > "$raw/probes-b-after-down-up.jsonl"

"${iso[@]}" stop flow-egress >/dev/null
probe isolated-egress-stopped --egress-stopped > "$raw/probes-b-egress-stopped.jsonl"
doctor > "$raw/doctor-b-egress-stopped.txt"
"${iso[@]}" start flow-egress >/dev/null
sleep 2

# --- misconfiguration: external provider gamma also attached to `outside` ---
"${iso[@]}" --profile misconfig up -d --wait >/dev/null
sleep 2
{
  echo "\$ doctor"; doctor
  echo "\$ doctor --activate gamma"; doctor --activate gamma
  echo "\$ doctor --activate alpha"; doctor --activate alpha
} > "$raw/doctor-c-misconfig.txt" 2>&1
"${iso[@]}" --profile misconfig exec -T provider-gamma python probe.py gamma --label misconfig-gamma \
  > "$raw/probes-c-gamma.jsonl" || true

"${iso[@]}" logs --no-color flow-egress > "$raw/flow-egress.log" 2>&1
"${iso[@]}" --profile misconfig down -v --remove-orphans >/dev/null

for f in "$raw"/probes-*.jsonl; do
  printf '%s: ' "$(basename "$f")"; grep '"summary"' "$f" | tr '\n' ' '; echo
done
