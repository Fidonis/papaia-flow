#!/usr/bin/env bash
# Run the spike (c) measurements inside python:3.12-slim for a given platform.
# Wheels only (--only-binary): a missing wheel for the platform fails the run,
# which is the wheel-availability check of step (7).
#
# Usage: spikes/c-cel/linux-run.sh linux/arm64|linux/amd64
set -euo pipefail

platform="${1:?platform, e.g. linux/arm64}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
raw="$(cd "$here/../.." && pwd)/docs/m0/raw/c"
mkdir -p "$raw"
# out/ is git-ignored (spikes/**/out/).
mkdir -p "$here/out"
req="$here/out/requirements.txt"
(cd "$here" && uv export --frozen --group unverified --group dev --no-hashes \
  --no-emit-project --no-header --no-annotate > "$req")

docker run --rm --platform "$platform" --name "flow-spike-c-${platform//\//-}" \
  -v "$here:/spike:ro" -v "$raw:/raw" -v "$req:/req.txt:ro" \
  python:3.12-slim bash -euo pipefail -c '
    pip install --quiet --no-cache-dir --only-binary=:all: -r /req.txt 2>&1 | tail -3
    pip list --format=freeze | grep -iE "^(cel|common-expression|google-re2|pyyaml)" | tee /raw/wheels-$(uname -m).txt
    cp -r /spike /work && cd /work
    python run_subset.py --out /raw | tail -40
    python run_paths.py --out /tmp | head -3
    python -c "import json;print(json.load(open(\"/tmp/paths.json\"))[\"cel-expr-python\"][\"r1_x1_matched\"])" > /raw/paths-matched-$(uname -m).txt
    python run_timing.py --repeat 30 --out /raw > /dev/null
    python bench_validate.py --out /raw
    python -m pytest -q -p no:cacheprovider tests 2>&1 | tail -3 | tee /raw/pytest-$(uname -m).txt
  '
