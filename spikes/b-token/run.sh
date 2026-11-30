#!/usr/bin/env bash
# Spike (b): start the throw-away stack and the stand-in processes, then run
# a measurement module. Usage:
#   ./run.sh up                       # compose up, realm setup
#   ./run.sh procs                    # reset run data; start control, two workers, two targets
#                                     # (SPIKE_B_SECTION_RULE=strict|lenient, SPIKE_B_OUT=dir)
#   ./run.sh harness [args]           # R5-like runs in both cuts + canary
#   ./run.sh negative                 # T-27, T-04, T-29, T-74, RR2, DB rights
#   ./run.sh stop                     # stop processes
#   ./run.sh down                     # stop processes and remove the stack
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
export PYTHONPATH=.
out="${SPIKE_B_OUT:-out}"

if [[ ! -f .env ]]; then
  {
    echo "SPIKE_B_DB_PASSWORD=$(openssl rand -hex 16)"
    echo "SPIKE_B_KC_ADMIN_PASSWORD=$(openssl rand -hex 16)"
    echo "SPIKE_B_API_SECRET=$(openssl rand -hex 16)"
  } > .env
  chmod 600 .env
fi

stop_procs() {
  if [[ -f "$out/pids" ]]; then
    while read -r pid; do kill "$pid" 2>/dev/null || true; done < "$out/pids"
    : > "$out/pids"
  fi
  # uv forwards signals unreliably to its child; make sure no stand-in survives.
  pkill -f 'spike_b[.](worker|target|control)' || true
  sleep 1
}

case "${1:-}" in
  up)
    docker compose -p flow-spike-b --env-file .env up -d --wait
    uv run --locked python -m spike_b.setup_realm
    ;;
  procs)
    mkdir -p "$out"
    stop_procs
    # Fresh run data for every measurement (the control recreates the schema).
    docker compose -p flow-spike-b exec -T db psql -U flow_owner -d flow -qc \
      "DROP TABLE IF EXISTS runs, steps, section_tokens, security_events"
    uv run --locked uvicorn spike_b.control:app --host 127.0.0.1 --port 56210 \
      --log-level warning --no-access-log > "$out/control.stdout" 2>&1 & echo $! >> "$out/pids"
    sleep 3
    uv run --locked python -m spike_b.target target-a 56221 > "$out/target-a.stdout" 2>&1 & echo $! >> "$out/pids"
    uv run --locked python -m spike_b.target target-b 56222 > "$out/target-b.stdout" 2>&1 & echo $! >> "$out/pids"
    uv run --locked python -m spike_b.worker w1 exec > "$out/worker-w1.stdout" 2>&1 & echo $! >> "$out/pids"
    uv run --locked python -m spike_b.worker w2 exec > "$out/worker-w2.stdout" 2>&1 & echo $! >> "$out/pids"
    sleep 3
    ;;
  harness) shift; uv run --locked python -m spike_b.harness "$@" ;;
  negative) shift; uv run --locked python -m spike_b.negative "$@" ;;
  stop) stop_procs ;;
  down) stop_procs; docker compose -p flow-spike-b --env-file .env down -v ;;
  *) echo "usage: $0 up|procs|harness|negative|stop|down"; exit 2 ;;
esac
