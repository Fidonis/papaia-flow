"""A changed capability halts its steps until it is approved (SE-11, SE-96 b,
T-40, AR-45; ADR 0066).

The unit tests need no database; the protocol tests need ``FLOW_TEST_DSN``
(``make test-db``).
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from engine_support import dsn, require_dsn, run  # noqa: F401
from interpreter_support import definition
from services_support import rig

from papaia_flow_contract.registry import Target
from papaia_flow_definition.mcp import effective_type, mcp_refused
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_providers import files
from papaia_flow_services.capability_approval import hashes, unapproved

WRITE_TYPE = "files/write_file@1"
MOVE_TYPE = "files/move_file@1"


def _changed(manifest: dict[str, Any], action: str, title: str) -> dict[str, Any]:
    """The manifest with another description of ``action`` (a capability change)."""
    out = copy.deepcopy(manifest)
    for entry in out["spec"]["actions"]:
        if entry["name"] == action:
            entry["title"] = {"en": title}
    return out


def _maintenance(manifest: dict[str, Any]) -> dict[str, Any]:
    """A new provider version with the same capabilities (F6 a)."""
    out = copy.deepcopy(manifest)
    out["metadata"]["version"] = "9.9.9"
    return out


def _target(
    approved: dict[str, Any] | None, current: dict[str, Any], *, trust_pending: bool = False
) -> Target:
    return Target(
        "files",
        "https://files",
        "direct",
        "operator",
        "proposed",
        approved_manifest=approved,
        manifest=current,
        trust_pending=trust_pending,
    )


# -- the rule ------------------------------------------------------------------------


def test_unchanged_capability_runs_while_another_one_is_pending() -> None:
    changed = _changed(files.MANIFEST, "write_file", "Write file, now also appends")
    target = _target(files.MANIFEST, changed)
    pinned = hashes(files.MANIFEST)
    assert unapproved(target, WRITE_TYPE, pinned[WRITE_TYPE])
    assert not unapproved(target, MOVE_TYPE, pinned[MOVE_TYPE])


def test_maintenance_change_halts_nothing() -> None:
    target = _target(files.MANIFEST, _maintenance(files.MANIFEST))
    pinned = hashes(files.MANIFEST)
    assert not unapproved(target, WRITE_TYPE, pinned[WRITE_TYPE])
    assert not unapproved(target, MOVE_TYPE, pinned[MOVE_TYPE])


def test_release_pinned_to_another_hash_halts() -> None:
    """Drift: the approved capability is not the one the release pinned."""
    target = _target(files.MANIFEST, files.MANIFEST)
    assert unapproved(target, WRITE_TYPE, "sha256:" + "0" * 64)
    assert not unapproved(target, WRITE_TYPE, None)


def test_new_capability_without_approval_halts() -> None:
    approved = copy.deepcopy(files.MANIFEST)
    approved["spec"]["actions"] = [
        a for a in approved["spec"]["actions"] if a["name"] != "move_file"
    ]
    target = _target(approved, files.MANIFEST)
    assert unapproved(target, MOVE_TYPE, None)


def test_pending_trust_change_halts_every_capability() -> None:
    target = _target(files.MANIFEST, files.MANIFEST, trust_pending=True)
    assert unapproved(target, MOVE_TYPE, hashes(files.MANIFEST)[MOVE_TYPE])


def test_built_in_step_types_are_not_checked() -> None:
    assert not unapproved(_target(None, files.MANIFEST), "notify@1", None)


def test_accepted_target_is_usable_and_rejected_is_not() -> None:
    accepted = Target("files", None, "direct", "operator", "accepted")
    assert accepted.usable
    assert not Target("files", None, "direct", "operator", "rejected").usable
    assert not Target("files", None, "direct", "operator", "proposed").usable
    assert _target(files.MANIFEST, files.MANIFEST).usable


# -- over the worker protocol ------------------------------------------------------------


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


WRITE = definition(
    """
- id: write
  type: files/write_file@1
  connection: share
  input: {path: "out/a.txt", text: "hello"}
