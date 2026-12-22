"""The kit frame around the console, rendered by flow-api (FLO-02, PLT-24, PLT-25, PLT-27, PLT-28;
ADR 0148).

The sign-in rig of ``test_console`` plays the identity provider. Every page is
the kit's shell with the console's bundle (or flow-api's own content) in
``main``; stylesheet, script, symbols and fonts come from the vendored kit.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import papaia_kit
import pytest
import yaml
from markupsafe import Markup
from papaia_kit import contract_dir, ui_dist_dir
from papaia_kit.ui.glossary import load_glossary
from papaia_kit.ui.pages import load_part
from papaia_kit.ui.shell import parse_shell_input
from papaia_kit.ui.shell_normalize import normalize_shell
from test_console import BUNDLE, URL, Rig, run

from papaia_flow_services import console, console_shell
from papaia_flow_services.console import SESSION_COOKIE

REPO = Path(__file__).resolve().parents[3]
KIT = papaia_kit.__version__
CSS = f"/_kit/{KIT}/css/papaia-kit.css"
FORM = {"content-type": "application/x-www-form-urlencoded", "origin": URL}
TERMS = ("Ablauf", "Schritt", "Baustein", "Auslöser", "Verbindung", "Lauf", "Freigabe")
TERMS_EN = ("Workflow", "Step", "Building block", "Trigger", "Connection", "Run", "Approval")


async def _csrf(r: Rig) -> str:
    return str((await r.browser.get("/auth/session")).json()["csrf"])


async def _post(r: Rig, path: str, fields: dict[str, str], **headers: str) -> Any:
    body = "&".join(f"{k}={v}" for k, v in fields.items())
    return await r.browser.post(path, content=body, headers=FORM | headers)


# -- the frame ----------------------------------------------------------------------


def test_page_is_the_kit_shell_with_the_console_in_main(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        page = await r.browser.get("/", headers={"accept-language": "de"})
        assert page.status_code == 200  # noqa: PLR2004
        html = page.text
        # System appearance and the browser's language until the person chooses.
        assert html.startswith('<!doctype html>\n<html lang="de">')
        assert f'<meta name="papaia-kit" content="{KIT}">' in html
        assert f'<link rel="stylesheet" href="{CSS}">' in html
        assert f'<script src="/_kit/{KIT}/js/shell.js" defer></script>' in html
        assert "<title>Übersicht – Flow – papaia</title>" in html
        assert html.count("<h1>") == 1
        assert "<h1>Übersicht</h1>" in html
        main = html.split('<main id="pk-main" tabindex="-1">')[1].split("</main>")[0]
        assert '<div id="flow-console"' in main
        assert BUNDLE in main
        # The account menu: Sprache, Hilfe, Abmelden; standalone without Mein Bereich.
        assert 'action="/_kit/language"' in html and 'action="/auth/logout"' in html
        csrf = await _csrf(r)
        assert f'name="pk_csrf" value="{csrf}"' in html
        assert "Kontomenü für Anna Albrecht" in html

    run(tmp_path, scenario)


def test_english_browser_gets_the_english_frame(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        page = await r.browser.get("/", headers={"accept-language": "en-GB,en;q=0.9,de;q=0.5"})
        assert page.text.startswith('<!doctype html>\n<html lang="en">')
        assert "<h1>Overview</h1>" in page.text
        assert "Sign out" in page.text

    run(tmp_path, scenario)


def test_kit_files_come_from_the_vendored_kit_unchanged(tmp_path: Path) -> None:
    """FLO-02-A1, PLT-24-A2: the console's tokens are the kit's own file."""

    async def scenario(r: Rig) -> None:
        css = await r.browser.get(CSS)
        assert css.status_code == 200  # noqa: PLR2004
        assert css.content == (ui_dist_dir() / "css" / "papaia-kit.css").read_bytes()
        assert css.headers["content-type"].startswith("text/css")
        assert "immutable" in css.headers["cache-control"]
        for folder, name in (("js", "shell.js"), ("icons", "sprite.svg")):
            answer = await r.browser.get(f"/_kit/{KIT}/{folder}/{name}")
            assert answer.status_code == 200  # noqa: PLR2004
            assert answer.content == (ui_dist_dir() / folder / name).read_bytes()
        font = next((ui_dist_dir() / "fonts").glob("*.woff2"))
        answer = await r.browser.get(f"/_kit/{KIT}/fonts/{font.name}")
        assert answer.headers["content-type"] == "font/woff2"
        for bad in (
            "/_kit/0.0.1/css/papaia-kit.css",
            f"/_kit/{KIT}/css/missing.css",
            f"/_kit/{KIT}/fonts/LICENSE-OFL-1.1-Manrope.txt",
            f"/_kit/{KIT}/mail/notification.html.j2",
            f"/_kit/{KIT}/css/..%2F..%2FSHA256SUMS",
            f"/_kit/{KIT}/css/.hidden.css",
            "/_kit/other",
        ):
            assert (await r.browser.get(bad)).status_code == 404, bad  # noqa: PLR2004

    run(tmp_path, scenario)


def test_console_sources_define_no_kit_token_and_no_literal_values() -> None:
    """FLO-02-A1, PLT-24-A2: no own copy of a token, no colour, radius or font of its own."""
    sources = [p for p in (REPO / "apps" / "console").rglob("*") if p.is_file()]
    checked = [
        p
        for p in sources
        if p.suffix in {".css", ".ts", ".tsx", ".html"}
        and not {"node_modules", "dist", "test-results", "playwright-report"} & set(p.parts)
    ]
    assert checked
    literal = re.compile(
        r"--pk-[a-z0-9-]+\s*:|#[0-9a-fA-F]{3,8}\b(?![\w-])|\brgba?\(|\bhsla?\(|\boklch\(|"
        r"border-radius\s*:|font-family\s*:"
    )
    found = {
        str(p.relative_to(REPO)): literal.findall(p.read_text("utf-8"))
        for p in checked
        if literal.search(p.read_text("utf-8"))
    }
    assert found == {}


def test_page_with_a_catalog_shows_the_modules_of_the_person(tmp_path: Path) -> None:
    """FLO-02-A2, FLO-02-A4: switcher and brand from the platform catalog."""
    reference = json.loads(
        (contract_dir() / "shell" / "inputs" / "rs-anna-de-light.json").read_text("utf-8")
    )
    catalog = tmp_path / "platform" / "services.json"
    catalog.parent.mkdir()
    catalog.write_text(json.dumps(reference["catalog"]), "utf-8")

    async def scenario(r: Rig) -> None:
        r.console.config = r.console.config.__class__(
            **{**r.console.config.__dict__, "catalog_path": catalog}
        )
        await r.sign_in(return_to="/")
        html = (await r.browser.get("/", headers={"accept-language": "de"})).text
        switcher = html.split('data-pk-zone="switcher"')[1].split("</details>")[0]
        titles = re.findall(r'<span class="pk-label">([^<]+)</span>', switcher)
        assert "Flow" in titles and "Studio" in titles
        assert "Manager" not in titles
        assert 'aria-current="page"' in switcher
        # Each entry leads straight to the other module; its session spares the sign-in.
        studio = next(e for e in reference["catalog"]["services"] if e["id"] == "studio")
        assert f'href="{studio["ui"][0]["public_url"]}' in switcher
        branding = reference["catalog"]["branding"]
        assert f'<span class="pk-brand-name">{branding["name"]}</span>' in html

    run(tmp_path, scenario)


def _with_catalog(r: Rig, catalog: Path) -> None:
    for replica in r.replicas:
        replica.config = replica.config.__class__(
            **{**replica.config.__dict__, "catalog_path": catalog}
        )


def _write_catalog(path: Path, data: dict[str, Any]) -> None:
    """As the core writes it: a new file renamed over the old one."""
    fresh = path.with_suffix(".new")
    fresh.write_text(json.dumps(data), "utf-8")
    fresh.replace(path)


def _reference_catalog(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    reference = json.loads(
        (contract_dir() / "shell" / "inputs" / "rs-anna-de-light.json").read_text("utf-8")
    )
    catalog = tmp_path / "platform" / "services.json"
    catalog.parent.mkdir()
    _write_catalog(catalog, reference["catalog"])
    return catalog, reference["catalog"]


def test_a_brand_changed_in_the_manager_shows_after_reload(tmp_path: Path) -> None:
    """FLO-02-A4, PLT-28-A4: name and suffix from the catalog on every page,
    without a restart of or an intervention in Flow."""
    catalog, data = _reference_catalog(tmp_path)

    async def scenario(r: Rig) -> None:
        _with_catalog(r, catalog)
        await r.sign_in(return_to="/")
        html = (await r.browser.get("/", headers={"accept-language": "de"})).text
        assert '<span class="pk-brand-name">Musterfirma</span>' in html
        changed = data | {"branding": data["branding"] | {"name": "Beispiel AG", "suffix": "Prod"}}
        _write_catalog(catalog, changed)
        html = (await r.browser.get("/", headers={"accept-language": "de"})).text
        assert '<span class="pk-brand-name">Beispiel AG</span>' in html
        assert "Musterfirma" not in html.split('data-pk-zone="brand"')[1].split("</div>")[0]
        assert "<title>Übersicht – Flow – Beispiel AG</title>" in html

    run(tmp_path, scenario)


def test_the_brand_logo_is_served_from_the_console_after_the_digest_check(
    tmp_path: Path,
) -> None:
    """Platform services 2.1: each module serves ``platform/brand-logo``
    under ``/_kit/brand/logo`` and checks its digest."""
    catalog, data = _reference_catalog(tmp_path)
    logo = (contract_dir() / "shell" / "inputs" / "branding" / "logo.svg").read_bytes()
    (catalog.parent / "brand-logo").write_bytes(logo)

    async def scenario(r: Rig) -> None:
        _with_catalog(r, catalog)
        await r.sign_in(return_to="/")
        html = (await r.browser.get("/")).text
        src = re.search(r'<img class="pk-brand-logo" src="([^"]+)"', html)
        assert src is not None and src.group(1).startswith("/_kit/brand/logo?v=")
        answer = await r.browser.get(src.group(1))
        assert answer.status_code == 200  # noqa: PLR2004
        assert answer.content == logo
        assert answer.headers["content-type"] == "image/svg+xml"
        assert answer.headers["content-security-policy"] == console.LOGO_POLICY
        assert answer.headers["x-content-type-options"] == "nosniff"
        # The signed-out page embeds the same logo; it loads nothing.
        out = await r.browser.get(console.SIGNED_OUT_PATH)
        assert 'class="pk-edge-logo" src="data:image/svg+xml;base64,' in out.text
        # Another file than the catalog names, or one with active content: no logo.
        (catalog.parent / "brand-logo").write_bytes(logo + b"<!-- changed -->")
        assert (await r.browser.get("/_kit/brand/logo")).status_code == 404  # noqa: PLR2004
        active = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"></svg>'
        (catalog.parent / "brand-logo").write_bytes(active)
        digest = hashlib.sha256(active).hexdigest()
        _write_catalog(catalog, data | {"branding": data["branding"] | {"logo_sha256": digest}})
        assert (await r.browser.get("/_kit/brand/logo")).status_code == 404  # noqa: PLR2004
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
        (catalog.parent / "brand-logo").write_bytes(png)
        digest = hashlib.sha256(png).hexdigest()
        _write_catalog(catalog, data | {"branding": data["branding"] | {"logo_sha256": digest}})
        answer = await r.browser.get("/_kit/brand/logo")
        assert (answer.status_code, answer.headers["content-type"]) == (200, "image/png")

    run(tmp_path, scenario)


def test_without_a_catalog_there_is_no_brand_logo(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        assert (await r.browser.get("/_kit/brand/logo")).status_code == 404  # noqa: PLR2004

    run(tmp_path, scenario)


def test_person_without_a_flow_role_gets_the_frame_with_no_access(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in("carla", return_to="/")
        page = await r.browser.get("/", headers={"accept-language": "de"})
        assert page.status_code == 403  # noqa: PLR2004
        assert "<h1>Kein Zugang</h1>" in page.text
        assert "<title>Kein Zugang – Flow – papaia</title>" in page.text

    run(tmp_path, scenario)


# -- preferences without flash ------------------------------------------------------


def test_dark_appearance_is_in_the_first_byte_of_the_next_page(tmp_path: Path) -> None:
    """PLT-28 (Flow part): the server renders data-theme; no script decides it."""

    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        csrf = await _csrf(r)
        done = await _post(
            r, "/_kit/appearance", {"pk_csrf": csrf, "appearance": "dark"}, referer=URL + "/help"
        )
        assert done.status_code == 303  # noqa: PLR2004
        assert done.headers["location"] == "/help"
        page = await r.browser.get("/help", headers={"accept-language": "de"})
        assert page.text.startswith('<!doctype html>\n<html lang="de" data-theme="dark">')
        assert 'name="appearance" value="light"' in page.text  # the switch back
        # No value of the preference reaches browser storage or a lasting cookie.
        assert not [c for c in done.headers.get_list("set-cookie") if "dark" in c]

    run(tmp_path, scenario)


def test_language_choice_wins_over_the_browser_and_browser_returns_to_it(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        csrf = await _csrf(r)
        en = await _post(r, "/_kit/language", {"pk_csrf": csrf, "language": "en"})
        assert en.status_code == 303  # noqa: PLR2004
        assert en.headers["location"] == "/"
        page = await r.browser.get("/", headers={"accept-language": "de"})
        assert page.text.startswith('<!doctype html>\n<html lang="en">')
        assert re.search(r'value="en" aria-current="true"', page.text)
        await _post(r, "/_kit/language", {"pk_csrf": csrf, "language": "browser"})
        page = await r.browser.get("/", headers={"accept-language": "de"})
        assert page.text.startswith('<!doctype html>\n<html lang="de">')

    run(tmp_path, scenario)


def test_sidebar_choice_is_kept_in_its_cookie(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        csrf = await _csrf(r)
        done = await _post(r, "/_kit/sidebar", {"pk_csrf": csrf, "sidebar": "collapsed"})
        assert done.status_code == 303  # noqa: PLR2004
        [cookie] = [c for c in done.headers.get_list("set-cookie") if c.startswith("pk_sidebar=")]
        for part in ("pk_sidebar=collapsed", "HttpOnly", "Secure", "SameSite=Lax", "Path=/"):
            assert part in cookie
        # Without the domain of pk_ui the cookie stays with this host.
        assert "Domain=" not in cookie
        page = await r.browser.get("/")
        assert 'data-pk-sidebar="collapsed"' in page.text
        session = r.browser.cookies[SESSION_COOKIE]
        page = await r.browser.get(
            "/", headers={"cookie": f"{SESSION_COOKIE}={session}; pk_sidebar=wide"}
        )
        assert 'data-pk-sidebar="pinned"' in page.text

    run(tmp_path, scenario)


@pytest.mark.parametrize(
    ("fields", "headers", "status"),
    [
        ({"appearance": "dark"}, {}, 403),
        ({"pk_csrf": "wrong-token-0000000000", "appearance": "dark"}, {}, 403),
        ({"pk_csrf": "{csrf}", "appearance": "dark"}, {"origin": "https://evil.test"}, 403),
        ({"pk_csrf": "{csrf}", "appearance": "system"}, {}, 400),
        ({"pk_csrf": "{csrf}", "appearance": "dark", "extra": "1"}, {}, 400),
        ({"pk_csrf": "{csrf}"}, {}, 400),
        ({"pk_csrf": "{csrf}", "appearance": "dark&appearance=light"}, {}, 400),
    ],
)
def test_kit_forms_check_token_origin_and_values(
    tmp_path: Path, fields: dict[str, str], headers: dict[str, str], status: int
) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        csrf = await _csrf(r)
        filled = {k: v.replace("{csrf}", csrf) for k, v in fields.items()}
        answer = await _post(r, "/_kit/appearance", filled, **headers)
        assert answer.status_code == status
        page = await r.browser.get("/")
        assert "data-theme" not in page.text.split("\n")[1]

    run(tmp_path, scenario)


def test_kit_forms_need_a_session_and_a_form(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        answer = await _post(r, "/_kit/language", {"language": "en"})
        assert answer.status_code == 401  # noqa: PLR2004
        await r.sign_in(return_to="/")
        csrf = await _csrf(r)
        json_body = await r.browser.post(
            "/_kit/language",
            json={"pk_csrf": csrf, "language": "en"},
            headers={"origin": URL},
        )
        assert json_body.status_code == 400  # noqa: PLR2004
        big = await _post(r, "/_kit/language", {"pk_csrf": csrf, "language": "en" + "x" * 20000})
        assert big.status_code == 400  # noqa: PLR2004

    run(tmp_path, scenario)


@pytest.mark.parametrize(
    "referer", ["https://evil.test/x", "//evil.test/", URL + "//evil.test", "/\\evil", ""]
)
def test_kit_forms_return_only_to_a_page_of_the_console(tmp_path: Path, referer: str) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        csrf = await _csrf(r)
        done = await _post(
            r, "/_kit/sidebar", {"pk_csrf": csrf, "sidebar": "pinned"}, referer=referer
        )
        assert done.status_code == 303  # noqa: PLR2004
        assert done.headers["location"] == "/"

    run(tmp_path, scenario)


def test_sign_out_form_of_the_account_menu_ends_the_session(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        csrf = await _csrf(r)
        assert (await _post(r, "/auth/logout", {"pk_csrf": "wrong"})).status_code == 403  # noqa: PLR2004
        out = await _post(r, "/auth/logout", {"pk_csrf": csrf})
        assert out.status_code == 303  # noqa: PLR2004
        # The issuer session ended from the server: the kit's signed-out page.
        assert out.headers["location"] == "/_kit/signed-out"
        assert SESSION_COOKIE not in r.browser.cookies
        assert (await r.browser.get("/auth/session")).status_code == 401  # noqa: PLR2004
        page = await r.browser.get("/_kit/signed-out", headers={"accept-language": "de"})
        assert page.status_code == 200  # noqa: PLR2004
        assert "Sie sind abgemeldet." in page.text
        assert '<span class="pk-edge-name">papaia</span>' in page.text
        assert "Anna" not in page.text  # no data of the person
        policy = page.headers["content-security-policy"]
        assert "script-src 'none'" in policy
        assert re.search(r"style-src 'sha256-[A-Za-z0-9+/=]+'", policy)

    run(tmp_path, scenario)


def test_sign_out_form_refused_at_the_issuer_goes_to_its_end_session_endpoint(
    tmp_path: Path,
) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        csrf = await _csrf(r)
        out = await _post(r, "/auth/logout", {"pk_csrf": csrf})
        assert out.status_code == 303  # noqa: PLR2004
        assert out.headers["location"].startswith("https://issuer.console.test/logout?")
        # The frame's form may follow that redirect: the policy names the endpoint.
        page_policy = console.content_policy(r.console.config)
        assert page_policy.endswith("form-action 'self' https://issuer.console.test")

    run(tmp_path, scenario, server_logout=False)


# -- pages of flow-api --------------------------------------------------------------


def test_help_lists_the_terms_of_flow_from_the_glossary(tmp_path: Path) -> None:
    """FLO-02-A3: Ablauf, Schritt, Baustein, Auslöser, Verbindung, Lauf, Freigabe."""

    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        de = (await r.browser.get("/help", headers={"accept-language": "de"})).text
        assert "<h1>Hilfe</h1>" in de
        assert "IT-Service, Telefon 100" in de
        glossary = load_glossary()
        for term in TERMS:
            entry = next(e for e in glossary.entries if e.de.term == term)
            assert f"<dt>{term}</dt>" in de
            assert entry.de.definition in de
        assert '<div id="flow-console"' not in de  # flow-api's own page, no bundle
        en = (await r.browser.get("/help", headers={"accept-language": "en"})).text
        for term in TERMS_EN:
            assert f"<dt>{term}</dt>" in en

    run(tmp_path, scenario)


def test_specimen_page_is_the_kit_reference_content(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        page = await r.browser.get("/_kit/specimen", headers={"accept-language": "de"})
        assert page.status_code == 200  # noqa: PLR2004
        assert "<h1>Musterseite</h1>" in page.text
        assert "data-pk-specimen" in page.text or 'class="pk-' in page.text

    run(tmp_path, scenario)


def test_frame_renders_the_reference_inputs_of_the_kit(tmp_path: Path) -> None:
    """K3: the module command gives the normalised reference output for every input."""
    inputs = sorted((contract_dir() / "shell" / "inputs").glob("*.json"))
    assert inputs
    for path in inputs:
        out = tmp_path / (path.stem + ".html")
        assert console_shell.main(["--input", str(path), "--output", str(out)]) == 0
        expected = (contract_dir() / "shell" / "expected" / (path.stem + ".html")).read_text(
            "utf-8"
        )
        assert normalize_shell(out.read_text("utf-8")) == expected, path.name


def test_frame_command_refuses_an_input_that_does_not_fit(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text('{"format": "papaia.shell-input/1", "extra": 1}', "utf-8")
    assert console_shell.main(["--input", str(bad), "--output", str(tmp_path / "x.html")]) == 2  # noqa: PLR2004
    assert not (tmp_path / "x.html").exists()


def test_shell_input_of_a_page_is_valid_for_every_language_and_theme() -> None:
    for lang in ("de", "en"):
        for theme in ("light", "dark", "system"):
            shell = console_shell.shell_input(
                path="/",
                lang=lang,
                setting="browser",
                appearance=theme,
                sidebar="pinned",
                name="Anna\u0007 Albrecht",
                roles=("flow-member",),
                csrf="c" * 32,
                catalog=None,
                installation="papaia",
                title=console_shell.texts(lang)["overview_title"],
            )
            parse_shell_input(dict(shell.document))
            assert shell.document["person"]["display_name"] == "Anna Albrecht"


def _nav(roles: tuple[str, ...]) -> list[str]:
    shell = console_shell.shell_input(
        path="/admin/settings",
        lang="de",
        setting="browser",
        appearance="light",
        sidebar="pinned",
        name="Dana",
        roles=roles,
        csrf="c" * 32,
        catalog=None,
        installation="papaia",
        title=console_shell.texts("de")["settings_title"],
    )
    return [item["href"] for group in shell.document["nav"]["groups"] for item in group["items"]]


def test_every_row_of_the_navigation_has_a_symbol_of_the_sprite() -> None:
    """Kit shell 0.4, sections 13 and 15: row symbols and Flow's release in the footer."""
    sprite = (ui_dist_dir() / "icons" / "sprite.svg").read_text(encoding="utf-8")
    symbols = [symbol for _group, rows in console_shell.NAV for _path, _key, symbol in rows]
    assert len(set(symbols)) == len(symbols)
    for symbol in symbols:
        assert f'id="pk-icon-{symbol}"' in sprite, symbol
    page = console_shell.document(
        console_shell.shell_input(
            path="/runs",
            lang="de",
            setting="browser",
            appearance="light",
            sidebar="pinned",
            name="Dana",
            roles=("flow-admin",),
            csrf="c" * 32,
            catalog=None,
            installation="papaia",
            title=console_shell.texts("de")["runs_title"],
        ),
        Markup(""),
    )
    assert page.count("data-pk-nav-symbol") == 1 + len(symbols)
    assert "pk-nav-mark" not in page
    version = r'class="pk-version"[^>]*>.*Flow ' + re.escape(console_shell.RELEASE)
    assert re.search(version, page, re.S)


