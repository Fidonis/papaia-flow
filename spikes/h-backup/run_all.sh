#!/usr/bin/env bash
# Spike (h): the full freeze and crash series. Raw results: docs/m0/raw/h/*.json
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
run() { uv run --locked python run_freeze.py "$@" > /dev/null; echo "done: $*"; }
for s in 30 120 600; do
  run pause --seconds "$s" --action-seconds 2
  run pause --seconds "$s" --action-seconds 0
done
run pause --seconds 240 --action-seconds 2
run pause --seconds 360 --action-seconds 2
for _ in 1 2 3; do run crash --seconds 5 --action-seconds 2; done
# Backlog after a long pause exceeds the drain window at 3 events/s; repeat at 1/s.
run pause --seconds 600 --action-seconds 2 --rate 1 --drain 900
run pause --seconds 60 --action-seconds 2
