"""The kit's frame around every page of the console (FLO-02, PLT-24, PLT-25, PLT-27, PLT-28;
ADR 0148).

flow-api renders each page itself: the document is ``papaia_kit.ui.render_shell()``
with the input checked by ``parse_shell_input()`` against the kit's
``papaia.shell-input/1`` schema (own links only, catalog reader), and ``main``
holds either the console's bundle or one of flow-api's own pages (help,
specimen), which come from the kit's macros (``papaia_kit.ui.extend_environment``,
templates under ``pages/``). Stylesheet, script, symbols and fonts
are the files of the vendored kit under ``/_kit/<kit version>/``; the console
has no colour, radius or font of its own (FLO-02-A1, PLT-24-A2). Module names,
symbols, the switcher and the brand come from the platform catalog when there
is one; Flow standalone names the installation itself, with an optional
suffix. The kit names the brand link by its visible text, ``<installation>
<suffix>, Übersicht`` (``contract/shell/shell.md`` section 4).

``lang`` and ``data-theme`` are in the first byte of the document (no flash):
the language from the person's choice, else from ``Accept-Language`` (kit
mapping, default German); the appearance from the choice, ``system`` without
``data-theme``.

The frame is display only. The switcher hides modules but grants nothing;
flow-api and every other module check rights on every request.

``python -m papaia_flow_services.console_shell --input <file>`` prints the
document for one shell input as flow-api renders it: the module command
``render-shell`` of the markup contract (K3).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from importlib import metadata
from pathlib import Path
from typing import Any

import jinja2
import papaia_kit
import yaml
from markupsafe import Markup
from papaia_kit import ui_dist_dir
from papaia_kit.catalog import CatalogError, parse_services
from papaia_kit.ui import (
    ShellInput,
    ShellInputError,
    extend_environment,
    parse_shell_input,
    render_shell,
)
from papaia_kit.ui.glossary import load_glossary
from papaia_kit.ui.prefs import language_from_accept
from papaia_kit.ui.shell import MAX_INPUT_BYTES
from papaia_kit.ui.specimen import specimen_body

__all__ = [
    "APPEARANCES",
    "ConsoleBundle",
    "bundle_script",
    "KIT_VERSION",
    "LANGUAGE_SETTINGS",
    "NAV",
    "NAV_PARENTS",
    "PAGES",
    "PAGE_PATTERNS",
    "PRIMARY_ACTIONS",
    "section",
    "SIDEBARS",
    "SIDEBAR_COOKIE",
    "console_content",
    "display_roles",
    "environment",
    "help_content",
    "kit_file",
    "language",
    "main",
    "nav_current",
    "own_module",
    "plain",
    "shell_input",
    "specimen_content",
    "text_export",
    "texts",
    "title_key",
]

KIT_VERSION = papaia_kit.__version__
# From here on the navigation says "99+" (notifications.UNREAD_MAX).
UNREAD_MAX = 100


def _release() -> str:
    try:
        version = metadata.version("papaia-flow-services")
    except metadata.PackageNotFoundError:
        return ""
    return version if re.fullmatch(r"[0-9][0-9A-Za-z.+-]{0,39}", version) else ""


RELEASE = _release()
SURFACE_ID = "flow"
ICON = "flow"
LANGUAGES = ("de", "en")
LANGUAGE_SETTINGS = ("browser", "de", "en")
APPEARANCES = ("light", "dark", "system")
SIDEBARS = ("pinned", "collapsed")
SIDEBAR_COOKIE = "pk_sidebar"
# Pages flow-api serves, with the key of their title in the messages. Every
# other path is a page of the console's bundle and keeps the overview title
# until the console names it (the pages of later tickets join here and in
# ui/pages.yaml).
PAGES: Mapping[str, str] = {
    "/": "overview_title",
    "/help": "help_title",
    "/_kit/specimen": "specimen_title",
    "/tasks": "tasks_title",
    "/forms": "forms_title",
    # The messages of workflows to the person (ADR 0113).
    "/notifications": "notices_title",
    # The run list (FLOW-052); a run itself is /runs/{run_id} below.
    "/runs": "runs_title",
    # The library of workflows (FL-03, ADR 0156).
    "/workflows": "workflows_title",
    # Guided start and template gallery (FL-02), administration (FL-10).
    "/start": "start_title",
    "/templates": "templates_title",
    "/admin/settings": "settings_title",
    "/admin/service-accounts": "service_accounts_title",
    # The rest of "Verwaltung" (FL-10, FL-40; FLOW-063): the emergency stop
    # first, connections, the connected services below the settings, and
    # the audit trail of the standalone edition.
    "/admin/emergency-stop": "emergency_stop_title",
    "/admin/connections": "connections_title",
    "/admin/settings/services": "services_title",
    "/admin/audit": "audit_title",
    # Mein Bereich of the standalone edition: the account menu links it when
    # there is no platform (FLO-12-A4); in the stack it is Me's.
    "/me": "me_title",
}
# Pages of the console's bundle with an id in their path: (pattern, title
# key, path of the page list). The run view (FL-07) is /runs/{run_id}.
PAGE_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"/runs/[0-9]{1,18}"), "run_title", "/runs/{run_id}"),
    # One message to the person, where the link of a mail leads (ADR 0113).
    (re.compile(r"/notifications/[0-9]{1,18}"), "notice_title", "/notifications/{notice}"),
    # The editor on a new draft and of a stored workflow (FL-04, ADR 0166);
    # both belong to the library in the navigation.
    (re.compile(r"/workflows/new"), "new_workflow_title", "/workflows/new"),
    (re.compile(r"/workflows/[a-z][a-z0-9-]{0,62}/edit"), "editor_title", "/workflows/{id}/edit"),
    # The versions and figures of one workflow (FL-06, #63) say what they are,
    # not only the library they belong to.
    (
        re.compile(r"/workflows/[a-z][a-z0-9-]{0,62}/versions"),
        "versions_title",
        "/workflows/{id}/versions",
    ),
    # Debug of the traces of one workflow on its own (ADR 0246): the data
    # protection officer releases it without a role in the folder.
    (
        re.compile(r"/workflows/[a-z][a-z0-9-]{0,62}/debug"),
        "debug_title",
        "/workflows/{id}/debug",
    ),
    # The inbox of requests for workflows (ADR 0235), reached from the library.
    (re.compile(r"/workflows/requests"), "requests_title", "/workflows/requests"),
)
# Navigation after the fixed first entry "Übersicht": (group key, ((path,
# title key, symbol of the kit's sprite), ...)). It equals the rows of
# ui/pages.yaml with a nav_group. Every row has a symbol, so the open sidebar
# shows them and the rail tells the rows apart (kit shell, section 15).
NOTICES = "/notifications"
NAV: tuple[tuple[str, tuple[tuple[str, str, str], ...]], ...] = (
    (
        "nav_build",
        (
            ("/workflows", "workflows_title", "folder"),
            ("/templates", "templates_title", "layout-grid"),
        ),
    ),
    (
        "nav_work",
        (
            ("/tasks", "tasks_title", "inbox"),
            (NOTICES, "notices_title", "bell"),
            ("/forms", "forms_title", "square-pen"),
            ("/runs", "runs_title", "history"),
        ),
    ),
    (
        "nav_admin",
        (
            # "Not-Aus" is the first entry of the group (PLT-63-A5).
            ("/admin/emergency-stop", "emergency_stop_title", "octagon-alert"),
            ("/admin/settings", "settings_title", "settings"),
            ("/admin/connections", "connections_title", "plug"),
            ("/admin/service-accounts", "service_accounts_title", "key"),
            ("/admin/audit", "audit_title", "shield-check"),
        ),
    ),
)
# Pages without an entry of their own in the navigation, by their path, and
# the entry the navigation marks for them: the connected services are a page
# below the settings (FLO-12-A3).
NAV_PARENTS: Mapping[str, str] = {"/admin/settings/services": "/admin/settings"}
# The administration pages lead back to the Manager when there is one
# (PLT-63-A1): the breadcrumb "Zurück zu Manager" to its public address.
ADMIN_PREFIX = "/admin/"
MANAGER = "manager"
# The one primary action of a page in its header (oberfl 2.6, UXA-P13): the
# key of its label, its address and the roles it is offered to. It is an
# offer, not a control: flow-api checks the right again on every call.
PRIMARY_ACTIONS: Mapping[str, tuple[str, str, frozenset[str]]] = {
    "/workflows": (
        "new_workflow",
        "/workflows/new",
        frozenset({"flow-author", "flow-deployer", "flow-admin"}),
    ),
}
# Groups of the navigation shown only to a role. It is an offer, not a
# control: flow-api refuses the pages' data to everyone else (FLO-12-A5).
NAV_ROLES: Mapping[str, str] = {"nav_admin": "flow-admin"}
# Glossary entries the help page explains, in this order (FLO-02-A3).
HELP_TERMS = (
    "ablauf",
    "schritt",
    "baustein",
    "ausloeser",
    "verbindung",
    "lauf",
    "freigabe",
    "aufgabe",
    "formular",
    "anbindung",
    "funktion",
)
MESSAGES = Path(__file__).resolve().parent / "messages"
# flow-api's own page templates; the kit's macros come through extend_environment.
PAGE_TEMPLATES = Path(__file__).resolve().parent / "pages"
# Folders of the kit's dist directory a page may load, and the types in each.
KIT_FILES = {
    "css": {".css": "text/css; charset=utf-8"},
    "js": {".js": "text/javascript; charset=utf-8"},
    "icons": {".svg": "image/svg+xml"},
    "fonts": {".woff2": "font/woff2"},
}
_KIT_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,100}")
_ENTRY = re.compile(r"assets/[A-Za-z0-9][A-Za-z0-9_-]{0,100}\.js")
_STYLE = re.compile(r"assets/[A-Za-z0-9][A-Za-z0-9_-]{0,100}\.css")
MAX_STYLES = 8
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
MAX_LABEL = 200
MAX_ROLE = 128
MAX_ROLES = 256
MANIFEST_MAX_BYTES = 256 * 1024


def title_key(path: str) -> str:
    """The key of the title of the page at ``path``: a listed page, a page
    with an id, else the page of ``PAGES`` it belongs to (``section``)."""
    if path in PAGES:
        return PAGES[path]
    for pattern, key, _listed in PAGE_PATTERNS:
        if pattern.fullmatch(path):
            return key
    return PAGES[section(path)]


@cache
def texts(lang: str) -> Mapping[str, str]:
    """The fixed texts of flow-api's pages in ``lang`` (``de`` or ``en``)."""
    if lang not in LANGUAGES:
        raise ValueError(f"language must be one of {LANGUAGES}")
    data = yaml.safe_load((MESSAGES / f"console.{lang}.yaml").read_text("utf-8"))
    values = data["texts"]
    return {str(k): str(v) for k, v in values.items()}


