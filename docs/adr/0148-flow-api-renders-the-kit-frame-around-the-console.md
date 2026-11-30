---
adr: 0148
title: flow-api renders the kit frame around the console
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - console
  - design
  - glossary
supersedes: []
superseded_by: null
---

# ADR 0148: flow-api renders the kit frame around the console

> Second part of the console (FL-01, FLO-02; interface spec 2.1-2.4, 3.3,
> 3.7-3.9, 6.1). Builds on ADR 0147. Frame, design and terms of the console
> are the platform's, the same as in the manager and the other modules.
>
> Amended by ADR 0178 on 2026-11-24: in the stack language and appearance
> come from the core service `prefs` and the frame's forms write there; the
> brand's logo is served under `/_kit/brand/logo`.

## Context

Shell, design and terms must match the manager (FLO-02). The kit ships the
frame as a server-side renderer (`papaia_kit.ui.render_shell`, markup
contract `papaia.shell-input/1`), its stylesheet, script, symbols and fonts,
the glossary with the word check, and the page list format. For Flow the
interface spec (3.7) names `flow-api` as the renderer of the frame and the
console's bundle as the content of `main`. The frame must carry `lang` and
`data-theme` in the first byte of the document (no flash, PLT-28) and needs
no script (PLT-83-A6).

## Decision

1. **flow-api renders every page.** Each page of the console is the kit's
   document with the input checked by `parse_shell_input()`
   (`papaia_flow_services.console_shell`). `main` holds the console's mount
   point `#flow-console` and its entry script, which flow-api takes from the
   Vite manifest (`dist/.vite/manifest.json`); `/help` (Flow's terms with the
   glossary's definitions and the contact) and `/_kit/specimen` (the kit's
   reference content) are flow-api's own content. The page heading (exactly
   one `h1`), the navigation, the switcher and the account menu are the
   frame's; the console renders none of them.
2. **The kit's files, unchanged.** `/_kit/<kit version>/{css,js,icons,fonts}/`
   serves the files of the vendored kit wheel (pinned version, fixed folders
   and types, no other name); the console has no colour, radius, font or
   `--pk-*` value of its own (FLO-02-A1, PLT-24-A2). The kit's build checks
   the contrast of every token pair in both themes; `make check-console-ui`
   runs that check over the vendored kit (FLO-02-A5).
3. **Catalog and brand.** With `FLOW_PLATFORM_CATALOG` the switcher, the
   module names and the brand come from the platform catalog (last valid
   state of the kit's reader); without it (Flow standalone) the frame names
   the installation `FLOW_INSTALLATION_NAME`. The switcher shows the modules
   the roles of the ID token name (display only, grants nothing).
4. **Choices of the person, without flash.** The forms of the frame
   (`POST /_kit/appearance`, `/_kit/language`, `/_kit/sidebar`) need the
   session, `pk_csrf` and the console's origin, take exactly one allowed
   value and answer `303` to the page of the console named by a same-origin
   `Referer` (else `/`). Appearance and language stay in the console session
   and the server renders them into the first byte; `browser` follows
   `Accept-Language` (kit mapping, default German), `system` renders without
   `data-theme`. The sidebar is the cookie `pk_sidebar` (`HttpOnly`,
   `Secure`, `SameSite=Lax`). Nothing of it is in browser storage.
5. **Sign-out from the frame.** The account menu posts `pk_csrf` to
   `/auth/logout`; the answer is `303` to the kit's page `/_kit/signed-out`
   (no frame, no data; its own policy with the hash of its one stylesheet,
   no script). If the identity provider refuses the sign-out from the
   server, the answer leads to its end-session endpoint as before; the
   content policy names that endpoint's origin in `form-action`, because
   browsers apply `form-action` to the redirects of a form.
6. **Terms.** `i18n/export/{de,en}.json` is the export of the console's
   catalogue and flow-api's page texts
   (`papaia_flow_services/messages/console.*.yaml`);
   `i18n/glossary-map.yaml` maps the mandatory places. `make lint` runs the
   kit's word check W1-W5 over the repository (the prototype `design/m3` and
   the spikes are never shipped and are left out), checks that the export is
   current and that the page list part `ui/pages.yaml` is valid.
7. **Module command.** `python -m papaia_flow_services.console_shell --input
   <file>` prints the document for one shell input (K3, `render-shell`); the
   tests compare it after normalisation with every reference output of the
   kit.

## Consequences

- The console looks and reads like the manager and the other modules with no
  copy of a value; a new kit version changes the frame of the console with
  the vendored wheel only.
- The navigation shows "Übersicht" only: the pages of the library, the
  editor, the runs, the tasks and the forms join `console_shell.NAV` and
  `ui/pages.yaml` with their tickets.
- `FLOW_CONSOLE_DIR` must hold the Vite manifest; a console built before this
  change stops the start of flow-api with that message.

## Open points

- **`prefs` as the one source (PLT-28, interface spec 3.3).** Reading and
  writing language and appearance in `prefs` (`GET`/`PUT
  /api/v1/preferences/me`, `pk_ui` across hosts, kit
  `papaia_kit.ui.prefs`) needs a token of the person for the audience
  `papaia-prefs`. Architecture W-17 names a token exchange through the
  module's client, but the exchange list of the security spec has no
  `flow-console` → `papaia-prefs` pair, and flow-api has no channel for the
  `papaia.audit/1` row of such a write (no writing database role, ADR 0044).
  Until both are decided the choices stay in the console session, so they do
  not follow the person into other modules (PLT-28-A2, Ä-34).
- The frame's forms write no audit row; the setting is no record of Flow
  (same reason as ADR 0147). The log line names the setting, never the value.
- The post-logout redirect URI stays `<origin>/`; the interface spec names
  `/_kit/signed-out` as the landing page after the issuer's sign-out. Changing
  it needs the realm registration of the delivery follow-up.
- Browser conformance of the kit (`pk-conform`: computed styles, landmarks,
  reference images, axe-core) against the console in its development stack.
