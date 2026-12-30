"""Events and actions of an approved link end to end (ADR 0115): the signed
receiver feeds the event path of providers, declared actions run as steps
through the link bridge. Checked against a stand-in archive (the sender), a
stand-in tool server of a CRM and stand-ins for the secret reference of the
connection. Needs ``FLOW_TEST_DSN``."""

from __future__ import annotations

import base64
import copy
import json
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from api_support import classed, reset_api, reset_secrets
from engine_support import dsn, require_dsn, run  # noqa: F401
from link_support import ARCHIVE, CRM, CrmTools, resolved, write_addon
from services_support import Rig, rig
from starlette.applications import Starlette
from starlette.routing import Route
from tls_support import aserve

from papaia_flow_contract import link
from papaia_flow_contract.consumer import Consumer
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.registry import Binding
from papaia_flow_contract.signing import sign
from papaia_flow_contract.tls import RequirePeer, Revocations
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_providers import link_bridge
from papaia_flow_release.environment import ConnectionBinding
from papaia_flow_services import governance, link_receiver, links, links_api
from papaia_flow_services.capability_approval import hashes
from papaia_flow_services.control import trigger_filter, trigger_signal
from papaia_flow_services.link_receiver import LinkReceiver, SecretRelay
from papaia_flow_services.links_api import LINK_SECRETS_PATH
from papaia_flow_services.secret_store import BuiltinSecrets, Keyring
from papaia_flow_services.worker import RemoteWorker

SECRET = b"s" * 32
DONE = {"succeeded", "failed", "paused"}
ADDED = {"doc_id": 12, "title": "Invoice 2026-17"}


async def _approve(registry: links.Links, addon: str) -> None:
    """Approve what the link shows now, as a reviewer who just read it."""
    shown = await links.show(registry.pool, addon)
    assert shown is not None  # noqa: S101
    await registry.decide(
        addon, approve=True, actor="P-rev", reason="checked", digest=shown["decision_digest"]
    )


def flow(steps: str, name: str = "note-on-document", triggers: str = "") -> str:
    triggers = triggers or "    - {id: added, type: archive_standin/document_added@1}\n"
    return (
        "apiVersion: flow.papaia/v1beta1\nkind: Workflow\n"
        f"metadata: {{name: {name}, folder: demo}}\n"
        "spec:\n  data_class: internal\n"
        "  run_as: {mode: service, identity: svc-flow-demo}\n"
        f"  triggers:\n{triggers}  steps:\n{steps}"
    )


NOTE_STEP = (
    "    - id: note\n      type: crm_standin/add_note@1\n      connection: crm\n"
    '      input: {customer: c-1, text: "Document ${trigger.data.document_id}:'
    ' ${trigger.data.title}"}\n'
)
# The example of the handbook (docs/providers/links.md) is what the tests run.
EXAMPLE = Path(__file__).parents[3] / "docs/providers/examples/note-on-document.yaml"
NOTE_FLOW = EXAMPLE.read_text(encoding="utf-8")


class _References:
    """Stand-in of the one-time secret references of a connection (SE-93)."""

    async def issue(self, **_: Any) -> str:
        return "ref-1"


async def _redeem(reference: str) -> dict[str, str]:
    assert reference == "ref-1"
    return {"api_key": "service-key-of-the-crm"}