def own_module() -> dict[str, Any]:
    """Flow as the frame names it; the display name is the glossary's (E-14)."""
    titles = load_glossary().fixed.modules[SURFACE_ID]
    module = {"id": SURFACE_ID, "title": {"de": titles["de"], "en": titles["en"]}, "icon": ICON}
    # Flow's own release for the version line of the footer (kit shell, section 13).
    return module | ({"version": RELEASE} if RELEASE else {})


def label(value: object, fallback: str) -> str:
    """A text of the frame: one line, at most 200 characters, never empty."""
    cleaned = _CONTROL.sub(" ", str(value or "")).strip()[:MAX_LABEL].strip()
    cleaned = re.sub(r" {2,}", " ", cleaned)
    return cleaned or fallback


def counted(unread: int) -> str:
    """The count behind a label of the navigation: nothing for none."""
    if unread <= 0:
        return ""
    return f" ({unread})" if unread < UNREAD_MAX else f" ({UNREAD_MAX - 1}+)"


def display_roles(claims: Mapping[str, Any]) -> tuple[str, ...]:
    """The person's roles for the switcher, from ``roles`` or the realm roles.

    Anything that is not a short plain string is dropped; the list grants nothing.
    """
    raw = claims.get("roles")
    if not isinstance(raw, list):
        realm = claims.get("realm_access")
        raw = realm.get("roles") if isinstance(realm, Mapping) else None
    if not isinstance(raw, list):
        return ()
    out: list[str] = []
    for role in raw:
        if (
            isinstance(role, str)
            and 0 < len(role) <= MAX_ROLE
            and not _CONTROL.search(role)
            and role not in out
        ):
            out.append(role)
    return tuple(out[:MAX_ROLES])