def test_the_administration_is_offered_to_flow_admin_only() -> None:
    """FL-10: the group "Verwaltung"; the pages' data stay refused to others."""
    assert "/admin/settings" in _nav(("flow-admin",))
    assert "/admin/service-accounts" in _nav(("flow-admin",))
    for roles in ((), ("flow-author",), ("flow-member", "flow-operator")):
        nav = _nav(roles)
        assert not [href for href in nav if href.startswith("/admin/")]
        assert "/templates" in nav
    assert console_shell.texts("de")["nav_admin"] == "Verwaltung"
    assert console_shell.title_key("/admin/service-accounts") == "service_accounts_title"
    assert console_shell.texts("de")["service_accounts_title"] == "Dienstkonten"
    assert console_shell.title_key("/start") == "start_title"
    assert console_shell.texts("de")["start_title"] == "Geführt einrichten"


def test_help_brings_the_welcome_back() -> None:
    """FLO-11-A1: under "Hilfe" the welcome can be started again."""
    assert '<a href="/?welcome=1">Begrüßung erneut zeigen</a>' in console_shell.help_content(
        "de", ""
    )
    assert "Show the welcome again" in console_shell.help_content("en", "")


def test_display_roles_keep_only_plain_short_strings() -> None:
    claims = {"realm_access": {"roles": ["flow-member", "", "x" * 200, "a\nb", 3, "flow-member"]}}
    assert console_shell.display_roles(claims) == ("flow-member",)
    assert console_shell.display_roles({"roles": ["studio-member"]}) == ("studio-member",)
    assert console_shell.display_roles({}) == ()