""",
    name="writer",
)
# Another name: the interpreter keeps one loaded workflow per digest.
UNPINNED = WRITE.replace("name: writer,", "name: unpinned,")
MOVE = definition(
    """
- id: move
  type: files/move_file@1
  connection: share
  idempotency_key: "m-1"
  input: {from: "in/b.txt", to: "done/b.txt"}
""",
    name="mover",
)


def test_t40_changed_capability_halts_unchanged_one_runs(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """T-40: a proposal that changes ``write_file`` halts its step with
    ``unapproved`` before any call; ``move_file`` of the same provider goes
    on. After the second person approves, a run whose release pinned the
    old hash stays halted (drift, AR-45: a new release is needed); a run
    without a pin continues."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            root = tmp_path / "share"
            (root / "in").mkdir(parents=True)
            (root / "in" / "b.txt").write_text("b")
            url = await r.provider("files", files.create_app(root))
            await r.registry.register(files.MANIFEST, endpoint=url, registered_by="alice")
            pins = hashes(files.MANIFEST)
            changed = _changed(files.MANIFEST, "write_file", "Write file, now also appends")
            await r.registry.register(
                changed, endpoint=url, state="proposed", registered_by="alice"
            )
            worker = await r.worker()

            pinned_run = await r.start(WRITE, capabilities=pins)
            assert await r.until(worker, pinned_run, {"paused", "failed", "succeeded"}) == "paused"
            journal = await r.env.layer.journal(pinned_run)
            assert journal[-1].cause == "unapproved"
            assert not (root / "out").exists()
            assert await r.env.marks(pinned_run) == 0

            move_run = await r.start(MOVE, capabilities=pins)
            assert await r.until(worker, move_run, {"succeeded", "failed"}) == "succeeded"
            assert (root / "done" / "b.txt").read_text() == "b"

            # A run without a pinned hash halts as well while the change is pending.
            free_run = await r.start(UNPINNED)
            assert await r.until(worker, free_run, {"paused", "failed", "succeeded"}) == "paused"

            await r.registry.decide("files", approve=True, actor="bob", reason="reviewed")
            assert await r.env.layer.release_unapproved() == 2
            assert await r.until(worker, free_run, {"succeeded", "failed"}) == "succeeded"
            assert await r.until(worker, pinned_run, {"paused", "failed", "succeeded"}) == "paused"
            assert await r.env.marks(pinned_run) == 0

    run(body())


def test_maintenance_change_pauses_no_run(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """F6 a: a new version with the same capability hashes halts nothing."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            root = tmp_path / "share"
            root.mkdir()
            url = await r.provider("files", files.create_app(root))
            await r.registry.register(files.MANIFEST, endpoint=url, registered_by="alice")
            await r.registry.register(
                _maintenance(files.MANIFEST), endpoint=url, state="proposed", registered_by="alice"
            )
            worker = await r.worker()
            run_id = await r.start(WRITE, capabilities=hashes(files.MANIFEST))
            assert await r.until(worker, run_id, {"succeeded", "failed", "paused"}) == "succeeded"

    run(body())


# -- MCP steps (ADR 0072, ADR 0075) ------------------------------------------------------


def test_mcp_step_is_checked_as_the_tool_it_calls() -> None:
    """Before ADR 0075 the type ``mcp@1`` had no ``/`` and escaped T-40."""
    config = {"server": "Tickets-Desk", "tool": "open.ticket"}
    assert effective_type("mcp@1", config) == "tickets_desk/open_ticket@1"
    assert effective_type(WRITE_TYPE, config) == WRITE_TYPE


def test_mcp_target_outside_allow_is_refused_before_any_call() -> None:
    allow = ["Wiki/search_pages"]
    assert not mcp_refused("mcp@1", {"server": "Wiki", "tool": "search_pages", "allow": allow})
    assert mcp_refused("mcp@1", {"server": "Wiki", "tool": "delete_page", "allow": allow})
    assert mcp_refused("mcp@1", {"server": None, "tool": "search_pages", "allow": allow})
    assert not mcp_refused("mcp@1", {"server": "Wiki", "tool": "delete_page"})
    assert not mcp_refused(WRITE_TYPE, {"allow": []})