def language(setting: str, accept_language: str | None) -> str:
    """The language a page is rendered in: the person's choice, else the browser's."""
    return setting if setting in LANGUAGES else language_from_accept(accept_language)


def shell_input(  # noqa: PLR0913 - the facts of one page
    *,
    path: str,
    lang: str,
    setting: str,
    appearance: str,
    sidebar: str,
    name: str,
    roles: Sequence[str],
    csrf: str,
    catalog: Mapping[str, Any] | None,
    installation: str,
    title: str,
    suffix: str = "",
    unread: int = 0,
) -> ShellInput:
    """The checked ``papaia.shell-input/1`` of one page of the console.

    ``installation`` and ``suffix`` are the brand without a catalog (or with a
    catalog that names none); the kit names the brand link by them. ``unread``
    is the number of messages the person has not opened, in the label of their
    entry, so that every reader of the navigation gets it.
    """
    groups = [
        {
            "label": texts(lang)[group],
            "items": [
                {
                    "label": texts(lang)[key] + (counted(unread) if href == NOTICES else ""),
                    "href": href,
                    "symbol": symbol,
                }
                for href, key, symbol in rows
            ],
        }
        for group, rows in NAV
        if group not in NAV_ROLES or NAV_ROLES[group] in roles
    ]
    page: dict[str, Any] = {"title": label(title, "Flow")}
    back = manager_back(path, catalog)
    if back is not None:
        page["back"] = back
    offer = PRIMARY_ACTIONS.get(path)
    if offer is not None and offer[2].intersection(roles):
        page["primary_action"] = {"label": texts(lang)[offer[0]], "href": offer[1]}
    document: dict[str, Any] = {
        "format": "papaia.shell-input/1",
        "module": own_module(),
        "catalog": dict(catalog) if catalog is not None else None,
        "branding": branding(installation, suffix),
        "person": {"display_name": label(name, "–"), "roles": list(roles)},
        "locale": lang,
        "language_setting": setting,
        "theme": appearance,
        "sidebar": sidebar,
        "csrf_token": csrf,
        "page": page,
        "nav": {"current": nav_current(path), "groups": groups},
    }
    return parse_shell_input(document)