# -- page list and texts ------------------------------------------------------------


def test_page_list_part_is_valid_and_names_the_pages_flow_api_serves() -> None:
    part = load_part((REPO / "ui" / "pages.yaml").read_bytes())
    assert part["module"] == "flow"
    paths = {row.get("path") for row in part["pages"]}
    assert set(console_shell.PAGES) <= paths
    assert {"/help", "/_kit/specimen"} <= paths
    assert any(row.get("state") == "no_access" for row in part["pages"])
    nav = [row for row in part["pages"] if row.get("nav_group")]
    assert [(row["nav_group"], row["path"]) for row in nav] == [
        (f"flow.{group}", path) for group, rows in console_shell.NAV for path, _, _ in rows
    ]


def test_the_run_view_has_its_title_and_its_row_in_the_page_list() -> None:
    part = load_part((REPO / "ui" / "pages.yaml").read_bytes())
    rows = {row.get("path"): row for row in part["pages"]}
    for _pattern, key, listed in console_shell.PAGE_PATTERNS:
        assert rows[listed]["title_key"] == f"flow.{key}"
    assert console_shell.title_key("/runs/42") == "run_title"
    assert console_shell.texts("de")["run_title"] == "Lauf"
    assert console_shell.texts("en")["run_title"] == "Run"
    # Only a run id names a run; anything else below /runs takes the title
    # of the run list it belongs to (FLOW-052), as other sections do.
    for path in ("/runs/", "/runs/x", "/runs/42/steps", "/runs/" + "9" * 19):
        assert console_shell.title_key(path) == "runs_title"
    assert console_shell.title_key("/help") == "help_title"
    # The versions of a workflow name themselves; the navigation stays at the library.
    assert console_shell.title_key("/workflows/leave-request/versions") == "versions_title"
    assert console_shell.texts("de")["versions_title"] == "Versionen und Kennzahlen"
    assert console_shell.section("/workflows/leave-request/versions") == "/workflows"


