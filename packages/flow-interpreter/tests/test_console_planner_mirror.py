"""The console's focus view mirrors what the planner repeats (ADR 0213).

"Wenn etwas schiefgeht" offers further attempts without a key only for the
kinds the planner treats as safe. The console keeps a copy of that set in
``apps/console/src/editor/inspector/rules.ts``; this test keeps both alike.
"""

from __future__ import annotations

import re
from pathlib import Path

from papaia_flow_interpreter.planner import SAFE

REPO = Path(__file__).resolve().parents[3]
RULES = REPO / "apps" / "console" / "src" / "editor" / "inspector" / "rules.ts"


def test_the_console_repeats_without_a_key_what_the_planner_repeats() -> None:
    source = RULES.read_text("utf-8")
    found = re.search(r"PLANNER_SAFE: ReadonlySet<string> = new Set\(\[([^\]]*)\]\)", source)
    assert found is not None, "PLANNER_SAFE not found in rules.ts"
    mirrored = set(re.findall(r'"([^"]+)"', found.group(1)))
    assert mirrored == set(SAFE)
