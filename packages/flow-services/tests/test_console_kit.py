"""Kit 0.4.1 in the frame of the console (PLT-83, PLT-24, PLT-25, FLO-02; ADR 0148).

Every page flow-api serves carries the version stamp and the stylesheet of the
vendored kit, the served kit files are the wheel's own bytes, the brand link
is named by its visible text (``contract/shell/shell.md`` section 4, WCAG
2.5.3), and flow-api's own pages (help, specimen) are built from the kit's
macros.
"""

from __future__ import annotations

import hashlib
import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from papaia_kit import contract_dir, ui_dist_dir
from papaia_kit.ui.specimen import specimen_body
from test_console import Rig, _env, run

from papaia_flow_definition.schema import WORKFLOW_ICONS
from papaia_flow_services import console_shell
from papaia_flow_services.console import ConsoleConfig, ConsoleConfigError, config_from_env

KIT = "0.4.1"
CSS = f"/_kit/{KIT}/css/papaia-kit.css"
# Every page of ui/pages.yaml that flow-api renders, with an id where the path has one.
PAGE_PATHS = (
    *console_shell.PAGES,
    "/runs/7",
    "/tasks/approvals/approval-1",
    "/tasks/runs/7",
    "/forms/leave-request",
)
SERVED_FOLDERS = {"css": ".css", "js": ".js", "icons": ".svg", "fonts": ".woff2"}


def _main(html: str) -> str:
    return html.split('<main id="pk-main" tabindex="-1">', 1)[1].split("</main>", 1)[0]


def _brand_link(html: str) -> tuple[str, str]:
    """The accessible name and the visible text of the brand link."""
    zone = html.split('data-pk-zone="brand">', 1)[1].split("</a>", 1)[0]
    label = re.search(r'aria-label="([^"]*)"', zone)
    assert label is not None
    visible = " ".join(re.sub(r"<[^>]+>", " ", zone.split(">", 1)[1]).split())
    return label.group(1), visible