def test_the_run_list_is_a_page_with_its_title_and_its_entry_in_the_navigation() -> None:
    """FLOW-052: /runs is the run list; its entry is in "Arbeiten"."""
    assert console_shell.title_key("/runs") == "runs_title"
    assert console_shell.texts("de")["runs_title"] == "Läufe"
    assert console_shell.texts("en")["runs_title"] == "Runs"
    work = dict(console_shell.NAV)["nav_work"]
    assert ("/runs", "runs_title", "history") in work
    assert console_shell.nav_current("/runs/42") == "/runs"
    part = load_part((REPO / "ui" / "pages.yaml").read_bytes())
    rows = {row.get("path"): row for row in part["pages"]}
    assert rows["/runs"]["title_key"] == "flow.runs_title"
    assert rows["/runs"]["nav_group"] == "flow.nav_work"


def test_text_export_is_current() -> None:
    """The word check reads i18n/export; it must match the catalogues it is made from."""
    for lang in ("de", "en"):
        written = json.loads((REPO / "i18n" / "export" / f"{lang}.json").read_text("utf-8"))
        assert written == console_shell.text_export(lang, REPO)


def test_glossary_map_names_every_mandatory_place() -> None:
    data = yaml.safe_load((REPO / "i18n" / "glossary-map.yaml").read_text("utf-8"))
    assert data["module"] == "flow"
    mandatory = set(load_glossary().fixed.mandatory)
    assert set(data["map"]) >= mandatory
    # Beyond the mandatory places only restricted words of a page's title
    # (W3), each with the keys that may carry it (FLOW-063: "Verbindungen").
    extra = {place: data["map"][place] for place in set(data["map"]) - mandatory}
    assert extra == {"verbindung": ["flow.connections_title", "console.admin.connections.title"]}