def manager_back(path: str, catalog: Mapping[str, Any] | None) -> dict[str, str] | None:
    """The way back to the Manager of an administration page (PLT-63-A1):
    its public address in the catalog, else nothing (standalone, or a
    catalog without a Manager)."""
    if catalog is None or not path.startswith(ADMIN_PREFIX):
        return None
    try:
        surface = parse_services(json.dumps(plain(catalog)).encode("utf-8")).surface(MANAGER)
    except CatalogError:
        return None
    if surface is None or not surface.public_url:
        return None
    return {"module": MANAGER, "href": surface.public_url}


def branding(installation: str, suffix: str) -> dict[str, str]:
    """The brand of the installation: name and, when set, suffix (each 1 to 60 characters)."""
    brand = {"name": label(installation, "papaia")[:60].strip()}
    shown = label(suffix, "")[:60].strip()
    if shown:
        brand["suffix"] = shown
    return brand


def section(path: str) -> str:
    """The page of ``PAGES`` a path belongs to: ``/tasks/approvals/7`` is a
    page of ``/tasks``; a path of no listed page belongs to the overview."""
    if path in PAGES:
        return path
    top = "/" + path.strip("/").split("/", 1)[0]
    return top if top in PAGES else "/"


def nav_current(path: str) -> str:
    """The entry of the navigation the frame marks for ``path``: its page of
    ``PAGES``, or the entry of ``NAV_PARENTS`` for a page without its own."""
    return NAV_PARENTS.get(path) or section(path)


def plain(value: Any) -> Any:
    """A read-only catalog value as plain JSON data (dicts and lists)."""
    if isinstance(value, Mapping):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def document(shell: ShellInput, content: Markup) -> str:
    """The HTML document of a page with ``content`` in ``main``."""
    return render_shell(shell, content)


def console_content(bundle: ConsoleBundle, lang: str) -> Markup:
    """``main`` of a page of the bundle: its stylesheets, mount point and entry script."""
    if not _ENTRY.fullmatch(bundle.script) or not all(_STYLE.fullmatch(s) for s in bundle.styles):
        raise ValueError("entry must be assets/<name>.js, styles assets/<name>.css")
    styles = Markup("").join(
        Markup('<link rel="stylesheet" href="/{name}">').format(name=name) for name in bundle.styles
    )
    return Markup(
        '{styles}<div id="flow-console"><p role="status">{loading}</p></div>'
        '<script type="module" src="/{entry}"></script>'
    ).format(styles=styles, loading=texts(lang)["loading"], entry=bundle.script)


