#!/usr/bin/env bash
# Smoke test of the standalone edition in a container (ADR 0109, FLO-48).
#
# Builds the wheel of the edition and installs it, without a network and
# without its dependencies, into a container of the Flow image as that image
# runs in a delivery: not root, read-only, no capabilities. In it
#   - the edition imports next to the core and carries its license file,
#   - every adapter the edition registers loads and names a port of the core,
#   - the core selects its adapters and its command line starts.
#
#   make standalone-smoke                 # builds papaia-flow:standalone-smoke
#   FLOW_IMAGE=papaia-flow:dev editions/standalone/tests/container-smoke.sh
set -euo pipefail

EDITION="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE="${FLOW_IMAGE:-papaia-flow:standalone-smoke}"
NAME="${FLOW_SMOKE_NAME:-papaia-flow-standalone-smoke}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

uv build --quiet --wheel --out-dir "$WORK/wheels" "$EDITION"
chmod 0755 "$WORK" "$WORK/wheels"
chmod 0644 "$WORK"/wheels/*.whl

cat >"$WORK/smoke.py" <<'PY'
from importlib.metadata import distribution, entry_points

import papaia_flow_standalone
from papaia_flow_services import adapters

assert papaia_flow_standalone.EDITION == "standalone"
dist = distribution("papaia-flow-standalone")
assert any(str(f).endswith("LICENSE") for f in dist.files or []), "no license file"

registered = entry_points(group=adapters.GROUP)
for entry in registered:
    port, _, kind = entry.name.partition(".")
    assert port in adapters.SETTINGS and kind, f"{entry.name}: no port of the core"
    assert callable(entry.load()), f"{entry.name}: no factory"
for port, kind in adapters.DEFAULTS.items():
    assert adapters.kind_of({}, port) == kind
print(f"standalone-smoke: edition {dist.version}, {len(registered)} adapter(s) registered")
PY
chmod 0644 "$WORK/smoke.py"

docker run --rm --name "$NAME" --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges:true --user 10001:10001 \
    --tmpfs /tmp:mode=1777 \
    -v "$WORK/wheels:/wheels:ro" -v "$WORK/smoke.py:/smoke.py:ro" \
    "$IMAGE" sh -euc '
        /usr/local/bin/python -m pip install --quiet --no-index --no-deps --no-cache-dir \
            --disable-pip-version-check --no-compile --target /tmp/edition /wheels/*.whl
        PYTHONPATH=/tmp/edition python /smoke.py
        PYTHONPATH=/tmp/edition flow --help >/dev/null
    '
echo "standalone-smoke: passed"