# -- the console's bundle -----------------------------------------------------------


def _manifest(folder: Path, entry: dict[str, Any]) -> Path:
    (folder / ".vite").mkdir(parents=True, exist_ok=True)
    (folder / ".vite" / "manifest.json").write_text(json.dumps({"index.html": entry}), "utf-8")
    return folder


def test_bundle_names_the_stylesheets_of_its_entry(tmp_path: Path) -> None:
    """The editor canvas has its own layout rules: the entry's CSS joins main (FLO-04)."""
    folder = _manifest(
        tmp_path, {"file": "assets/index-abc123.js", "css": ["assets/index-def456.css"]}
    )
    bundle = console_shell.bundle_entry(folder)
    assert bundle == console_shell.ConsoleBundle(
        "assets/index-abc123.js", ("assets/index-def456.css",)
    )
    content = str(console_shell.console_content(bundle, "de"))
    assert '<link rel="stylesheet" href="/assets/index-def456.css">' in content
    assert content.index("index-def456.css") < content.index("index-abc123.js")
    # A bundle without CSS keeps the content it had.
    plain = console_shell.bundle_entry(
        _manifest(tmp_path / "b", {"file": "assets/index-abc123.js"})
    )
    assert plain.styles == ()
    assert BUNDLE in str(console_shell.console_content(plain, "de"))
    assert "stylesheet" not in str(console_shell.console_content(plain, "de"))