class _LabelledControls(HTMLParser):
    """Links, buttons and summaries with ``aria-label`` and their visible text.

    Text inside ``aria-hidden`` elements and the kit's ``pk-sr-only`` is not
    visible; it is left out as axe leaves it out.
    """

    CONTROLS = frozenset({"a", "button", "summary"})
    VOID = frozenset({"img", "input", "br", "hr", "meta", "link", "source", "use"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[str, str]] = []
        self._stack: list[tuple[str, bool]] = []
        self._open: list[tuple[int, str, list[str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        hidden = (
            values.get("aria-hidden") == "true"
            or "pk-sr-only" in (values.get("class") or "").split()
            or any(h for _, h in self._stack)
        )
        if tag in self.VOID:
            return
        self._stack.append((tag, hidden))
        if tag in self.CONTROLS and values.get("aria-label"):
            self._open.append((len(self._stack), str(values["aria-label"]), []))

    def handle_endtag(self, tag: str) -> None:
        if tag in self.VOID or not self._stack:
            return
        depth = len(self._stack)
        if self._open and self._open[-1][0] == depth:
            _, label, parts = self._open.pop()
            self.found.append((label, " ".join(" ".join(parts).split())))
        self._stack.pop()

    def handle_data(self, data: str) -> None:
        if self._stack and self._stack[-1][1]:
            return
        for _, _, parts in self._open:
            parts.append(data)


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


def _label_mismatches(html: str) -> list[tuple[str, str]]:
    """Controls whose accessible name does not contain their visible text
    (axe ``label-content-name-mismatch``)."""
    parser = _LabelledControls()
    parser.feed(html)
    return [
        (label, visible)
        for label, visible in parser.found
        if _plain(visible) and _plain(visible) not in _plain(label)
    ]


def _with_catalog(r: Rig, tmp_path: Path, branding: dict[str, str]) -> None:
    reference = json.loads(
        (contract_dir() / "shell" / "inputs" / "rs-anna-de-light.json").read_text("utf-8")
    )
    catalog = reference["catalog"] | {"branding": branding}
    path = tmp_path / "platform" / "services.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(catalog), "utf-8")
    r.console.config = ConsoleConfig(**{**r.console.config.__dict__, "catalog_path": path})


# -- version stamp and kit files ------------------------------------------------------


def test_every_page_carries_the_stamp_and_the_stylesheet_of_the_kit(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        for path in PAGE_PATHS:
            page = await r.browser.get(path, headers={"accept-language": "de"})
            assert page.status_code == 200, path  # noqa: PLR2004
            assert f'<meta name="papaia-kit" content="{KIT}">' in page.text, path
            assert f'<link rel="stylesheet" href="{CSS}">' in page.text, path
            # Every kit path names the vendored release, never another one.
            assert set(re.findall(r"/_kit/(\d+\.\d+\.\d+)/", page.text)) == {KIT}, path

    run(tmp_path, scenario)


def test_the_page_without_access_carries_the_stamp_of_the_vendored_kit(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in("carla", return_to="/")
        page = await r.browser.get("/", headers={"accept-language": "de"})
        assert page.status_code == 403  # noqa: PLR2004
        assert f'<meta name="papaia-kit" content="{KIT}">' in page.text
        assert f'<link rel="stylesheet" href="{CSS}">' in page.text

    run(tmp_path, scenario)


def test_served_kit_files_equal_the_wheel_by_checksum(tmp_path: Path) -> None:
    """PLT-24-A2, FLO-02-A1: no value of a kit variable changes on the way."""
    sums = {
        name: digest
        for digest, name in (
            line.split("  ", 1)
            for line in (ui_dist_dir() / "SHA256SUMS").read_text("utf-8").splitlines()
            if line
        )
    }
    wanted = sorted(
        name
        for name in sums
        if "/" in name
        and name.split("/", 1)[0] in SERVED_FOLDERS
        and name.endswith(SERVED_FOLDERS[name.split("/", 1)[0]])
    )
    assert {"css/papaia-kit.css", "css/tokens.css", "js/shell.js", "icons/sprite.svg"} <= set(
        wanted
    )

    async def scenario(r: Rig) -> None:
        for name in wanted:
            answer = await r.browser.get(f"/_kit/{KIT}/{name}")
            assert answer.status_code == 200, name  # noqa: PLR2004
            assert hashlib.sha256(answer.content).hexdigest() == sums[name], name

    run(tmp_path, scenario)


def test_specimen_is_served_from_the_vendored_kit(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        for lang in ("de", "en"):
            page = await r.browser.get("/_kit/specimen", headers={"accept-language": lang})
            assert page.status_code == 200  # noqa: PLR2004
            assert f'<meta name="papaia-kit" content="{KIT}">' in page.text
            assert _main(page.text) == str(specimen_body(lang))

    run(tmp_path, scenario)


# -- brand (contract/shell/shell.md section 4) -----------------------------------------


@pytest.mark.parametrize(
    ("branding", "lang", "label"),
    [
        (
            {"name": "Musterfirma", "suffix": "Testinstallation"},
            "de",
            "Musterfirma Testinstallation, Übersicht",
        ),
        ({"name": "Musterfirma"}, "de", "Musterfirma, Übersicht"),
        (
            {"name": "Musterfirma", "suffix": "Testinstallation"},
            "en",
            "Musterfirma Testinstallation, overview",
        ),
    ],
)
def test_brand_link_is_named_by_its_visible_text_with_a_catalog(
    tmp_path: Path, branding: dict[str, str], lang: str, label: str
) -> None:
    async def scenario(r: Rig) -> None:
        _with_catalog(r, tmp_path, branding)
        await r.sign_in(return_to="/")
        html = (await r.browser.get("/", headers={"accept-language": lang})).text
        name, visible = _brand_link(html)
        assert name == label
        assert name.startswith(visible)

    run(tmp_path, scenario)


@pytest.mark.parametrize(
    ("env", "label"),
    [
        ({}, "papaia, Übersicht"),
        ({"FLOW_INSTALLATION_NAME": "Musterfirma"}, "Musterfirma, Übersicht"),
        (
            {
                "FLOW_INSTALLATION_NAME": "Musterfirma",
                "FLOW_INSTALLATION_SUFFIX": "Testinstallation",
            },
            "Musterfirma Testinstallation, Übersicht",
        ),
    ],
)
def test_brand_link_of_flow_standalone_is_named_by_its_visible_text(
    tmp_path: Path, env: dict[str, str], label: str
) -> None:
    """Without a catalog the brand is the installation's own and links to ``/``."""
    config = config_from_env(_env(tmp_path, **env))
    assert config is not None

    async def scenario(r: Rig) -> None:
        r.console.config = ConsoleConfig(
            **{
                **r.console.config.__dict__,
                "installation": config.installation,
                "installation_suffix": config.installation_suffix,
            }
        )
        await r.sign_in(return_to="/")
        html = (await r.browser.get("/", headers={"accept-language": "de"})).text
        zone = html.split('data-pk-zone="brand">', 1)[1].split("</a>", 1)[0]
        assert 'href="/"' in zone
        name, visible = _brand_link(html)
        assert name == label
        assert name.startswith(visible)

    run(tmp_path, scenario)


@pytest.mark.parametrize("value", ["x" * 61, "a\tb", " "])
def test_installation_suffix_is_checked(tmp_path: Path, value: str) -> None:
    with pytest.raises(ConsoleConfigError, match="FLOW_INSTALLATION_SUFFIX"):
        config_from_env(_env(tmp_path, FLOW_INSTALLATION_SUFFIX=value))


def test_no_page_names_a_control_other_than_by_its_visible_text(tmp_path: Path) -> None:
    """axe ``label-content-name-mismatch`` on every page, with and without suffix."""

    async def scenario(r: Rig) -> None:
        _with_catalog(r, tmp_path, {"name": "Musterfirma", "suffix": "Testinstallation"})
        await r.sign_in(return_to="/")
        for lang in ("de", "en"):
            for path in PAGE_PATHS:
                html = (await r.browser.get(path, headers={"accept-language": lang})).text
                assert _label_mismatches(html) == [], (lang, path)

    run(tmp_path, scenario)


def test_label_check_finds_a_name_that_does_not_hold_the_visible_text() -> None:
    bad = (
        '<a aria-label="Musterfirma, Übersicht" href="/">'
        "<span>Musterfirma</span> <span>Test</span></a>"
    )
    good = (
        '<a aria-label="Musterfirma Test, Übersicht" href="/"><span>Musterfirma</span>'
        '<svg aria-hidden="true"><text>x</text></svg> <span>Test</span></a>'
    )
    assert _label_mismatches(bad) == [("Musterfirma, Übersicht", "Musterfirma Test")]
    assert _label_mismatches(good) == []


# -- flow-api's own pages from the kit's macros -----------------------------------------


def test_help_is_built_from_the_kit_macros(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        main = _main((await r.browser.get("/help", headers={"accept-language": "de"})).text)
        assert '<p class="pk-lead">' in main
        assert '<section aria-labelledby="flow-help-terms">' in main
        assert '<div class="pk-section-head">' in main
        assert '<dl class="pk-dl">' in main
        assert "<dt>Ablauf</dt>" in main
        assert '<a href="/?welcome=1">Begrüßung erneut zeigen</a>' in main

    run(tmp_path, scenario)


def test_help_renders_through_an_environment_extended_by_the_kit() -> None:
    env = console_shell.environment()
    assert env.autoescape
    assert "pk_ui" in env.globals
    assert env.get_template("pk/components.html") is not None
    html = str(console_shell.help_content("en", "<b>IT</b>"))
    assert "&lt;b&gt;IT&lt;/b&gt;" in html
    assert "<b>" not in html


# -- page header and help from the kit's patterns (FLOW-047) -----------------------------


def _header(html: str) -> str:
    return html.split('data-pk-zone="page-header">', 1)[1].split("</header>", 1)[0]


def test_library_offers_a_new_workflow_as_the_one_primary_action_to_an_author(
    tmp_path: Path,
) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        for path in PAGE_PATHS:
            html = (await r.browser.get(path, headers={"accept-language": "de"})).text
            primary = re.findall(
                r'<a class="pk-btn" data-pk-variant="primary"[^>]*>', _header(html)
            )
            assert len(primary) == (1 if path == "/workflows" else 0), path
        html = (await r.browser.get("/workflows", headers={"accept-language": "en"})).text
        assert (
            '<a class="pk-btn" data-pk-variant="primary" href="/workflows/new">New workflow</a>'
            in _header(html)
        )

    run(tmp_path, scenario)


def test_library_offers_no_new_workflow_to_a_person_who_cannot_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import console_issuer  # noqa: PLC0415 - the shared issuer of the console tests

    monkeypatch.setitem(
        console_issuer.PERSONS,
        "ben",
        console_issuer.Person("u-ben", "Ben Becker", ("flow-member",)),
    )

    async def scenario(r: Rig) -> None:
        await r.sign_in("ben", return_to="/")
        html = (await r.browser.get("/workflows", headers={"accept-language": "de"})).text
        assert 'data-pk-variant="primary"' not in _header(html)

    run(tmp_path, scenario)


def test_help_shows_its_sections_as_cards(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        main = _main((await r.browser.get("/help", headers={"accept-language": "de"})).text)
        cards = re.findall(r'<article class="pk-card" aria-labelledby="([a-z-]+)">', main)
        assert cards == ["flow-help-glossary", "flow-help-contact", "flow-help-welcome"]
        assert main.index('<dl class="pk-dl">') > main.index('id="flow-help-glossary"')
        assert '<div class="pk-grid" data-pk-min="md">' in main
        assert ">Ansprechstelle</h3>" in main
        assert "IT-Service" in main or "Ansprechstelle nicht hinterlegt." in main

    run(tmp_path, scenario)


def test_the_help_page_explains_flows_words_as_the_overview_does() -> None:
    # One glossary in Flow: the help page and the overview say the same, never
    # a definition that only repeats the word.
    for lang, expected in (
        ("de", "Die Beschreibung eines Vorgangs, der sich wiederholt"),
        ("en", "The description of a recurring process"),
    ):
        main = str(console_shell.help_content(lang, ""))
        assert expected in main, lang
        assert "Gegenstand von Flow" not in main


def test_every_symbol_of_a_workflow_is_drawn_in_the_sprite_of_the_kit() -> None:
    sprite = (ui_dist_dir() / "icons" / "sprite.svg").read_text("utf-8")
    drawn = set(re.findall(r'id="pk-icon-([a-z0-9-]+)"', sprite))
    assert set(WORKFLOW_ICONS) <= drawn, sorted(set(WORKFLOW_ICONS) - drawn)
