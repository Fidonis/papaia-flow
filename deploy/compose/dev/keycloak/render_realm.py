"""Render the development realm from the template and .env (make dev-env).

Secrets are substituted here instead of by Keycloak at import time, as papaia
Core does (its import-time substitution proved unreliable).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE.parent / ".env"


def read_env(path: Path) -> dict[str, str]:
    values = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def render(template: str, env: dict[str, str]) -> str:
    def sub(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in env or env[key] in ("", "CHANGE_ME"):
            raise SystemExit(f"{key} is not set in {ENV_FILE}")
        return env[key]

    return re.sub(r"\$\{(FLOW_DEV_[A-Z_]+)\}", sub, template)


def main() -> int:
    env = read_env(ENV_FILE)
    template = (HERE / "flow-dev-realm.template.json").read_text(encoding="utf-8")
    out_dir = HERE / "import"
    out_dir.mkdir(exist_ok=True)
    (out_dir / "flow-dev-realm.json").write_text(render(template, env), encoding="utf-8")
    print(f"rendered {out_dir / 'flow-dev-realm.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