@dataclass
class World:
    r: Rig
    links: links.Links
    receiver: LinkReceiver
    http: httpx.AsyncClient
    addons: Path
    crm: CrmTools
    consumer: Consumer
    pins: dict[str, str]

    async def subscribe(self, text: str, trigger: str = "added", event: str = "added") -> str:
        """Load ``text`` and bind its trigger as an activation does."""
        workflow = self.r.interp.load(text, capabilities=self.pins)
        await self.r.registry.bind(
            Binding(
                id=f"{workflow.name}.{trigger}",
                provider="archive_standin",
                trigger=f"document_{event}",
                workflow=workflow.name,
                folder=workflow.folder,
                deployment_digest=workflow.digest,
                config={},
                source=f"urn:papaia:flow:{workflow.name}:{trigger}",
            )
        )
        return workflow.digest

    async def post(  # noqa: PLR0913 - the parts of one delivery
        self,
        body: Any = ADDED,
        *,
        event: str = "document.added",
        addon: str = "archive-standin",
        msg_id: str = "m-1",
        secret: bytes = SECRET,
        at: float | None = None,
        signed_for: str | None = "",
    ) -> httpx.Response:
        """One signed delivery. ``signed_for`` is the ``<add-on>/<event>``
        the sender signed (default: where it posts; None: the profile of
        providers, which binds no event)."""
        raw = json.dumps(body, ensure_ascii=False).encode()
        bound = f"{addon}/{event}" if signed_for == "" else signed_for
        headers = sign(raw, msg_id=msg_id, timestamp=at or time.time(), secret=secret, bound=bound)
        return await self.http.post(
            f"/links/{addon}/events/{event}",
            content=raw,
            headers={**headers, "Content-Type": "application/json"},
        )

    async def events(self) -> list[dict[str, Any]]:
        rows = await self.r.env.pool.fetch(
            "SELECT envelope FROM flow_providers.events ORDER BY seq"
        )
        return [r["envelope"] for r in rows]

    async def runs(self) -> list[int]:
        return sorted(r.run_id for r in await self.r.env.layer.runs())

    async def held(self, addon: str = "archive-standin") -> list[dict[str, Any]]:
        return await links.quarantine(self.r.env.pool, addon)

    async def finished(self, worker: RemoteWorker, run_id: int) -> str:
        return await self.r.until(worker, run_id, DONE)


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


@asynccontextmanager
async def world(dsn: str, tmp_path: Path, evaluator: Evaluator) -> AsyncIterator[World]:  # noqa: F811
    crm = CrmTools()
    upstream = httpx.AsyncClient(transport=httpx.ASGITransport(app=crm.app()))
    async with upstream, rig(dsn, tmp_path, evaluator) as r:
        await reset_api(dsn)
        await reset_secrets(dsn)
        secrets = BuiltinSecrets(r.env.pool, Keyring({"k1": b"m" * 32}, "k1"))
        bridge = link_bridge.create_app(
            "crm-standin",
            "1.2.0",
            CRM,
            upstream,
            servers={"crm-tools": "http://crm-tools/mcp"},
            redeem=_redeem,
            context_mode="off",
            # crm-standin is a service inside the installation (ADR 0198).
            platform=upstream,
        )
        urls = {"crm_standin": await r.provider("crm_standin", bridge)}
        registry = links.Links(r.env.pool, r.registry, secrets, endpoint=urls.get)
        addons = tmp_path / "addons"
        write_addon(addons, "archive-standin", ARCHIVE)
        write_addon(addons, "crm-standin", CRM)
        assert await registry.scan(addons) == {"proposed": 2}
        for addon in ("archive-standin", "crm-standin"):
            await _approve(registry, addon)
        await registry.set_secret(
            "archive-standin", base64.b64encode(SECRET).decode(), actor="P-adm"
        )

        async def connections() -> dict[str, ConnectionBinding]:
            return {"crm": ConnectionBinding("crm", "crm_standin@1")}

        # The parts flow-control wires for links: the key of the connection
        # by reference and the refusal of steps by the link registry.
        r.protocol.connections = connections
        r.protocol.secret_refs = _References()  # type: ignore[assignment]
        r.protocol.link_refusal = registry.refusal
        receiver = LinkReceiver(
            r.env.pool, PgIngress(r.env.pool, b"k" * 32), evaluator, registry.signing_secrets
        )
        consumer = Consumer(
            r.env.pool,
            r.env.layer,
            admit=trigger_filter(r.interp),
            signal=trigger_signal(r.interp),
            identify=r.interp.subscription_identity,
        )
        pins = hashes(link.manifest_of("crm-standin", "1.2.0", CRM)) | hashes(
            link.manifest_of("archive-standin", "1.2.0", resolved(ARCHIVE))
        )
        transport = httpx.ASGITransport(app=receiver.app())
        async with httpx.AsyncClient(transport=transport, base_url="http://ingress") as http:
            yield World(r, registry, receiver, http, addons, crm, consumer, pins)