def bundle_script(bundle: ConsoleBundle) -> Markup:
    """Only the entry script of the bundle, for flow-api's own pages (help):
    without a mount point the console renders nothing there and only keeps
    the frame's menus in the window (PLT-75-A6)."""
    if not _ENTRY.fullmatch(bundle.script):
        raise ValueError("entry must be assets/<name>.js")
    return Markup('<script type="module" src="/{entry}"></script>').format(entry=bundle.script)


@cache
def environment() -> jinja2.Environment:
    """The autoescaping environment of flow-api's own pages, with the kit's macros."""
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(PAGE_TEMPLATES),
        autoescape=True,
        undefined=jinja2.StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    extend_environment(env)
    return env


def help_content(lang: str, contact: str) -> Markup:
    """``main`` of ``/help``: Flow's terms with the glossary's definitions, and the contact."""
    words = texts(lang)
    glossary = load_glossary()
    terms = [
        (part.term, part.definition)
        for entry in (glossary.by_id[key] for key in HELP_TERMS)
        for part in (entry.de if lang == "de" else entry.en,)
    ]
    asks = (
        words["help_contact"].replace("{contact}", contact)
        if contact
        else words["help_contact_missing"]
    )
    html = (
        environment()
        .get_template("flow/help.html")
        .render(
            pk_lang=lang,
            pk_csrf=None,
            intro=words["help_intro"],
            topics=words["help_topics"],
            title=words["help_terms"],
            contact_title=words["help_contact_title"],
            welcome_title=words["help_welcome_title"],
            terms=terms,
            asks=asks,
            welcome=words["help_welcome"],
        )
    )
    return Markup(html)  # noqa: S704 - rendered by the autoescaping environment above


def specimen_content(lang: str) -> Markup:
    """``main`` of ``/_kit/specimen``: the kit's reference content."""
    return specimen_body(lang)


def kit_file(version: str, folder: str, name: str) -> tuple[bytes, str] | None:
    """Bytes and type of a file of the vendored kit, or None for anything else."""
    types = KIT_FILES.get(folder)
    if version != KIT_VERSION or types is None or not _KIT_NAME.fullmatch(name):
        return None
    media = types.get(Path(name).suffix)
    path = ui_dist_dir() / folder / name
    if media is None or not path.is_file():
        return None
    return path.read_bytes(), media


@dataclass(frozen=True)
class ConsoleBundle:
    """The built console: its entry script and the stylesheets the entry imports."""

    script: str
    styles: tuple[str, ...] = ()


def bundle_entry(static_dir: Path) -> ConsoleBundle:
    """The entry script and stylesheets of the built console from the Vite manifest."""
    path = static_dir / ".vite" / "manifest.json"
    raw = path.read_bytes()
    if len(raw) > MANIFEST_MAX_BYTES:
        raise ValueError("manifest too large")
    data = json.loads(raw)
    entry = data.get("index.html") if isinstance(data, dict) else None
    file = entry.get("file") if isinstance(entry, dict) else None
    if not isinstance(file, str) or not _ENTRY.fullmatch(file):
        raise ValueError("manifest names no entry assets/<name>.js for index.html")
    css = entry.get("css", []) if isinstance(entry, dict) else []
    if (
        not isinstance(css, list)
        or len(css) > MAX_STYLES
        or not all(isinstance(name, str) and _STYLE.fullmatch(name) for name in css)
    ):
        raise ValueError(f"manifest css must list at most {MAX_STYLES} assets/<name>.css")
    return ConsoleBundle(file, tuple(css))


