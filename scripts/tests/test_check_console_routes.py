"""FLO-01: the browser tests and their stand-ins use the routes flow-api has."""

from __future__ import annotations

from pathlib import Path

import check_console_routes as ccr

ROOT = Path(__file__).resolve().parents[2]


def test_every_path_of_the_browser_tests_is_a_route_of_flow_api() -> None:
    assert ccr.check(ROOT) == []


def test_the_product_routes_come_from_flow_api_and_the_console() -> None:
    routes = ccr.product_routes()
    assert "/api/v1/me/tasks/summary" in routes
    assert "/api/v1/runs/{run_id}" in routes
    assert "/api/v1/openapi.json" in routes
    assert {"/auth/session", "/auth/logout", "/auth/delegation/callback"} <= set(routes)
    # The console's catch-all is no route a test may rely on.
    assert not [r for r in routes if r.endswith(":path}")]
    assert "/api/v1/me" not in routes


def test_the_stand_ins_route_tables_are_read() -> None:
    served = set(ccr.stand_in_paths(ROOT / ccr.CONSOLE))
    assert ("e2e/server.py", "/api/v1/me/tasks/summary") in served
    assert ("e2e/server.py", "/api/v1/runs/{run_id}") in served
    assert ("e2e/design_serve.py", "/api/v1/me/tasks/summary") in served
    assert not [path for _, path in served if path == "/api/v1/me"]


def test_an_invented_path_in_a_spec_is_named_with_its_file(tmp_path: Path) -> None:
    spec = tmp_path / "e2e" / "probe.spec.ts"
    spec.parent.mkdir()
    spec.write_text(
        "const ok = await page.request.get('/api/v1/me/tasks/summary');\n"
        'const bad = await page.request.get(CONSOLE + "/api/v1/me/whoami");\n'
        "const run = await page.request.get(`/api/v1/runs/${run}?limit=5`);\n"
        'const session = await page.request.get("/auth/session");\n',
        encoding="utf-8",
    )
    requested = list(ccr.spec_paths(tmp_path))
    assert requested == [
        ("e2e/probe.spec.ts", "/api/v1/me/tasks/summary"),
        ("e2e/probe.spec.ts", "/api/v1/me/whoami"),
        ("e2e/probe.spec.ts", "/api/v1/runs/x"),
        ("e2e/probe.spec.ts", "/auth/session"),
    ]
    assert ccr.unknown(requested, ccr.product_routes()) == [
        "e2e/probe.spec.ts: /api/v1/me/whoami is no route of flow-api"
    ]


def test_a_stand_in_route_without_a_product_route_is_named() -> None:
    requested = [
        ("e2e/server.py", "/api/v1/me"),
        ("e2e/server.py", "/api/v1/workflows/{name}/draft"),
        ("e2e/server.py", "/api/v1/test/archive"),
    ]
    assert ccr.unknown(requested, ccr.product_routes()) == [
        "e2e/server.py: /api/v1/me is no route of flow-api"
    ]


def test_every_stand_in_only_route_has_a_reason_and_no_product_route() -> None:
    routes = ccr.product_routes()
    for path, reason in ccr.STAND_IN_ONLY.items():
        assert reason.strip(), path
        assert ccr.unknown([("e2e/server.py", path)], routes) == []
        assert not [r for r in routes if ccr._pattern(r).fullmatch(path)], path