def test_a_document_added_in_the_archive_becomes_one_note_in_the_crm(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator) as w:
            await w.subscribe(NOTE_FLOW)
            # A second workflow listens to the same event.
            await w.subscribe(flow("    - {id: seen, type: set@1, values: {}}\n", name="audit"))
            first = await w.post()
            again = await w.post()  # the sender repeats the same signed delivery
            assert (first.status_code, first.json()["status"]) == (202, "accepted")
            assert (again.status_code, again.json()["status"]) == (202, "duplicate")
            assert first.json()["id"] == "12:added"
            envelopes = await w.events()
            assert len(envelopes) == 2  # noqa: PLR2004 - one per subscription
            envelope = next(e for e in envelopes if e["flowsubscription"].startswith("note"))
            assert envelope["id"] == "12:added"
            assert envelope["type"] == "document.added"
            assert envelope["subject"] == "12"
            assert envelope["data"] == {"document_id": 12, "title": "Invoice 2026-17"}
            assert envelope["source"] == "urn:papaia:flow:note-on-document:added"
            assert envelope["flowlink"] == "archive-standin"
            # Event data of an add-on is foreign content like any other.
            assert envelope["flowtaint"] == "untrusted"
            assert await w.consumer.run_once() == 2  # noqa: PLR2004
            note, audit = await w.runs()
            # ADR 0230: the origin of an event of a section link is the add-on
            # by its name, its type the declared name without the version.
            view = await w.r.env.layer.run(note)
            assert await w.r.registry.starting_event(note, view.trigger_event) == {
                "origin": "addon:archive-standin",
                "provider": "archive_standin",
                "type": "document.added",
                "subscription": f"{view.workflow}.added",
                "id": "12:added",
            }
            worker = await w.r.worker()
            assert await w.finished(worker, note) == "succeeded"
            assert await w.finished(worker, audit) == "succeeded"
            assert w.crm.calls == [
                {
                    "name": "add_note",
                    "arguments": {"customer": "c-1", "text": "Document 12: Invoice 2026-17"},
                }
            ]
            assert w.crm.bearers == ["Bearer service-key-of-the-crm"]
            # Another event of the same document is another event.
            changed = await w.post({"doc_id": 13, "title": "Offer"}, msg_id="m-2")
            assert changed.json() == {"status": "accepted", "id": "13:added", "subscriptions": 2}
            assert await w.consumer.run_once() == 2  # noqa: PLR2004

    run(body())


def test_deliveries_that_are_not_the_add_ons_own_are_refused(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator) as w:
            await w.subscribe(NOTE_FLOW)
            # No valid signature: 401, whatever else is wrong.
            assert (await w.post(secret=b"x" * 32)).status_code == 401  # noqa: PLR2004
            assert (await w.post(at=time.time() - 301)).status_code == 401  # noqa: PLR2004
            bare = await w.http.post("/links/archive-standin/events/document.added", content=b"{}")
            assert bare.status_code == 401  # noqa: PLR2004
            # The CRM has no signing secret: nothing it sends verifies.
            assert (await w.post(addon="crm-standin")).status_code == 401  # noqa: PLR2004
            assert (await w.post(addon="unknown-addon")).status_code == 401  # noqa: PLR2004
            assert await w.held() == []
            # Signed by the add-on, but not what it declared: 403, on record.
            undeclared = await w.post(event="document.deleted")
            assert (undeclared.status_code, undeclared.json()["reason"]) == (
                403,
                "undeclared_event",
            )
            foreign = {
                "specversion": "1.0",
                "id": "e-1",
                "source": "urn:papaia:addon:crm-standin",
                "type": "document.changed",
                "data": {"document_id": 12},
            }
            other = await w.post(foreign, event="document.changed", msg_id="m-2")
            assert (other.status_code, other.json()["reason"]) == (403, "wrong_source")
            mistyped = {**foreign, "source": ARCHIVE["source"], "type": "document.added"}
            wrong = await w.post(mistyped, event="document.changed", msg_id="m-3")
            assert (wrong.status_code, wrong.json()["reason"]) == (403, "undeclared_event")
            assert await w.events() == []
            held = await w.held()
            assert sorted((h["state"], h["reason"], h["body"]) for h in held) == [
                ("refused", "undeclared_event", None),
                ("refused", "undeclared_event", None),
                ("refused", "wrong_source", None),
            ]
            # flow-control puts refused events on the governance chain.
            assert await w.links.housekeeping() == 2  # noqa: PLR2004
            entries, _ = await governance.load(w.r.env.pool)
            refused = [json.loads(e.body) for e in entries]
            refused = [b for b in refused if b["action"] == "link.event_refused"]
            assert [(b["object"], b["actor"]) for b in refused] == [
                ("archive-standin", "flow-ingress")
            ] * 2
            assert await w.links.housekeeping() == 0
            # A body that is too large is not read.
            big = await w.post({"doc_id": 1, "title": "x" * 70_000}, msg_id="m-4")
            assert big.status_code == 413  # noqa: PLR2004

    run(body())


