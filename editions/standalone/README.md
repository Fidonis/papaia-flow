# papaia Flow — standalone edition

> **Experimental.** The standalone edition is experimental in this release:
> it is included for evaluation and is not covered by the release acceptance.
> The add-on (`deploy/papaia-addon/`) is the supported way to run Flow.

Flow is integrated into the papaia platform by default; the add-on
(`deploy/papaia-addon/`) is the reference path. This directory holds what an
installation needs only when it runs **without** the platform, for example
at an operator of critical infrastructure with its own identity provider,
secret store and backup (ADR 0109).

> **License: MIT**, like the rest of the repository (ADR 0181). See
> [LICENSE](LICENSE).

## The delivery

An operator unpacks this directory on a Linux host with Docker Engine and
Docker Compose v2 and runs one command:

```bash
./flowctl install --host flow.example.com   # preflight, secrets, start, address
./flowctl install --host flow.example.com --idp=external \
    --issuer https://login.example.com/realms/works --admin <person id>
./flowctl smoke                             # checkpoints, protocol in logs/
./flowctl check-accounts --file FILE        # external issuer: the three check accounts
./flowctl backup --recipient age1...        # one archive with checksum in backups/
./flowctl restore ARCHIVE [--identity=FILE] # onto an empty place, same version
./flowctl upgrade --version=X [--yes]       # notes, backup, images, restart, smoke, way back
./flowctl model-gateway --url URL --key-file FILE --models LIST  # enter a model gateway
./flowctl edge-reload                       # serve the certificate in config/tls
./flowctl uninstall [--purge]               # --purge also deletes data and secrets
```

| Path | Content |
|---|---|
| `flowctl` | life cycle of the installation (shell, needs nothing but the container runtime) |
| `docker-compose.yml`, `.env.example` | services and settings of the delivery |
| `db/`, `pki/`, `idp/`, `edge/`, `flow/` | files the services mount read-only |
| `backup/archive.py` | packs, verifies and unpacks the backup archive inside a container of the Flow image |
| `upgrade-notes.txt` | incompatible changes per version, printed by `flowctl upgrade` before it starts |
| `docs/handbuch.md` | operations handbook (German) |
| `acceptance/` | scripted acceptance SA-01 to SA-13 (`sa_run.py`) and its run in Lima VMs (`sa-lima.sh`) |
| `VERSION` | version of the delivery, the tag of the Flow image |

The delivery brings its own PostgreSQL and TLS edge; only the edge publishes
ports (https, and http for the redirect to https). `flowctl` stops before any
change when Docker Compose v2 is missing, a port of the edge is taken or
remains of an earlier installation exist; it writes random secrets to
`secrets/` (mode 0600) and never prints them; installing again changes
neither secrets nor settings (ADR 0138).

Identity is one of two ways (ADR 0140). **Bundled** (default): the identity
provider of the delivery with exactly one administrator of Flow, named at
the installation, whose first password is a random secret to be changed at
the first sign-in. **External**: an OIDC issuer the installer does not
manage; its discovery document is checked before any change, the services
reach only its address through `flow-egress`, and without token exchange
(RFC 8693) a step as the person against an OIDC target is refused when a
workflow is checked. The edge serves a certificate of the Flow CA or the one
the operator puts into `config/tls` (`flowctl edge-reload`, no restart).

`flowctl backup` writes one archive with its SHA-256 next to it: database
dump (Flow and the bundled identity provider), keyring, certificate
authority, files, settings and secrets, encrypted in the age format to the
recipients given; without a recipient only with `--unencrypted`. `flowctl
restore` reads the whole archive before it writes anything, refuses a wrong
checksum and an archive without key material, and removes everything again
when a later step fails. `flowctl upgrade` prints the incompatible changes
first, draws a backup, loads the pinned images, restarts and runs the smoke
test; when that fails the version before runs again, as it was or restored
from the backup, and the output says which (ADR 0143). The version before
is never started on a database the release has migrated already; the backup
is restored instead, also when the upgrade was cut off and is repeated; no
volume is removed before the backup has been read in full. Install, backup,
restore, upgrade and uninstall exclude each other. The key of the delegations
(volume `flow-delegation-key`) is never in an archive: a restore ends every
delegation of the backup before the services start, and persons grant again
on the grant page, which flow-control serves through flow-api (ADR 0172).

The smoke test checks the installation itself: services, readiness, the paths
the edge forwards, the redirect of http, the refusal of a call without a
token and, with the bundled provider, the refusal of default passwords. It
signs three check persons in at the console with the code flow (PKCE S256):
with the bundled provider it creates them for its run (`flow-idp-setup
check-persons create`, random passwords in a 0600 file of `run/`) and
removes them and their sessions at its end; with an external issuer it uses
the three password-only check accounts of the operator (`flowctl
check-accounts`) and creates nothing. Check persons get the check grant
only and are never counted as persons (manual, section "Prüfkonten"). As
the three of them, through their console sessions, it then runs the example
workflow in the check folder (A submits, B reviews, C approves as the data
owner of the check folder, webhook, approval by B, completion), checks the
webhook without token, the schedule without service account, the
self-approval and the audit chain, and compares the counts of persons,
workflows and connections before and after (manual, section "Rauchtest").

## What belongs here

- deploy artefacts of a standalone installation (compose files, image
  configuration);
- an installer;
- backup and high-availability tooling;
- a bundled IdP configuration;
- the operations documentation of a standalone installation.

## What does not belong here

- Adapters. Generic OIDC (discovery, claim mapping), SCIM, the secret
  stores, the connection registry and the model gateway are core code under
  MIT, so the integrated path never depends on this directory.
- Runtime license checks or feature switches. The core selects adapters by
  kind (`FLOW_STEP_TOKENS`, `FLOW_DIRECTORY_READER`, `FLOW_SECRET_STORE`) and
  never asks which edition runs. The edition can add an adapter as an entry
  point `<port>.<kind>` of the group `papaia_flow.adapters`.

## Boundary

- The edition may import the core; nothing outside `editions/` imports
  `papaia_flow_standalone` or names this distribution
  (`make check-edition-boundary`, part of `make lint`).
- `make core-isolated` builds and tests the core from a tree without
  `editions/`.
- This is its own uv project, not a member of the root workspace.

## Development

```bash
make edition-lint   # ruff, mypy, shellcheck and the license allowlist of the edition
make edition-test   # tests of the edition (flowctl against a recorded container runtime)
make standalone-smoke  # wheel of the edition in a container of the Flow image
```

`make standalone-smoke` builds the Flow image from the working tree, installs
the wheel of the edition into a container of it without a network and without
dependencies (not root, read-only file system, no capabilities) and checks
that the edition imports next to the core, that every adapter it registers
loads and names a port of the core, and that the core starts. CI runs the
three targets on every change.

The acceptance SA-01 to SA-13 of an installation is scripted in
`acceptance/`: `sa_run.py` runs the steps of one clean machine (`first`,
`restore`, `external`) against `./flowctl` and writes a protocol (JSON) with
commit, version, image digests and per step result, time and checks;
`merge` joins the three protocols, which pass only when every step passed.
What the delivery cannot do itself (the browser test of SA-06, reading the
connected services, the stock of SA-09 to SA-11, the group change at the
foreign provider) comes from the test harness as `--actor PROGRAM`.
`sa-lima.sh` runs the whole procedure in three fresh Lima VMs on a test
host (manual, section "Abnahme"). CI does not run it: it needs VMs.
