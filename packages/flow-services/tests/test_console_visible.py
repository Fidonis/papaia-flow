"""Visible defects of the console pages (FLOW-051; FLO-02, FLO-03, FLO-08, FLO-11).

The navigation marks the page a run or a task belongs to, flow-api's own
pages carry the console's script for the label of the appearance button, the
library filters by the kind of trigger the console offers as a choice, and
the run, the run list and the approval name the workflow by its title.
No database: the stores are stand-ins.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_console import BUNDLE, Rig, run

from papaia_flow_interpreter.planner import trigger_kind
from papaia_flow_services import console_shell, library
from papaia_flow_services.api import FlowApi
from papaia_flow_services.library import Query

# -- navigation --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "current"),
    [
        ("/", "/"),
        ("/workflows", "/workflows"),
        ("/workflows/leave-request/versions", "/workflows"),
        # A run belongs to the run list, which has its own entry (FLOW-052).
        ("/runs", "/runs"),
        ("/runs/7", "/runs"),
        ("/tasks", "/tasks"),
        ("/tasks/approvals/1", "/tasks"),
        ("/tasks/runs/7", "/tasks"),
        ("/tasks/releases/3", "/tasks"),
        ("/forms/leave-request", "/forms"),
        # Help is in the account menu: no entry of the navigation is marked.
        ("/help", "/help"),
        ("/no-such-page", "/"),
    ],
)
def test_navigation_marks_the_page_a_path_belongs_to(path: str, current: str) -> None:
    assert console_shell.nav_current(path) == current


def _nav_current(html: str) -> list[str]:
    nav = html.split('<nav class="pk-nav"', 1)[1].split("</nav>", 1)[0]
    return re.findall(r'<a href="([^"]+)" aria-current="page"', nav)


def test_a_run_page_marks_the_run_list_and_not_the_overview(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        run_page = (await r.browser.get("/runs/7", headers={"accept-language": "de"})).text
        assert _nav_current(run_page) == ["/runs"]
        # The heading names the run (FL-07).
        assert re.search(r"<h1[^>]*>\s*Lauf 7\s*</h1>", run_page), run_page[:2000]
        run_list = (await r.browser.get("/runs", headers={"accept-language": "de"})).text
        assert _nav_current(run_list) == ["/runs"]
        task = (await r.browser.get("/tasks/approvals/1", headers={"accept-language": "de"})).text
        assert _nav_current(task) == ["/tasks"]
        overview = (await r.browser.get("/", headers={"accept-language": "de"})).text
        assert _nav_current(overview) == ["/"]

    run(tmp_path, scenario)


# -- appearance button on flow-api's own pages ------------------------------------------


def test_help_loads_the_console_script_without_its_mount_point(tmp_path: Path) -> None:
    """The console's script names the appearance button by the appearance it
    switches to, also when the person follows the system (FLOW-051). The
    specimen stays the kit's reference content as it is."""

    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        html = (await r.browser.get("/help", headers={"accept-language": "de"})).text
        assert html.count(BUNDLE) == 1
        assert 'id="flow-console"' not in html
        specimen = (await r.browser.get("/_kit/specimen", headers={"accept-language": "de"})).text
        assert BUNDLE not in specimen

    run(tmp_path, scenario)


def test_the_script_of_the_bundle_is_only_its_checked_entry() -> None:
    bundle = console_shell.ConsoleBundle("assets/index-abc123.js", ("assets/index-1.css",))
    assert str(console_shell.bundle_script(bundle)) == BUNDLE
    with pytest.raises(ValueError, match="entry"):
        console_shell.bundle_script(console_shell.ConsoleBundle("https://x/a.js"))


# -- library: the kind of a trigger ------------------------------------------------------


@pytest.mark.parametrize(
    ("trigger", "kind"),
    [
        ("manual@1", "manual"),
        ("form@1", "form"),
        ("form", "form"),
        ("api@1", "module"),
        ("mcp@1", "module"),
        ("schedule/cron@1", "schedule"),
        ("webhook/receive@1", "webhook"),
        ("workflow@1", "event"),
        ("paperless/document_added@1", "event"),
    ],
)
def test_the_kind_of_a_trigger_follows_the_run_identity(trigger: str, kind: str) -> None:
    # The library filters by the trigger of the run identity of the planner.
    assert trigger_kind(trigger) == kind


def _entry(*triggers: str) -> dict[str, Any]:
    return {
        "title": "Wochenübersicht",
        "description": "",
        "status": "draft",
        "triggers": list(triggers),
        "folder": "/",
    }


@pytest.mark.parametrize(
    ("triggers", "wanted", "hit"),
    [
        (("schedule/cron@1",), "schedule", True),
        (("schedule/cron@1",), "schedule/cron@1", True),
        (("schedule/cron@1",), "form", False),
        (("mcp@1", "form@1"), "module", True),
        (("paperless/document_added@1",), "event", True),
        (("manual@1",), "event", False),
    ],
)
def test_the_trigger_filter_takes_the_kinds_the_console_offers(
    triggers: tuple[str, ...], wanted: str, hit: bool
) -> None:
    assert library.matches(_entry(*triggers), Query(trigger=wanted)) is hit


def test_the_trigger_kinds_are_accepted_by_the_checked_query() -> None:
    for kind in library.TRIGGER_KINDS:
        assert library.parse_query({"trigger": kind}).trigger == kind


# -- workflow titles ---------------------------------------------------------------------

TITLED = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: leave-request
  title: Urlaubsantrag
  folder: personal
spec:
  triggers: []
  steps: []
"""


def test_the_title_of_a_definition() -> None:
    assert library.title_of(TITLED) == "Urlaubsantrag"
    assert library.title_of(TITLED.replace("  title: Urlaubsantrag\n", "")) is None
    assert library.title_of(TITLED.replace("Urlaubsantrag", "'   '")) is None
    assert library.title_of("metadata: [") is None
    long = library.title_of(TITLED.replace("Urlaubsantrag", "A" * 300))
    assert long is not None
    assert len(long) == library.TITLE_MAX


class _Deployments:
    def __init__(self) -> None:
        self.asked: list[str] = []

    async def by_digest(self, digest: str, *, active: bool = False) -> dict[str, Any] | None:
        self.asked.append(digest)
        if digest == "sha256:a":
            return {"definition": TITLED}
        if digest == "sha256:b":
            return {"definition": TITLED.replace("  title: Urlaubsantrag\n", "")}
        return None


def test_titles_are_read_once_per_deployment() -> None:
    store = _Deployments()
    api: Any = SimpleNamespace(deployments=store)
    titles = asyncio.run(
        FlowApi._workflow_titles(  # noqa: SLF001 - the helper of the read routes
            api, ["sha256:a", "sha256:b", "sha256:a", "sha256:c", ""]
        )
    )
    assert titles == {"sha256:a": "Urlaubsantrag"}
    assert store.asked == ["sha256:a", "sha256:b", "sha256:c"]