def test_a_schema_violation_is_quarantined_and_replayed_after_the_correction(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator) as w:
            await w.subscribe(NOTE_FLOW)
            violating = await w.post({"doc_id": "A-12", "title": "Invoice"})
            assert (violating.status_code, violating.json()["status"]) == (202, "quarantined")
            unmapped = await w.post({"title": "no id"}, msg_id="m-2")
            assert unmapped.json()["status"] == "quarantined"
            assert await w.events() == []
            assert await w.consumer.run_once() == 0
            assert await w.runs() == []
            unmapped_row, schema_row = await w.held()
            assert (schema_row["state"], schema_row["reason"], schema_row["detail"]) == (
                "quarantined",
                "schema",
                "document_id: type",
            )
            assert json.loads(schema_row["body"]) == {"doc_id": "A-12", "title": "Invoice"}
            assert schema_row["trust"] == "untrusted"
            assert unmapped_row["reason"] == "map"
            # The add-on corrects its declaration; a second person approves it.
            fixed = copy.deepcopy(ARCHIVE)
            fixed["events"][0]["data_schema"] = {
                "type": "object",
                "required": ["document_id"],
                "properties": {"document_id": {"type": ["integer", "string"]}},
            }
            write_addon(w.addons, "archive-standin", fixed, version="1.2.1")
            assert await w.links.scan(w.addons) == {"proposed": 1, "unchanged": 1}
            # Until then the replay is held again.
            await w.links.request_replay("archive-standin", schema_row["id"], actor="P-adm")
            assert await w.receiver.replay_requested() == 1
            assert (await w.held())[1]["state"] == "quarantined"
            await _approve(w.links, "archive-standin")
            await w.links.request_replay("archive-standin", schema_row["id"], actor="P-adm")
            assert await w.receiver.replay_requested() == 1
            (envelope,) = await w.events()
            assert (envelope["id"], envelope["data"]["document_id"]) == ("A-12:added", "A-12")
            row = (await w.held())[1]
            assert (row["state"], row["decided_by"], row["body"]) == ("replayed", "P-adm", None)
            with pytest.raises(links.LinkError):
                await w.links.request_replay("archive-standin", schema_row["id"], actor="P-adm")
            assert await w.consumer.run_once() == 1

    run(body())


WAITING = flow(
    "    - id: answer\n      type: wait_signal@1\n      signal: changed\n"
    '      correlation: "${trigger.data.key}"\n'
    "    - {id: done, type: end@1, outcome: succeeded}\n",
    name="wait-for-change",
    triggers=(
        "    - {id: start, type: manual@1}\n"
        "    - id: changed\n      type: archive_standin/document_changed@1\n"
        '      signal: {name: changed, correlation: "${trigger.data.document_id}"}\n'
    ),
)


def test_an_event_bound_as_a_signal_wakes_the_waiting_run(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator) as w:
            await w.subscribe(WAITING, trigger="changed", event="changed")
            waiting = await w.r.start(WAITING, {"id": "e-1", "data": {"key": "12"}})
            other = await w.r.start(WAITING, {"id": "e-2", "data": {"key": "99"}})
            worker = await w.r.worker()
            assert await w.r.until(worker, waiting, {"waiting"}) == "waiting"
            assert await w.r.until(worker, other, {"waiting"}) == "waiting"
            event = {
                "specversion": "1.0",
                "id": "chg-1",
                "source": "urn:papaia:addon:archive-standin",
                "type": "document.changed",
                "data": {"document_id": "12"},
            }
            answer = await w.post(event, event="document.changed")
            assert (answer.status_code, answer.json()["status"]) == (202, "accepted")
            assert await w.consumer.run_once() == 1
            # The event starts no run: it wakes the one that waits for it.
            assert await w.runs() == [waiting, other]
            assert await w.finished(worker, waiting) == "succeeded"
            assert await w.r.state(other) == "waiting"

    run(body())


