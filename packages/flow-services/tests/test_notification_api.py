"""Approval tasks inform and remind their assignees; persons read their own
notifications; operators list and re-drive failed deliveries (FA-39, FA-37;
ADR 0113).

Needs ``FLOW_TEST_DSN`` (``make test-db``). No mail leaves in these tests:
the rows of the outbox are checked.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
from api_support import ApiRig, api_rig, approvals_of, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from services_support import PSEUDONYMS
from test_approvals import CONSOLE, DECIDE, _waiting_offer, berlin
from test_notifications import person

from papaia_flow_services import notifications as outbox_data
from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.directory import Directory, KeycloakDirectory, Person
from papaia_flow_services.notifications import Notifications
from papaia_flow_services.subject_rights import SubjectRights

ROWS = (
    "SELECT n.kind, d.person_id, d.channel, d.state FROM flow_api.notification_deliveries d"
    " JOIN flow_api.notifications n ON n.id = d.notification_id"
    " ORDER BY n.id, d.channel, d.person_id"
)


def _outbox(r: ApiRig) -> Notifications:
    control = r.api.control
    assert isinstance(control, LocalControl)
    return control.notifications


async def _people(r: ApiRig) -> None:
    """The assignees of the offer: Anna by name, a clerk by group, the lead
    a stage adds; the starter P-u-1 is named too and never asked."""
    # The directory is the source of the groups of a person it knows.
    for name, groups in (
        ("anna", ("/flow/all",)),
        ("c-1", ("/flow/all", "/sales/clerk")),
        ("lead", ("/flow/all",)),
        ("u-1", ("/flow/all",)),
    ):
        mail_to = f"{name.replace('-', '')}@example.org"
        await person(r.env.pool, f"P-{name}", mail_to=mail_to, groups=groups)
    await _outbox(r).configure_channel("mail", kind="mail", connection="notify-mail")


async def _rows(r: ApiRig) -> list[tuple[Any, ...]]:
    return [tuple(x) for x in await r.env.pool.fetch(ROWS)]


async def _vote(r: ApiRig, sub: str, **kw: Any) -> httpx.Response:
    task = await r.env.pool.fetchrow("SELECT id, parameter_hash FROM flow_api.approval_tasks")
    return await r.http.post(
        f"{PREFIX}/approvals/{task['id']}/decision",
        json={"outcome": "approved", "parameter_hash": task["parameter_hash"]},
        headers=auth("flow-user", sub=sub, key=str(uuid.uuid4()), scope=DECIDE, azp=CONSOLE, **kw),
    )


def test_a_reminder_goes_once_and_only_to_those_who_have_not_voted(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _people(r)
            await _waiting_offer(r, quorum=2)
            approvals = approvals_of(r)
            await approvals.sync(now=berlin(18, 15))
            new = [
                ("approval", "P-anna", "mail", "pending"),
                ("approval", "P-c-1", "mail", "pending"),
                ("approval", "P-anna", "tasklist", "sent"),
                ("approval", "P-c-1", "tasklist", "sent"),
            ]
            assert await _rows(r) == new
            # Another round of flow-control records nothing new.
            await approvals.sync(now=berlin(18, 16))
            assert await _rows(r) == new

            # Anna votes (one of two): her open rows are withdrawn.
            assert (await _vote(r, "anna", person="P-anna")).json()["decided"] is False
            voted = [(k, p, c, "suppressed" if p == "P-anna" else s) for k, p, c, s in new]
            assert await _rows(r) == voted
            # The remind stage is due on Tuesday 10:00: only the clerk is reminded.
            assert (await approvals.sync(now=berlin(22, 10)))["stages"] == 1
            reminder = [
                ("reminder", "P-c-1", "mail", "pending"),
                ("reminder", "P-c-1", "tasklist", "sent"),
            ]
            assert await _rows(r) == voted + reminder
            await approvals.sync(now=berlin(22, 11))
            assert await _rows(r) == voted + reminder
            # The next stage adds the lead; the persons already asked get no second message.
            assert (await approvals.sync(now=berlin(22, 15)))["stages"] == 1
            added = [
                ("added", "P-lead", "mail", "pending"),
                ("added", "P-lead", "tasklist", "sent"),
            ]
            assert await _rows(r) == voted + reminder + added
            # The text of a built-in message names the workflow, in the person's language.
            lead = auth("flow-user", sub="lead")
            (item,) = (await r.http.get(PREFIX + "/me/notifications", headers=lead)).json()[
                "notifications"
            ]
            assert (item["kind"], item["urgency"], item["read"]) == ("added", "action", False)
            assert "offer" in item["title"]
            assert item["href"].startswith("/tasks/approvals/")

    run(body())


def test_a_decision_before_the_stage_sends_no_reminder_and_withdraws_open_rows(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _people(r)
            await _waiting_offer(r, quorum=1)
            approvals = approvals_of(r)
            await approvals.sync(now=berlin(18, 15))
            assert (await _vote(r, "anna", person="P-anna")).json()["decided"] is True
            moved = await approvals.sync(now=berlin(22, 10))
            assert moved["stages"] == 0
            assert await _rows(r) == [
                ("approval", "P-anna", "mail", "suppressed"),
                ("approval", "P-c-1", "mail", "suppressed"),
                ("approval", "P-anna", "tasklist", "suppressed"),
                ("approval", "P-c-1", "tasklist", "suppressed"),
            ]
            # Nothing of it is handed to a worker any more.
            assert await _outbox(r).claim("worker/default/w1", 5) == []

    run(body())


def test_a_person_reads_only_the_own_notifications(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _people(r)
            await _waiting_offer(r, quorum=2)
            await approvals_of(r).sync(now=berlin(18, 15))
            anna: dict[str, Any] = {"sub": "anna", "person": "P-anna"}
            mine = (
                await r.http.get(PREFIX + "/me/notifications", headers=auth("flow-user", **anna))
            ).json()["notifications"]
            assert [(m["kind"], m["read"]) for m in mine] == [("approval", False)]
            assert "P-c-1" not in str(mine)
            stranger = auth("flow-user", sub="zoe")
            other = await r.http.get(PREFIX + "/me/notifications", headers=stranger)
            assert other.json() == {"notifications": []}

            # Marking as read works for the own row only.
            path = f"{PREFIX}/me/notifications/{mine[0]['id']}/read"
            foreign = await r.http.post(
                path, json={}, headers=auth("flow-user", sub="zoe", key="a")
            )
            assert (foreign.status_code, foreign.json()["code"]) == (404, "FLOW-API-NOT-FOUND")
            own = await r.http.post(path, json={}, headers=auth("flow-user", key="b", **anna))
            assert (own.status_code, own.json()) == (200, {"id": mine[0]["id"], "read": True})
            unread = await r.http.get(
                PREFIX + "/me/notifications?unread=true", headers=auth("flow-user", **anna)
            )
            assert unread.json() == {"notifications": []}

            # Preferences: order of channels, mute for information, language.
            prefs = PREFIX + "/me/notification-preferences"
            first = (await r.http.get(prefs, headers=auth("flow-user", **anna))).json()
            assert (first["channels"], first["mute_info"], first["locale"]) == (
                ["mail"],
                False,
                "de",
            )
            wanted = {"channels": [], "mute_info": True, "locale": "en"}
            put = await r.http.put(prefs, json=wanted, headers=auth("flow-user", **anna))
            assert put.status_code == 200, put.text
            stored = (await r.http.get(prefs, headers=auth("flow-user", **anna))).json()
            assert {k: stored[k] for k in wanted} == wanted
            assert stored["always"] == ["action", "urgent"]
            bad = await r.http.put(
                prefs, json={"channels": ["pager"]}, headers=auth("flow-user", **anna)
            )
            assert (bad.status_code, bad.json()["code"]) == (400, "FLOW-NOTIFY-CHANNEL-INVALID")
            english = (
                await r.http.get(PREFIX + "/me/notifications", headers=auth("flow-user", **anna))
            ).json()["notifications"]
            assert english[0]["title"].startswith("Approval in workflow")
            assert english[0]["read"] is True

    run(body())


def test_an_operator_lists_failed_deliveries_and_sends_one_again(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _people(r)
            # The directory reports no address for the clerk any more.
            await _outbox(r).set_address("P-c-1", "")
            await _waiting_offer(r, quorum=2)
            await approvals_of(r).sync(now=berlin(18, 15))
            listing = PREFIX + "/notifications?state=failed"
            seen = (await r.http.get(listing, headers=auth("flow-operator", sub="op"))).json()
            (failed,) = seen["deliveries"]
            assert (failed["person"], failed["channel"], failed["error"]) == (
                "P-c-1",
                "mail",
                "no_address",
            )
            assert not {"text", "subject", "body", "title"} & set(failed)
            # A person without the operator's right on the run sees none of it.
            plain = await r.http.get(listing, headers=auth("flow-user", sub="zoe", groups=()))
            assert plain.json().get("deliveries", []) == []

            again = f"{PREFIX}/notifications/{failed['id']}/redeliver"
            refused = await r.http.post(
                again, json={}, headers=auth("flow-user", sub="zoe", groups=(), key="k1")
            )
            assert refused.status_code in (403, 404)
            done = await r.http.post(
                again, json={}, headers=auth("flow-operator", sub="op", key="k2")
            )
            assert (done.status_code, done.json()) == (
                200,
                {"id": failed["id"], "state": "pending"},
            )
            twice = await r.http.post(
                again, json={}, headers=auth("flow-operator", sub="op", key="k3")
            )
            assert (twice.status_code, twice.json()["code"]) == (
                409,
                "FLOW-NOTIFY-NOT-REDELIVERABLE",
            )
            chain = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            assert sum('"notification.redelivered"' in c["body"] for c in chain) == 1

    run(body())


def test_the_address_of_a_person_comes_from_the_directory_only(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            outbox = _outbox(r)

            async def on_person(p: Person) -> None:
                if p.mail is not None:
                    await outbox.set_address(p.person_id, p.mail)

            directory = Directory(r.env.pool, "idp", on_person=on_person)
            anna = Person("P-anna", "kc-1", "anna", True, (), "anna@example.org")
            await directory.reconcile([anna])
            address = "SELECT mail FROM flow_api.notification_addresses WHERE person_id = 'P-anna'"
            assert await r.env.pool.fetchval(address) == "anna@example.org"
            # A lock says nothing about the address; a listing without one removes it.
            await directory.set_active("kc-1", False, origin="idp", actor="t")
            assert await r.env.pool.fetchval(address) == "anna@example.org"
            for reported in ("Anna <anna@example.org>", "a@b", ""):
                await directory.reconcile([Person("P-anna", "kc-1", "anna", True, (), reported)])
                assert await r.env.pool.fetchval(address) is None

    run(body())


def test_the_identity_provider_listing_carries_the_address() -> None:
    users = [{"id": "u-1", "username": "anna", "enabled": True, "email": "anna@example.org"}]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[] if request.url.path.endswith("/groups") else users)

    async def token() -> str:
        return "t"

    async def body() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            (listed,) = await KeycloakDirectory(http, "http://idp/admin/realms/x", token).listing()
            assert listed.mail == "anna@example.org"

    run(body())


def test_subject_rights_cover_the_notification_tables(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _people(r)
            await _outbox(r).set_preferences("P-anna", {"locale": "en"})
            await _waiting_offer(r, quorum=2)
            await approvals_of(r).sync(now=berlin(18, 15))
            rights = SubjectRights(r.env.pool, r.env.layer, PSEUDONYMS)
            found = await rights._of_person("P-anna")
            assert [n["channel"] for n in found["notifications"]] == ["tasklist", "mail"]
            assert found["notification_settings"][0]["mail"] == "anna@example.org"
            assert await outbox_data.erase_person(r.env.pool, "P-anna") == 2
            left = await rights._of_person("P-anna")
            assert (left["notifications"], left["notification_settings"]) == ([], [])

    run(body())
