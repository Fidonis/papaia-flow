"""``flow`` offers what the API of notifications, links, recovery, settings
and limits offers (ADR 0118): every command is the API, nothing else.

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import json
from pathlib import Path

from api_support import api_rig
from engine_support import dsn, run  # noqa: F401 - fixture
from test_api import SETTABLE, _link
from test_authoring import CASE, EVENT, FILE, ORDERS
from test_bundles import installation
from test_cli import aflow, bridge, write
from test_interactions import NAMES_PERSONS, PLACES

from papaia_flow_release.environment import ConnectionBinding, Environment

BOUND = {"team-mail": ConnectionBinding("team-mail", "mail@1", provider="mail")}


def test_channels_and_notifications_from_the_command_line(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, Environment("dev", connections=BOUND)) as r:
            admin = bridge(r, "flow-admin", sub="adm")
            reviewer = bridge(r, "flow-reviewer", sub="rev")
            mail = ("--kind", "mail", "--connection", "team-mail")
            _, inside, _ = await aflow("channel", "set", "team", *mail, "--internal", http=admin)
            assert inside == {"name": "team", "state": "in_force"}
            # Without a word about it a channel counts as leaving the installation.
            _, outside, _ = await aflow("channel", "set", "partner", *mail, http=admin)
            assert outside == {"name": "partner", "state": "proposed"}
            status, _, err = await aflow(
                "channel", "approve", "partner", "--reason", "mine", http=admin
            )
            assert (status, "FLOW-ACCESS-NO-ROLE" in err) == (1, True)
            _, decided, _ = await aflow(
                "channel", "approve", "partner", "--reason", "reviewed", http=reviewer
            )
            assert decided == {"name": "partner", "state": "in_force"}
            _, off, _ = await aflow("channel", "disable", "team", "--reason", "outage", http=admin)
            assert off == {"name": "team", "state": "disabled"}
            _, listed, _ = await aflow("channel", "list", http=reviewer)
            assert [(c["name"], c["enabled"], c["external"]) for c in listed["channels"]] == [
                ("partner", True, True),
                ("team", False, False),
            ]
            _, raised, _ = await aflow(
                "channel", "set", "team", *mail, "--internal", "--max-class", "personal", http=admin
            )
            assert raised["state"] == "proposed"
            _, rejected, _ = await aflow(
                "channel", "reject", "team", "--reason", "too wide", http=reviewer
            )
            assert rejected["state"] == "rejected"

            operator = bridge(r, "flow-operator", sub="op")
            _, failed, _ = await aflow("notification", "list", http=operator)
            assert failed == {"deliveries": []}
            _, sent, _ = await aflow("notification", "list", "--state", "sent", http=operator)
            assert sent == {"deliveries": []}
            _, mine, _ = await aflow("notification", "mine", "--unread", http=operator)
            assert mine == {"notifications": []}
            status, _, err = await aflow("notification", "redeliver", "99", http=operator)
            assert (status, "FLOW-API-NOT-FOUND" in err) == (1, True)

    run(body())


def test_settings_and_quotas_from_the_command_line(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(SETTABLE, state="draft")
            admin = bridge(r, "flow-admin", sub="adm")
            reviewer = bridge(r, "flow-reviewer", sub="rev")
            _, shown, _ = await aflow("setting", "get", "hello", http=admin)
            assert shown["declared"]["limit"]["default"] == 1
            _, proposed, _ = await aflow("setting", "set", "hello", "limit=2", http=admin)
            assert (proposed["version"], proposed["state"]) == (1, "proposed")
            status, _, err = await aflow(
                "setting", "approve", "hello", "1", "--reason", "mine", http=admin
            )
            assert status == 1, err
            _, approved, _ = await aflow(
                "setting", "approve", "hello", "1", "--reason", "fits", http=reviewer
            )
            assert approved["state"] == "approved"
            status, _, err = await aflow("setting", "set", "hello", "limit", http=admin)
            assert (status, "name=value" in err) == (2, True)

            _, quota, _ = await aflow(
                "quota",
                "set",
                "folder:/demo",
                "--runs-per-day",
                "5",
                "--concurrent-per-starter",
                "2",
                http=admin,
            )
            assert (quota["runs_per_day"], quota["concurrent_per_starter"]) == (5, 2)
            _, quotas, _ = await aflow("quota", "list", http=admin)
            assert [q["scope"] for q in quotas["quotas"]] == ["folder:/demo"]
            await aflow("quota", "set", "folder:/demo", "--clear", http=admin)
            _, quotas, _ = await aflow("quota", "list", http=admin)
            assert quotas == {"quotas": []}

    run(body())


def test_dry_runs_and_step_tests_from_the_command_line(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            author = bridge(r, "flow-author", sub="au")
            definition = write(tmp_path, "orders.yaml", ORDERS)
            regression = write(tmp_path, "orders.regression.json", json.dumps(FILE))
            samples = write(
                tmp_path, "samples.json", json.dumps({"event": EVENT, "results": CASE["results"]})
            )
            status, green, _ = await aflow(
                "workflow", "dry-run", "--file", definition, "--regression", regression, http=author
            )
            assert (status, green["ok"]) == (0, True)
            (case,) = green["cases"]
            assert case["trace"][0]["config"]["text"] == "Total 150 for Anna"
            # A stored workflow by its name, with samples.
            await r.apply(ORDERS, state="draft")
            status, sampled, _ = await aflow(
                "workflow", "dry-run", "orders", "--samples", samples, http=author
            )
            assert (status, sampled["ok"]) == (0, True)
            wrong = {**FILE, "cases": [{**CASE, "expect": {"outcome": "failed"}}]}
            red = write(tmp_path, "red.json", json.dumps(wrong))
            status, differing, _ = await aflow(
                "workflow", "dry-run", "orders", "--regression", red, http=author
            )
            assert (status, differing["ok"]) == (1, False)
            status, _, err = await aflow("workflow", "dry-run", "--samples", samples, http=author)
            assert (status, "NAME or --file" in err) == (2, True)
            status, step, _ = await aflow(
                "workflow", "step-test", "orders", "sum", "--samples", samples, http=author
            )
            assert status == 0
            assert step["output"] == {"total": 150}

    run(body())


def test_bulk_runs_and_the_quarantine_from_the_command_line(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            for _ in range(3):
                await r.start()
            operator = bridge(r, "flow-operator", sub="op")
            common = ("--workflow", "hello", "--max", "5", "--reason", "incident 7")
            status, counted, err = await aflow(
                "run", "bulk", "cancel", *common, "--dry-run", http=operator
            )
            assert status == 0, err
            assert (counted["action"], counted["dry_run"], counted["matched"]) == (
                "cancel",
                True,
                3,
            )
            _, resumed, _ = await aflow(
                "run", "bulk", "resume", "--state", "failed", *common, "--dry-run", http=operator
            )
            assert (resumed["action"], resumed["matched"]) == ("retry_from_failed_step", 0)
            _, done, _ = await aflow("run", "bulk", "cancel", *common, http=operator)
            assert done["action"] == "cancel"
            _, listed, _ = await aflow("run", "list", "--workflow", "hello", http=operator)
            assert {x["state"] for x in listed["runs"]} == {"cancelled"}
            status, _, err = await aflow(
                "run", "bulk", "cancel", "--max", "5", "--reason", "x", http=operator
            )
            assert (status, "filter" in err) == (2, True)

            await _link(r)
            event = await r.env.pool.fetchval(
                "INSERT INTO flow_api.link_events (addon, event, reason, body)"
                " VALUES ('crm-standin', 'note.added', 'schema', '{}') RETURNING id"
            )
            admin = bridge(r, "flow-admin", sub="adm")
            _, dropped, _ = await aflow("link", "discard", "crm-standin", str(event), http=admin)
            assert dropped == {"addon": "crm-standin", "event": event, "state": "discarded"}
            row = await r.env.pool.fetchrow(
                "SELECT state, body, decided_by FROM flow_api.link_events WHERE id = $1", event
            )
            assert tuple(row) == ("discarded", None, "P-adm")
            status, _, err = await aflow("link", "discard", "crm-standin", str(event), http=admin)
            assert (status, "FLOW-LINK-NOT-QUARANTINED" in err) == (1, True)

    run(body())


def test_what_did_not_arrive_from_the_command_line(dsn: str) -> None:  # noqa: F811
    """``flow dead-letter list`` is ``GET /dead-letters`` (ADR 0119)."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _link(r)
            event = await r.env.pool.fetchval(
                "INSERT INTO flow_api.link_events (addon, event, reason, body)"
                " VALUES ('crm-standin', 'note.added', 'schema', '{}') RETURNING id"
            )
            # The view needs the right to retry runs; an entry shows to who
            # may use its operation (here: register providers).
            admin = bridge(r, "flow-admin", "flow-operator", sub="adm")
            status, listed, err = await aflow("dead-letter", "list", http=admin)
            assert status == 0, err
            assert listed["counts"] == {
                "notification": 0,
                "link_event": 1,
                "event": 0,
                "review": 0,
                "run": 0,
            }
            (entry,) = listed["dead_letters"]
            assert (entry["kind"], entry["redrive"]["operation"]) == (
                "link_event",
                "replay_link_event",
            )
            assert str(event) in entry["redrive"]["path"]
            _, runs, _ = await aflow(
                "dead-letter", "list", "--kind", "run", "--limit", "5", http=admin
            )
            assert runs == {"dead_letters": [], "counts": {"run": 0}}
            # Without the right to retry runs nobody reads the view.
            reviewer = bridge(r, "flow-reviewer", sub="rev")
            status, _, err = await aflow("dead-letter", "list", http=reviewer)
            assert (status, "FLOW-ACCESS-NO-ROLE" in err) == (1, True)

    run(body())


def test_a_bundle_with_persons_needs_the_flag_on_the_command_line(dsn: str) -> None:  # noqa: F811
    """``flow workflow bundle --include-persons`` (review fix of ADR 0114)."""

    async def body() -> None:
        async with installation(dsn) as a:
            await a.apply(NAMES_PERSONS)
            admin = bridge(a, "flow-admin", sub="adm")
            status, printed, err = await aflow("workflow", "bundle", "tell-anna", http=admin)
            assert (status, printed, "FLOW-BUNDLE-PERSONS" in err) == (1, None, True)
            assert not any(p in err for p in ("P-anna", "P-ben", "P-carl"))
            status, printed, err = await aflow(
                "workflow", "bundle", "tell-anna", "--include-persons", http=admin
            )
            assert status == 0, err
            assert printed["content"]["persons"] == PLACES

    run(body())