GUARDED = flow(
    "    - id: guard\n      type: try@1\n      steps:\n"
    + "".join("    " + line + "\n" for line in NOTE_STEP.splitlines())
    + "      catch:\n"
    '        - {id: why, type: set@1, values: {class: "${steps.note.error.detail.class}",'
    ' code: "${steps.note.error.detail.code}"}}\n',
    name="guarded",
)


def test_a_suspended_link_takes_no_event_and_fails_its_steps_with_a_typed_error(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator) as w:
            await w.subscribe(GUARDED)
            # The add-ons are removed: both links are suspended (OP-108).
            for addon in ("archive-standin", "crm-standin"):
                write_addon(w.addons, addon, None)
            assert await w.links.scan(w.addons) == {"suspended": 2}
            gone = await w.post()
            assert (gone.status_code, gone.json()["reason"]) == (410, "link_suspended")
            (held,) = await w.held()
            assert (held["state"], held["reason"]) == ("quarantined", "suspended")
            assert await w.events() == []
            # A run that reaches a step of the suspended link.
            worker = await w.r.worker()
            caught = await w.r.start(
                GUARDED, {"id": "e-1", "data": {"document_id": 1, "title": "T"}}
            )
            assert await w.finished(worker, caught) == "succeeded"
            # The catch branch read class and code of the error; the run went on.
            (step,) = (await w.r.env.layer.run(caught)).steps
            assert (step.id, step.status) == ("guard/note", "failed")
            assert step.error == {
                "class": "permanent",
                "detail": {"class": "link_suspended", "code": "FLOW-LINK-SUSPENDED"},
            }
            uncaught = await w.r.start(
                NOTE_FLOW, {"id": "e-2", "data": {"document_id": 1, "title": "T"}}
            )
            assert await w.finished(worker, uncaught) == "failed"
            assert w.crm.calls == []
            # After the grace time the link is retired; nothing is kept any more.
            w.links.grace_s = 0.0
            assert await w.links.scan(w.addons) == {"retired": 2}
            retired = await w.post(msg_id="m-2")
            assert (retired.status_code, retired.json()["reason"]) == (410, "link_retired")
            assert len(await w.held()) == 1

    run(body())


def test_a_run_above_the_data_class_gets_no_call_and_a_failed_action_no_second_try(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator) as w:
            worker = await w.r.worker()
            special = classed(flow(NOTE_STEP, name="special-note"), "special")
            refused = await w.r.start(
                special, {"id": "e-1", "data": {"document_id": 1, "title": "T"}}
            )
            assert await w.finished(worker, refused) == "failed"
            (step,) = (await w.r.env.layer.run(refused)).steps
            assert step.error == {
                "class": "permanent",
                "detail": {"class": "link_data_class", "code": "FLOW-LINK-DATA-CLASS"},
            }
            assert w.crm.calls == []
            # The tool server fails after it took the call: the outcome is
            # unknown, and an action that is at_most_once is not sent again.
            w.crm.fail = True
            once = await w.r.start(
                NOTE_FLOW, {"id": "e-2", "data": {"document_id": 2, "title": "T"}}
            )
            # The run waits for a person to decide (unknown outcome).
            assert await w.r.until(worker, once, {*DONE, "needs_review"}) == "needs_review"
            (step,) = (await w.r.env.layer.run(once)).steps
            assert step.attempts == 1
            assert len(w.crm.calls) == 1

    run(body())