@pytest.mark.parametrize(
    "css",
    [
        ["assets/../index.css"],
        ["/assets/a.css"],
        ["assets/a.js"],
        ["https://cdn.example.test/a.css"],
        ['assets/a".css'],
        [f"assets/a{n}.css" for n in range(9)],
        "assets/a.css",
    ],
)
def test_bundle_refuses_stylesheets_it_cannot_serve(tmp_path: Path, css: Any) -> None:
    folder = _manifest(tmp_path, {"file": "assets/index-abc123.js", "css": css})
    with pytest.raises(ValueError, match="css"):
        console_shell.bundle_entry(folder)


# -- symbols of the console ------------------------------------------------------------

_ICON_IN_JSX = re.compile(r"<Icon\b[^>]*?\bname=(\{[^}]*\}|\"[^\"]*\")")
_SYMBOL_MAP = re.compile(r"\b[A-Z_]*SYMBOLS?\b[^=]*=\s*\{(?P<body>[^}]*)\}")
_QUOTED = re.compile(r"\"([a-z0-9-]+)\"")
# `<Icon name={symbol} />`, `name={look.symbol}`: a name handed through a prop.
_FORWARDED = re.compile(r"^\{\s*(?:[A-Za-z_]\w*\.)*([A-Za-z_]\w*)\s*\}$")
# An alias of kit.tsx, its key quoted where it has a dash ("arrow-left": "...").
_ALIAS = re.compile(r"\"?([\w-]+)\"?\s*:\s*\"([a-z0-9-]+)\"")
# A literal a value is compared with (`d.decision === "approve"`) is no symbol.
_COMPARED = re.compile(r"[!=]==?\s*\"[^\"]*\"")