# Kinds of the texts for the word check (stage ui): titles, buttons, the rest text.
EXPORT_KINDS: Mapping[str, str] = {
    "console.unreachable.retry": "button",
    "console.editor.undo": "button",
    "console.editor.redo": "button",
    "console.editor.move": "button",
    "console.editor.note": "button",
    "console.editor.delete": "button",
    "console.editor.noteSave": "button",
    "console.editor.cancel": "button",
    "console.editor.close": "button",
    "console.editor.moveCancel": "button",
    "console.action.resume": "button",
    "console.action.cancel": "button",
    "console.action.confirmResume": "button",
    "console.action.confirmCancel": "button",
    "console.action.back": "button",
    "console.admin.connections.createButton": "button",
    "console.admin.connections.shareButton": "button",
    "console.admin.secret.button": "button",
    "console.admin.halt.setButton": "button",
    "console.admin.halt.clearButton": "button",
    "console.admin.audit.apply": "button",
    "console.admin.settings.details": "button",
    "console.me.save": "button",
    "console.admin.connections.title": "title",
    "console.admin.services.title": "title",
    "console.admin.audit.title": "title",
    "console.problem.unreachable": "message",
    "console.problem.forbidden": "message",
    "console.problem.failed": "message",
    "console.consequence.pausedAfterAttempts": "message",
    "console.consequence.noOtherIdentity": "message",
    "console.consequence.notExecuted": "message",
    "console.next.resume": "message",
    "console.next.askOperator": "message",
    "console.next.askTargetOwner": "message",
    "console.action.refused": "message",
    "console.action.reload": "message",
    "flow.overview_title": "title",
    "flow.run_title": "title",
    "flow.notice_title": "title",
    "flow.help_title": "title",
    "flow.help_terms": "title",
    "flow.specimen_title": "title",
    "flow.tasks_title": "nav",
    "flow.notices_title": "nav",
    "flow.forms_title": "nav",
    "flow.nav_work": "nav",
    "flow.workflows_title": "nav",
    "flow.nav_build": "nav",
    "flow.templates_title": "nav",
    "flow.nav_admin": "nav",
    "flow.settings_title": "nav",
    "flow.service_accounts_title": "nav",
    "flow.emergency_stop_title": "nav",
    "flow.connections_title": "nav",
    "flow.services_title": "title",
    "flow.audit_title": "nav",
    "flow.me_title": "title",
    "flow.start_title": "title",
    "flow.help_topics": "title",
    "flow.help_contact_title": "title",
    "flow.help_welcome_title": "title",
    "flow.new_workflow": "button",
    "flow.module": "nav",
}


def text_export(lang: str, root: Path) -> list[dict[str, str]]:
    """All texts of the console in ``lang`` as the word check reads them (``i18n/export``).

    The console's catalogue (``apps/console/src/i18n``) under ``console.``,
    flow-api's page texts under ``flow.``, and the module's display name.
    """
    console = json.loads(
        (root / "apps" / "console" / "src" / "i18n" / f"{lang}.json").read_text("utf-8")
    )
    rows = [
        {
            "key": f"console.{key}",
            "text": str(value),
            "kind": EXPORT_KINDS.get(f"console.{key}", "text"),
        }
        for key, value in console.items()
    ]
    rows += [
        {"key": f"flow.{key}", "text": value, "kind": EXPORT_KINDS.get(f"flow.{key}", "text")}
        for key, value in texts(lang).items()
    ]
    rows.append({"key": "flow.module", "text": own_module()["title"][lang], "kind": "nav"})
    return rows


def _write_export(root: Path, *, check: bool) -> int:
    stale = []
    for lang in LANGUAGES:
        target = root / "i18n" / "export" / f"{lang}.json"
        wanted = json.dumps(text_export(lang, root), ensure_ascii=False, indent=2) + "\n"
        current = target.read_text("utf-8") if target.is_file() else None
        if current == wanted:
            continue
        if check:
            stale.append(str(target.relative_to(root)))
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(wanted, "utf-8")
    if stale:
        print(
            f"text export out of date: {', '.join(stale)} (run make console-texts)", file=sys.stderr
        )
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """``render-shell --input <file> [--output <file>]`` (K3), or ``--export [--check]``."""
    parser = argparse.ArgumentParser(prog="flow-render-shell", description=main.__doc__)
    parser.add_argument("--input", type=Path, help="papaia.shell-input/1 as JSON")
    parser.add_argument("--output", type=Path, help="write the document here (default stdout)")
    parser.add_argument("--export", type=Path, metavar="ROOT", help="write i18n/export under ROOT")
    parser.add_argument("--check", action="store_true", help="with --export: only compare")
    args = parser.parse_args(argv)
    if args.export is not None:
        return _write_export(args.export, check=args.check)
    if args.input is None:
        parser.error("--input or --export is required")
    try:
        raw = args.input.read_bytes()
        if len(raw) > MAX_INPUT_BYTES:
            raise ShellInputError(["input: larger than 1 MiB"])
        checked = parse_shell_input(raw)
    except (OSError, ShellInputError) as exc:
        print(f"render-shell: {exc}", file=sys.stderr)
        return 2
    html = document(checked, Markup(""))
    if args.output is None:
        sys.stdout.write(html)
    else:
        args.output.write_text(html, "utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
