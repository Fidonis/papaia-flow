# papaia Flow

Self-hosted workflow engine for the papAIa platform: versioned, reviewable
workflow definitions (YAML with a JSON Schema), a durable engine on PostgreSQL,
per-run identities brokered by Keycloak, role-based access with separation of
duties, and an open provider contract for triggers and actions that run outside
the Flow process.

> **Status: 0.2.0.** Flow runs as an add-on of the papaia
> platform; the standalone edition ships as an experimental preview. Changes
> per release are listed in [CHANGELOG.md](CHANGELOG.md).

## Features

- **Definitions**: workflows as YAML with a JSON Schema, expressions with a
  preview, settings per installation, templates with regression files, dry
  run and step test without effects.
- **Versions**: human version numbers, approval (by a second person while
  the four-eyes setting of the platform is on),
  environments, rollback, signed bundles between installations, clone.
- **Triggers and steps**: built-in steps, shipped providers behind an open
  provider contract, and links of platform add-ons that declare events and
  actions in their manifest.
- **People**: approvals with a task list, notifications through an outbox
  with channels (mail, signed webhook), quiet hours and a daily digest,
  reminders, deputies who are told, failure handlers that tell an owner.
- **Between workflows**: a step emits an event, another workflow waits for
  it with a trigger; subflows and signals.
- **Operations**: retry from the failed step, bulk operations, a watchdog,
  one view of what did not arrive, quotas and a rate limit, metrics with
  alert rules and runbooks, a governance chain, retention and erasure, a
  security profile `kritis`.
- **Surfaces**: REST API, the command line `flow`, and a tool endpoint with
  a surface to use workflows and one to build drafts.

Operating notes: [`docs/operations/`](docs/operations/) (notifications,
bundles, links of add-ons, recovery, limits, security profile, emergency
stop and platform halt, runbooks).

## Installation

Flow ships in two editions:

| Edition | Where | Status | Handbook |
|---|---|---|---|
| papaia add-on | [`deploy/papaia-addon/`](deploy/papaia-addon/) | supported: Flow installed as an add-on of the papaia platform | [Install](deploy/papaia-addon/README.md#install) |
| Standalone | [`editions/standalone/`](editions/standalone/) | experimental: Flow without the platform, installed with `flowctl install` | [Installation](editions/standalone/docs/handbuch.md#installation) (German) |

The add-on is installed and started by the installer of the papaia core
(`papaia-ctl addon install papaia-flow`, then `papaia-ctl addon start
papaia-flow`); no file is edited by hand. The handbook names the questions of
the installer and the checks after the first start (`doctor`, `smoke`); the
manifest requires core 1.13.0 or later.

The standalone edition is experimental in this release: it is included for
evaluation and is not covered by the release acceptance. Its installation,
backup, restore and upgrade are described in
[`editions/standalone/README.md`](editions/standalone/README.md) and in its
handbook.

Every image of both deliveries is pinned by version and digest; the Flow image
`ghcr.io/fidonis/papaia-flow:0.2.0` is built for amd64 and arm64 and carries
`LICENSE`, `NOTICE` and `THIRD_PARTY_LICENSES.md` under
`/usr/share/doc/papaia-flow/`.

## Upgrade

Read the release's section of [CHANGELOG.md](CHANGELOG.md) first, in
particular its upgrade notes.

- **Add-on**: `papaia-ctl addon upgrade` keeps the volumes; flow-control
  migrates the database at the start, before any other service connects.
  Backup and restore go through the core. Section
  [Upgrade](deploy/papaia-addon/README.md#upgrade) of the add-on handbook.
- **Standalone** (experimental): `./flowctl upgrade --version=X.Y.Z` over the
  unpacked delivery of the new version prints the upgrade notes first, takes
  and verifies a backup, loads the pinned images and restarts. Section
  [Upgrade](editions/standalone/docs/handbuch.md#upgrade) of the handbook.

From 0.1.0: check the first administrator (`PAPAIA_FLOW_BOOTSTRAP_ADMIN`,
standalone `FLOW_BOOTSTRAP_ADMIN`) before the upgrade, and run `papaia-ctl
realm keys apply papaia-flow` once after the upgrade of the add-on.

## Repository layout

| Path | Content |
|---|---|
| `services/` | Backend services (`flow-api`, `flow-control`, `flow-worker`, `flow-ingress`, `flow-edge`, `flow-egress`) |
| `packages/` | Shared Python packages (definition format, policy, provider SDK, CLI) |
| `apps/` | Console with the web editor (React, Vite, TypeScript) |
| `deploy/compose/dev/` | Local development environment: PostgreSQL and a development Keycloak with synthetic users |
| `spikes/` | M0 experiments; throw-away code that never moves into the product unreviewed |
| `docs/adr/` | Architecture decision records |
| `docs/m0/` | M0 measurement records with raw data and the command to repeat each run |
| `docs/traceability.md` | Requirement ID, status, test and commit |
| `docs/upstream/` | Change proposals (with patches) for other papAIa modules |
| `docs/provenance/` | Provenance records and clean-room declarations |
| `docs/cra/` | Cyber Resilience Act technical file (started in M0) |
| `scripts/` | Repository checks used by `make lint` and CI |
| `editions/standalone/` | Separable standalone edition, experimental in this release (ADR 0109): only what an installation needs without the platform; own uv project, MIT like the rest (ADR 0181) |

## Development

Requirements: Python 3.12+ with [uv](https://docs.astral.sh/uv/), Docker with
Compose v2, `shellcheck`. `hadolint` is optional locally (CI runs it).

```bash
make bootstrap      # install the Python tool chain (uv sync)
make lint           # repository checks, ruff, mypy, yamllint, shellcheck
make test           # unit tests of the repository checks and the dev environment
make core-isolated  # lint and tests of the committed tree without editions/
make standalone-smoke  # edition installed offline into a container of the Flow image
make addon-smoke    # add-on bundle next to a throw-away identity provider
make secrets        # secret scan over the full history (gitleaks, else its pinned image)
make image-build    # release image for amd64 and arm64 (docs/operations/images.md)
make image-scan     # vulnerability scan of the built and the pinned images; fixable "critical" and "high" fail
make dev-up         # PostgreSQL + Keycloak with synthetic users (deploy/compose/dev)
make dev-smoke      # smoke test against the running dev environment
make dev-down
make design         # kit design check of the console's pages, both themes (Chromium)
make console-a11y   # accessibility, keyboard, reflow and zoom of the console's pages (Chromium)
```

`make lint` includes the platform checks of papaia-kit (`tools/kit`, wheel
pinned with its hash in `tools/kit/kit.lock`, the same release as the
services): the word check, the static
suite over the server code (exceptions with reason and expiry in
`static-exceptions.toml`), the manifest suite over the section `exposes:` of
the add-on manifest and the license check of the npm lock files
(`license-exceptions.toml`). It also checks that the add-on bundle is complete
(`make check-bundle`: required files, every mounted file, images, services and
variables) and that an app under `apps/` runs its unit tests with at least
70 % line coverage and its browser tests in CI (`make check-ci-surfaces`; no
app exists yet, so nothing is held to that gate so far).

The console carries kit 0.5.0 (MIT): the wheel under
`vendor/papaia-kit/0.5.0/` (`vendor/papaia-kit/kit.lock`) for flow-api and the
npm package under `vendor/papaia-kit/js/` (`kit-js.lock`) for the console and
the design check, both the kit's release build of one commit, copied
unchanged. The check tool under `tools/kit` runs the same wheel, so Flow names
one kit version; `scripts/tests/test_kit_lock.py` holds the lock files, the
pins and the license list to it.
`make design` builds the console, serves it with synthetic data on loopback
(`apps/console/e2e/design_serve.py`) and runs `pk-conform --design` of the
vendored package over the pages of `ui/pages.yaml` in both themes. Findings
that only the page rebuild removes are listed in `ui/design-known.yaml`, each
with its ticket; `scripts/check_design.py` decides. The job needs no checkout
of the kit and no secret.
`make console-a11y` checks the built console in Chromium against the same
synthetic data and against the stand-in that decides approvals and takes form
submissions (`apps/console/e2e-a11y/`, FLO-13, PLT-75): axe with the kit's
baseline and `ui/a11y-known.yaml` on every page of `ui/pages.yaml` in both
themes, at rest and with every menu and dialog open; the page structure; the
tab order, no keyboard trap and a focus outline of at least 2 px with 3:1 at
every stop; no transition with reduced motion; reflow at 390 and 320 px and at
200 % zoom with the text spacing of WCAG 1.4.12 forced; the editor at
1280 × 800 with a step open and its fixed sentence below 1024 px; deciding a
task and filling in a form at 390 px; the leitweg with the keyboard only. A
fixture page with one planted violation per check proves that each check
finds what it looks for. CI runs it on pull requests into `releases/*`.

The pull request run in CI holds only checks that need no environment of their
own: lint, tests, database tests, the core without the edition, the standalone
edition (lint, tests and a container smoke test without a network), image
build and scans. The smoke tests against the development stack and of the
add-on bundle next to an identity provider run at the pairing level in the
nightly workflow. No job is optional or allowed to fail.

The development environment uses only synthetic identities and placeholder
secrets. Copy `deploy/compose/dev/.env.example` to `.env` before the first
`make dev-up` if you want to override defaults; never commit `.env`.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Every commit carries a `Signed-off-by`
trailer (DCO 1.1). The clean-room rules in [docs/clean-room.md](docs/clean-room.md) are binding
for every contributor.

## License

[MIT](LICENSE). Trademarks: see [TRADEMARK.md](TRADEMARK.md). Third-party
licenses: [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).

The MIT license covers `editions/standalone/` as well (see its
[LICENSE](editions/standalone/LICENSE) and ADR 0181). Nothing outside that
directory depends on it; `make core-isolated` builds and tests
the core without it.