def _literals(given: str) -> list[str]:
    return list(_QUOTED.findall(_COMPARED.sub("", given)))


def _given(code: str, prop: str) -> set[str]:
    """Names given to the prop `prop`: as a JSX attribute (`symbol="x"`,
    `symbol={a ? "x" : "y"}`) or an object entry (`symbol: "x"`)."""
    names: set[str] = set()
    attribute = re.compile(rf"\b{prop}=(\{{[^}}]*\}}|\"[^\"]*\")")
    for given in attribute.findall(code):
        names.update(_literals(given))
    names.update(re.findall(rf"\b{prop}\s*:\s*\"([a-z0-9-]+)\"", code))
    return names


def _symbols_of(codes: list[str]) -> set[str]:
    """Every symbol name the sources give to `Icon`: literally, through a
    symbol map, or through a prop a component hands on to `Icon`."""
    names: set[str] = set()
    forwarded: set[str] = set()
    for code in codes:
        for given in _ICON_IN_JSX.findall(code):
            names.update(_literals(given))
            handed = _FORWARDED.match(given)
            if handed is not None:
                forwarded.add(handed.group(1))
        for found in _SYMBOL_MAP.finditer(code):
            names.update(re.findall(r":\s*\"([a-z0-9-]+)\"", found.group("body")))
    for code in codes:
        for prop in forwarded:
            names.update(_given(code, prop))
    return names