def test_flow_ingress_gets_the_signing_secret_from_flow_control_only_as_itself(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    # The secret store belongs to flow-control; the receiver asks over mTLS.
    async def body() -> None:
        async with world(dsn, tmp_path, evaluator) as w:
            r = w.r
            control = Starlette(
                routes=[
                    Route(LINK_SECRETS_PATH, links_api.secrets_endpoint(w.links), methods=["POST"])
                ]
            )
            url = await r.stack.enter_async_context(
                aserve(
                    RequirePeer(control, "service", Revocations(None)),
                    r.ca.server("cmd"),
                    r.ca.ca_file("service"),
                )
            )
            ingress = r.ca.write("svc-ingress", r.ca.service_ca.issue_service_client("ingress"))
            relay = SecretRelay(await r.client(ingress, "service"), url, ttl_s=3600.0)
            assert await relay("archive-standin") == (SECRET,)
            assert await relay("crm-standin") == ()
            # A changed secret is seen once the kept answer is dropped.
            new = b"n" * 32
            await w.links.set_secret(
                "archive-standin", base64.b64encode(new).decode(), actor="P-adm"
            )
            assert await relay("archive-standin") == (SECRET,)
            relay.min_refresh_s = 0.0
            relay.forget("archive-standin")
            assert await relay("archive-standin") == (new, SECRET)
            # The receiver drops it itself when a signature does not verify.
            w.receiver.secrets_of = relay
            w.receiver.forget = relay.forget
            await w.subscribe(NOTE_FLOW)
            assert (await w.post(secret=b"x" * 32)).status_code == 401  # noqa: PLR2004
            assert (await w.post(secret=new)).status_code == 202  # noqa: PLR2004
            api = r.ca.write("svc-api", r.ca.service_ca.issue_service_client("api"))
            other = await r.client(api, "service")
            refused = await other.post(url + LINK_SECRETS_PATH, json={"addon": "archive-standin"})
            assert refused.status_code == 403  # noqa: PLR2004
            assert await SecretRelay(other, url)("archive-standin") == ()

    run(body())


def test_the_signature_binds_a_delivery_to_its_add_on_and_event(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """Review finding 8 b and d: a captured delivery is good for the event
    it was signed for only, and a name nobody knows answers like a wrong
    signature."""

    async def body() -> None:
        async with world(dsn, tmp_path, evaluator) as w:
            await w.subscribe(NOTE_FLOW)
            target = "archive-standin/document.added"
            # Signed for one event, posted to another event of the add-on.
            moved = await w.post(event="document.changed", signed_for=target)
            assert (moved.status_code, moved.json()) == (401, {"reason": "signature"})
            # The profile of providers (id, timestamp, body) binds no event.
            assert (await w.post(signed_for=None)).status_code == 401  # noqa: PLR2004
            assert (await w.post(signed_for="crm-standin/document.added")).status_code == 401  # noqa: PLR2004
            wrong = await w.post(secret=b"x" * 32)
            # Unknown and impossible names answer exactly like a wrong signature.
            for addon, event in (
                ("unknown-addon", "document.added"),
                ("Archive-Standin", "document.added"),
                ("archive-standin", "Document.Added"),
                ("archive-standin", "document.added%0A%7B"),
                ("a" * 54, "document.added"),
            ):
                other = await w.http.post(
                    f"/links/{addon}/events/{event}",
                    content=b"{}",
                    headers=sign(b"{}", msg_id="m-9", timestamp=time.time(), secret=SECRET),
                )
                assert (other.status_code, other.json(), other.headers["cache-control"]) == (
                    wrong.status_code,
                    wrong.json(),
                    wrong.headers["cache-control"],
                ), (addon, event)
            assert await w.held() == []
            assert await w.events() == []
            assert (await w.post()).json()["status"] == "accepted"

    run(body())


def test_a_repeated_delivery_leaves_one_row_and_gets_the_same_answer(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """Review finding 8 c: within the tolerance of the timestamp a signed
    delivery can be sent again; what it left behind does not multiply."""

    async def body() -> None:
        async with world(dsn, tmp_path, evaluator) as w:
            await w.subscribe(NOTE_FLOW)
            refused = [await w.post(event="document.deleted") for _ in range(3)]
            assert {(a.status_code, a.json()["reason"]) for a in refused} == {
                (403, "undeclared_event")
            }
            violating = [await w.post({"doc_id": "A-12", "title": "x"}, msg_id="m-2") for _ in "12"]
            assert {(a.status_code, a.json()["status"]) for a in violating} == {
                (202, "quarantined")
            }
            assert sorted((h["state"], h["message_id"]) for h in await w.held()) == [
                ("quarantined", "m-2"),
                ("refused", "m-1"),
            ]
            # Another delivery is another row; an id of another add-on is its own.
            assert (await w.post({"doc_id": "B", "title": "x"}, msg_id="m-3")).status_code == 202  # noqa: PLR2004
            assert len(await w.held()) == 3  # noqa: PLR2004
            # Past the window the id is new again (a row older than the tolerance).
            await w.r.env.pool.execute(
                "UPDATE flow_api.link_events SET received_at = received_at - interval '11 minutes'"
                " WHERE message_id = 'm-2'"
            )
            again = await w.post({"doc_id": "A-12", "title": "x"}, msg_id="m-2")
            assert again.json()["status"] == "quarantined"
            assert len(await w.held()) == 4  # noqa: PLR2004

    run(body())


def test_a_long_place_with_foreign_keys_is_quarantined_not_an_error(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """Review finding 8 e: the place of a schema violation names keys of the
    event data; what is kept is cut by octets, as the table counts."""

    async def body() -> None:
        async with world(dsn, tmp_path, evaluator) as w:
            nested = copy.deepcopy(ARCHIVE)
            nested["events"][1]["data_schema"] = {
                "type": "object",
                "additionalProperties": {
                    "type": "object",
                    "additionalProperties": {"type": "integer"},
                },
            }
            write_addon(w.addons, "archive-standin", nested, version="1.2.1")
            assert await w.links.scan(w.addons) == {"proposed": 1, "unchanged": 1}
            await _approve(w.links, "archive-standin")
            event = {
                "specversion": "1.0",
                "id": "e-1",
                "source": ARCHIVE["source"],
                "type": "document.changed",
                "data": {"ä" * 400: {"ö" * 400: "no integer"}},
            }
            answer = await w.post(event, event="document.changed")
            assert (answer.status_code, answer.json()) == (202, {"status": "quarantined"})
            (row,) = await w.held()
            assert (row["state"], row["reason"]) == ("quarantined", "schema")
            assert row["detail"].startswith("ääää")
            assert len(row["detail"].encode()) <= 1024  # noqa: PLR2004
            # A message id of many octets is cut the same way.
            raw = json.dumps(event).encode()
            signed = sign(
                raw,
                msg_id="ü" * 200,
                timestamp=time.time(),
                secret=SECRET,
                bound="archive-standin/document.changed",
            )
            long_id = await w.http.post(
                "/links/archive-standin/events/document.changed",
                content=raw,
                headers={k.encode(): v.encode("latin-1") for k, v in signed.items()},
            )
            assert long_id.status_code == 202, long_id.text  # noqa: PLR2004
            assert len(await w.held()) == 2  # noqa: PLR2004
            assert link_receiver.octets("aä" * 3, 4) == "aäa"
            assert link_receiver.octets("ää", 3) == "ä"  # never inside a character
            assert link_receiver.octets("abc", 8) == "abc"

    run(body())


def test_a_wrong_signature_does_not_make_the_receiver_ask_again_at_once() -> None:
    """Review finding 8 a: every unsigned request dropped the kept secret
    and so cost a call to flow-control and two reads of the secret store."""

    async def body() -> None:
        calls: list[str] = []
        fail = False

        def control(request: httpx.Request) -> httpx.Response:
            calls.append(json.loads(request.content)["addon"])
            if fail:
                return httpx.Response(503)
            return httpx.Response(200, json={"secrets": [base64.b64encode(SECRET).decode()]})

        now = [1000.0]
        async with httpx.AsyncClient(transport=httpx.MockTransport(control)) as http:
            relay = SecretRelay(http, "https://control", clock=lambda: now[0])
            assert await relay("archive-standin") == (SECRET,)
            for _ in range(50):
                relay.forget("archive-standin")  # what a wrong signature does
                assert await relay("archive-standin") == (SECRET,)
            assert len(calls) == 1
            # After the minimum interval a wrong signature refreshes once.
            now[0] += relay.min_refresh_s + 0.1
            relay.forget("archive-standin")
            assert await relay("archive-standin") == (SECRET,)
            relay.forget("archive-standin")
            assert await relay("archive-standin") == (SECRET,)
            assert len(calls) == 2  # noqa: PLR2004
            # No answer of flow-control is kept for the interval as well.
            fail = True
            for _ in range(20):
                assert await relay("other-addon") == ()
            assert calls.count("other-addon") == 1
            now[0] += relay.min_refresh_s + 0.1
            assert await relay("other-addon") == ()
            assert calls.count("other-addon") == 2  # noqa: PLR2004
            # Names nobody knows do not grow the memory without bound.
            fail = False
            for index in range(SecretRelay.KEPT_MAX + 50):
                await relay(f"addon-{index}")
            assert len(relay._kept) <= SecretRelay.KEPT_MAX  # noqa: SLF001

    run(body())