def _console_symbols() -> set[str]:
    """Every symbol name the console sources give to `Icon`."""
    sources = sorted((REPO / "apps/console/src").rglob("*.ts*"))
    return _symbols_of([source.read_text("utf-8") for source in sources])


def _aliases() -> dict[str, str]:
    kit = (REPO / "apps/console/src/kit.tsx").read_text("utf-8")
    body = re.search(r"ALIASES[^=]*=\s*\{([^}]*)\}", kit)
    assert body is not None
    return dict(_ALIAS.findall(body.group(1)))


def test_every_symbol_the_console_draws_is_in_the_kit_sprite() -> None:
    """A symbol missing from the sprite draws nothing: an empty spot on the page."""
    sprite = (ui_dist_dir() / "icons" / "sprite.svg").read_text("utf-8")
    drawn = set(re.findall(r"id=\"pk-icon-([a-z0-9-]+)\"", sprite))
    aliases = _aliases()
    used = _console_symbols()
    assert {"shield-check", "circle-check", "warning"} <= used
    missing = sorted(n for n in used if aliases.get(n, n) not in drawn)
    assert missing == []


def test_the_symbol_check_sees_names_handed_through_props_and_dashed_aliases() -> None:
    """The check above would miss a name it cannot find: it finds one given
    to a prop that a component hands on to `Icon`, in a JSX attribute or an
    object entry, and an alias whose key has a dash."""
    kit = "function Lead({ symbol }) { return <Icon name={symbol} />; }"
    page = (
        'const a = <Lead symbol="no-such-a" />;'
        ' const b = <Lead symbol={x === "on" ? "no-such-b" : "c"} />;'
    )
    look = 'const l = { symbol: "no-such-d" }; const m = <Icon name={l.symbol} />;'
    found = _symbols_of([kit, page, look])
    assert {"no-such-a", "no-such-b", "c", "no-such-d"} <= found
    assert "on" not in found
    assert dict(_ALIAS.findall('go: "chevron-down", "arrow-back": "arrow-left"')) == {
        "go": "chevron-down",
        "arrow-back": "arrow-left",
    }
