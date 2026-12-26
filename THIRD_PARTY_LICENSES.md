# Third-party licenses

This file lists the third-party components of papaia Flow 0.2.0: the contents
of the Flow image `ghcr.io/fidonis/papaia-flow:0.2.0` and every image the two
deliveries (`deploy/papaia-addon/`, `editions/standalone/`) pin, followed by
the tools that build and check the repository and are never shipped. The
image carries this file, [`NOTICE`](NOTICE) and [`LICENSE`](LICENSE) under
`/usr/share/doc/papaia-flow/`.

The lists of the images were reconciled on 2026-11-26 with CycloneDX lists
written by Trivy 0.69.1: of the release image for linux/amd64 and linux/arm64
(`make image-build image-sbom`; both platforms hold the same packages) and of
each pinned image for linux/amd64 (`trivy image --format cyclonedx` with the
pinned reference). The CycloneDX lists of the release image are attached to
the release.

`make lint` runs `scripts/check_licenses.py` against
[`license-allowlist.toml`](license-allowlist.toml) for every locked Python
environment (C4-03) and `scripts/check_release.py`, which fails when an image
the deliveries pin has no row below. Regenerate the Python tables with
`uv run python scripts/check_licenses.py --project . --markdown`.

## Flow image `ghcr.io/fidonis/papaia-flow:0.2.0`

### Base and system packages

| Component | Version | License | Note |
|---|---|---|---|
| `python` (base image) | 3.12.16-slim-trixie | PSF-2.0 (Python) | pinned by digest in `deploy/images/flow/Dockerfile`; the interpreter under `/usr/local`, with `pip` 25.0.1 (MIT) of the base image |
| Debian packages of the base | Debian 13.7, 87 packages | per package in `/usr/share/doc/<package>/copyright` of the image | system libraries and programs of the base image, unmodified: among them `libc6` 2.41 (LGPL-2.1-or-later and others), `libssl3t64` and `openssl` 3.5.7 (Apache-2.0), `bash` 5.2.37 and `coreutils` 9.7 (GPL-3.0-or-later), `libsqlite3-0` 3.46.1 (public domain), `ca-certificates` (MPL-2.0), `tzdata` (public domain), `zlib1g` (Zlib), `libzstd1` 1.5.7 (BSD-3-Clause or GPL-2.0-only); `libzstd1` and `zlib1g` upgraded to the fixed versions of `deploy/images/images.toml` |

The GPL programs of the base (shell and core utilities among them) run as
separate programs; no Flow code links against them.

### Python runtime (`/opt/flow`)

The packages `papaia-flow-*` (MIT) and their dependencies, as `uv.lock` pins
them and the CycloneDX list of the image names them.

| Package | Version | License (metadata) | Note |
|---|---|---|---|
| anyio | 4.16.0 | MIT | via starlette and httpx |
| asyncpg | 0.32.0 | Apache-2.0 | ADR 0027; execution layer; driver of the provider `sql` (spec 4.7) |
| attrs | 26.1.0 | MIT | via jsonschema |
| certifi | 2026.10.23 | MPL-2.0 | via httpx; CA bundle, unmodified; exception per ADR 0019 |
| cel-expr-python | 0.1.4 | Apache-2.0 | ADR 0002; statically links abseil (Apache-2.0), protobuf, the ANTLR4 runtime and RE2 (BSD-3-Clause); their license texts are not in the wheel and are given in `NOTICE` |
| cffi | 2.1.1 | MIT-0 | via cryptography |
| click | 8.5.1 | BSD-3-Clause | via uvicorn |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause (Apache-2.0 chosen) | ADR 0034; Flow CA, ed25519 signatures of deliveries and step tokens; the wheel statically links OpenSSL (Apache-2.0), named in `NOTICE` |
| h11 | 0.16.0 | MIT | via uvicorn and httpcore |
| httpcore | 1.0.9 | BSD-3-Clause | via httpx |
| httpx | 0.28.1 | BSD License (metadata); BSD-3-Clause per `LICENSE.md` | ADR 0031; pull jobs of the Flow side, provider toolkit, conformance tool |
| idna | 3.20 | BSD-3-Clause | via httpx |
| Jinja2 | 3.1.6 | BSD-3-Clause | via papaia-kit (templates of the shell and the macros of flow-api's own pages) |
| jsonschema | 4.26.0 | MIT | |
| jsonschema-specifications | 2025.9.1 | MIT | via jsonschema |
| MarkupSafe | 3.0.4 | BSD-3-Clause | via Jinja2 |
| pycparser | 3.12 | BSD-3-Clause | via cffi |
| pypdf | 7.4.1 | BSD-3-Clause | provider `docs` (PDF text); license checked in `LICENSE` of the wheel and the PyPI metadata (`License-Expression: BSD-3-Clause`), listed as allowed in spec 4.7; pure Python, no further runtime dependency on Python 3.12 |
| pymodbus | 3.16.1 | BSD-3-Clause (metadata "BSD License") | provider `modbus` (spec 4.7, FA-36); license checked in `LICENSE` at tag v3.16.1 of github.com/pymodbus-dev/pymodbus (BSD three-clause text) and the PyPI metadata; no runtime dependency for Modbus TCP (pyserial only for the serial variant, not used) |
| paho-mqtt | 2.1.0 | EPL-2.0 OR BSD-3-Clause (EDL-1.0; BSD-3-Clause chosen) | provider `mqtt` (spec 4.7, FA-36); license checked in `LICENSE.txt`, `epl-v20` and `edl-v10` at tag v2.1.0 of github.com/eclipse-paho/paho.mqtt.python ("dual licensed under the Eclipse Public License 2.0 and the Eclipse Distribution License 1.0"; EDL-1.0 is the BSD three-clause text); no runtime dependency (PySocks optional, not used) |
| papaia-kit | 0.5.0 | MIT | ADR 0132, ADR 0136, ADR 0148; audit writer and outbox, catalog reader of the platform, frame and macros of the console; the kit's release build, unchanged, with its `LICENSE` and `THIRD_PARTY_LICENSES.md` in the dist-info; wheel under `vendor/papaia-kit/`, kit commit and SHA-256 in `vendor/papaia-kit/kit.lock` |
| papaia-connect-client | 0.1.0 | MIT | ADR 0158; the client modules of the connection registry `papaia-connect` 0.1.0 (tag v0.1.0), unchanged; wheel under `vendor/papaia-connect/`, source commit and SHA-256 in `vendor/papaia-connect/connect.lock` |
| PyJWT | 2.15.1 | MIT | via papaia-kit |
| PyYAML | 6.0.3 | MIT | also used by the tool chain |
| referencing | 0.37.0 | MIT | via jsonschema |
| rpds-py | 2026.9.1 | MIT | via referencing; compiled Rust extension; the 17 crates it links (MIT OR Apache-2.0, MIT, Apache-2.0 WITH LLVM-exception, Unicode-3.0) are listed in the CycloneDX file under `sboms/` of its dist-info |
| starlette | 1.11.2 | BSD-3-Clause | ADR 0031; HTTP binding of both contract sides |
| typing_extensions | 4.16.0 | PSF-2.0 | via referencing; also used by the tool chain |
| uvicorn | 0.58.0 | BSD-3-Clause | ADR 0031; serves the shipped providers and the Flow services behind mTLS (ADR 0034) |

### Console (`/opt/flow-console`)

The built console; only the bundled JavaScript reaches the image.

Checked by `make check-licenses` against `apps/console/package-lock.json`.

| Package | Version | License |
|---|---|---|
| `react`, `react-dom` | 19.3.1 | MIT |
| `scheduler` | 0.28.0 | MIT |
| `@papaia/kit` | 0.5.0 | MIT |
| `@xyflow/react` (React Flow) | 12.12.1 | MIT |
| `@xyflow/system` | 0.0.84 | MIT |
| `classcat` | 5.0.5 | MIT |
| `zustand` | 4.5.7 | MIT |
| `use-sync-external-store` | 1.7.0 | MIT |
| `d3-color`, `d3-dispatch`, `d3-drag`, `d3-interpolate`, `d3-selection`, `d3-timer`, `d3-transition`, `d3-zoom` | 3.x | ISC |
| `d3-ease` | 3.0.2 | BSD-3-Clause |

The editor canvas keeps the React Flow attribution visible (ADR 0003,
ADR 0154). The fonts (IBM Plex Sans, IBM Plex Mono, Manrope; OFL-1.1) and
symbols (Lucide, ISC) of the console and of flow-api's own pages come from
papaia-kit and ship in its wheel with their license texts; the kit's
`THIRD_PARTY_LICENSES.md` in its dist-info lists each file.
Development-only packages of the console (test and build tools, among them
`@testing-library/user-event` 14.6.1, MIT) are not shipped.

The design check (`make design`, CI job `design`) installs the browser tools
of the kit's npm package into `.pk/` with `scripts/design/package-lock.json`:
`playwright-core` 1.65.1 (Apache-2.0) and `axe-core` 4.14.1 (MPL-2.0), the
versions the kit pins in `contract/specimen.yaml`. They are check tools only
and never shipped.

## Images the deliveries pin

Each image is pinned by version and digest in the compose files of the
deliveries and pulled unmodified from its registry; Flow does not
redistribute it, link against it or change it. Each runs as a separate
service in its own container (the rule for separately running third-party
services of the license policy, ADR 0019).

`postgres` is the exception: the deliveries name
`ghcr.io/fidonis/papaia-flow-postgres`, the official image without its helper
`gosu` (ADR 0220). Fidonis redistributes the server and the Debian packages of
the base unchanged; their license texts are in the image under
`/usr/share/doc/*/copyright`, their sources at `snapshot.debian.org` and
`apt.postgresql.org`.

| Image | Version | License | Delivery | Contents (CycloneDX list) |
|---|---|---|---|---|
| `postgres` | 18.7 | PostgreSQL License (server); Debian 13.8 base with GPL and LGPL system programs | add-on (`flow-db`), standalone (`flow-db`) | `postgresql-18` 18.7 (PostgreSQL), 148 Debian packages |
| `prom/prometheus` | 3.17.0 | Apache-2.0 | add-on (`flow-prometheus`) | Prometheus 3.17.0 and 445 Go modules; no OS packages |
| `alpine/socat` | 1.8.1.3 | GPL-2.0-only WITH OpenSSL-Exception (socat); Alpine 3.25.1 base | add-on (`flow-*-link`, `flow-link-in`, `flow-notice-out`: forwarders between Flow's networks) | `socat` 1.8.1.3, 20 Alpine packages (busybox GPL-2.0-only, musl MIT and others) |
| `nginx` | 1.31.11-alpine-slim | BSD-2-Clause (nginx); Alpine 3.24.4 base | standalone (`flow-edge`, `flow-edge-cert`: TLS edge) | `nginx` 1.31.11 without the dynamic modules, 21 Alpine packages |
| `quay.io/keycloak/keycloak` | 26.8.4 | Apache-2.0 | standalone (bundled identity provider) | Keycloak 26.8.4 with 515 Java libraries (the CycloneDX list names no license for them), OpenJDK 21.0.13 (GPL-2.0-only WITH Classpath-exception-2.0), 44 RPM packages of the base (Red Hat 9.9) |

`alpine/socat` is the only pinned image with a copyleft license for its main
program. It forwards connections unchanged as its own process; Flow neither
ships nor links it.

## Development and test images (never shipped)

Images of the development environment (`deploy/compose/dev/`), the test
database and the provider tests. None is part of a delivery.

| Image | Version | License | Source checked |
|---|---|---|---|
| `postgres` | 18.7 | PostgreSQL License (server); Debian base image with GPL system programs | image labels and `/usr/share/doc/*/copyright`; the base of the image of the deliveries (above) |
| `quay.io/keycloak/keycloak` | 26.7.0 | Apache-2.0 | `/opt/keycloak/LICENSE.txt` in the image; pinned as in papaia Core |
| `prom/prometheus` | 3.17.0 | Apache-2.0 | `/LICENSE` in the image `prom/prometheus:v3.17.0`; pinned as in papaia Core; the same image as the add-on (above) |
| `axllent/mailpit` | 1.27.10 | MIT | `LICENSE` at tag v1.27.10 of the source repository; demonstration mail server of the dev profile `flow-mail`, listed in spec 4.7 |
| `greenmail/standalone` | 2.1.14 | Apache-2.0 | `license.txt` at tag release-2.1.14 of github.com/greenmail-mail-test/greenmail; IMAP demonstration mailbox of the dev profile `flow-mail` and IMAP test server of `test_mail_inbox.py` |
| `eclipse-mosquitto` | 2.0.22 | EPL-2.0 OR EDL-1.0 (BSD-3-Clause) | `LICENSE.txt` at tag v2.0.22 of github.com/eclipse-mosquitto/mosquitto ("dual licensed under the Eclipse Public License 2.0 and the Eclipse Distribution License 1.0"); MQTT broker of the dev profile `flow-mqtt` and test broker of `test_mqtt.py` |

## Python — repository tool chain (build and test only, never shipped)

| Package | Version | License (metadata) | Scope |
|---|---|---|---|
| ast_serialize | 0.13.1 | MIT | dev |
| coverage | 7.17.3 | Apache-2.0 | dev |
| iniconfig | 2.3.1 | MIT | dev |
| librt | 0.16.0 | MIT | dev |
| mypy | 2.4.1 | MIT | dev |
| mypy_extensions | 1.2.0 | MIT | dev |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause | dev |
| pathspec | 1.1.1 | MPL-2.0 | dev |
| pluggy | 1.7.0 | MIT | dev |
| Pygments | 2.21.0 | BSD-2-Clause | dev |
| pytest | 9.2.0 | MIT | dev |
| pytest-cov | 7.1.0 | MIT | dev |
| ruff | 0.17.5 | MIT | dev |
| types-jsonschema | 4.26.0.20261006 | Apache-2.0 | dev |
| types-PyYAML | 6.0.12.20261113 | Apache-2.0 | dev |
| yamllint | 1.38.0 | GPL-3.0-or-later | dev, standalone tool (ADR 0019) |

## Repository check tools (never shipped)

`tools/kit` is a uv project of its own that runs papaia-kit for the word
check, the static suite and the license check of the npm lock files
(`make lint`). The kit wheel is pinned with its SHA-256 in
`tools/kit/kit.lock`; it is the same release, commit and wheel as the services
use. `make check-licenses` checks this environment against the allowlist as
well.

| Package | Version | License (metadata) | Note |
|---|---|---|---|
| attrs | 26.1.0 | MIT | via jsonschema |
| cffi | 2.1.1 | MIT-0 | via cryptography |
| cryptography | 46.0.7 | Apache-2.0 OR BSD-3-Clause | via papaia-kit |
| jsonschema | 4.26.0 | MIT | via papaia-kit |
| jsonschema-specifications | 2025.9.1 | MIT | via jsonschema |
| Jinja2 | 3.1.6 | BSD-3-Clause | via papaia-kit |
| MarkupSafe | 3.0.4 | BSD-3-Clause | via Jinja2 |
| papaia-kit | 0.5.0 | MIT | check tool, the vendored wheel of the services |
| pycparser | 3.12 | BSD-3-Clause | via cffi |
| PyJWT | 2.15.1 | MIT | via papaia-kit |
| PyYAML | 6.0.4 | MIT | via papaia-kit |
| referencing | 0.37.0 | MIT | via papaia-kit |
| rpds-py | 2026.9.1 | MIT | via referencing |

The secret scan (`make secrets`) runs gitleaks 8.30.1 (MIT, license of
github.com/gitleaks/gitleaks), in CI as the release archive verified against
the SHA-256 in `.github/workflows/ci.yml`, locally from PATH or as the image
pinned by digest in the `Makefile`.

The image scan and the list of contents (`make image-scan`, `make image-sbom`,
`make deps-scan`) run Trivy 0.69.1 (Apache-2.0, license of
github.com/aquasecurity/trivy); signing (`make image-sign`) runs cosign 2.4.1
(Apache-2.0, license of github.com/sigstore/cosign). Both run as containers
pinned by digest in the `Makefile`. The image build installs the build backend
hatchling 1.33.0 (MIT) with packaging, pathspec, pluggy, tomlkit and
trove-classifiers, pinned with hashes in
`deploy/images/flow/build-constraints.txt`; none of them is part of the image.

## M3 designs (clickable mock-ups, never shipped)

npm dependencies of `design/m3` are the runtime set of spike (d) without
`@dagrejs/dagre` (`@xyflow/react`, `react`, `react-dom`, `yaml`, all MIT or
ISC) plus its build and test tools (`lightningcss`, MPL-2.0, build only, as
in spike d). The full list with licences is
`docs/m3/raw/npm-licenses.md`, written and checked against
`license-allowlist.toml` by `design/m3/scripts/licenses.mjs`
(`make design-m3-check`).

### Files copied into `design/m3/src/papaia/`

So that the designs look like the rest of papaia, these files are copied
unchanged (apart from a header naming the source and, in `fonts.css`, the
font paths) from papaia Studio, `apps/console`:

| Files | Source | Licence |
|---|---|---|
| `tokens.css`, `base.css`, `layout.css`, `components.css`, `fonts.css` | `apps/console/src/styles/` | Apache-2.0, Fidonis GmbH |
| `icons.ts` (subset of 70 icons) | `apps/console/src/components/icons/lucide.ts` (Lucide 0.460.0) | ISC, text below |
| `fonts/inter-*.woff2`, `fonts/LICENSE.inter.txt` | `apps/console/src/assets/fonts/` | SIL Open Font License 1.1 |
| `fonts/jetbrains-mono-*.woff2`, `fonts/LICENSE.jetbrains-mono.txt` | `apps/console/src/assets/fonts/` | SIL Open Font License 1.1 |

The OFL-1.1 texts travel with the fonts (`fonts/LICENSE.*.txt`); the fonts
are used unmodified and under their original names.

Round 3 adds the papaia brand layer:

| Files | Source | Licence |
|---|---|---|
| `fonts/manrope-{600,700,800}.woff2` | Manrope, unmodified binaries as self-hosted on the Fidonis website; upstream `google/fonts`, `ofl/manrope` | SIL Open Font License 1.1, copyright 2018 The Manrope Project Authors; text in `fonts/LICENSE.manrope.txt` (from `google/fonts`, `ofl/manrope/OFL.txt`) |
| `fonts/plexsans-{400,500,600,700}.woff2` | IBM Plex Sans, unmodified binaries as self-hosted on the Fidonis website; upstream `IBM/plex` | SIL Open Font License 1.1, copyright 2017 IBM Corp., Reserved Font Name "Plex"; text in `fonts/ibm-plex/LICENSE` (from `IBM/plex`, `LICENSE.txt`) |
| `src/brand.tsx`, the four-square mark (redrawn as inline SVG, same geometry and colours) | papaia, `src/infra/keycloak/themes/papaia/login/resources/img/papaia-logo.svg` | MIT, Fidonis GmbH |
| Wordmark with product name and the default tagline "by Fidonis", configurable name, tagline, logo and primary colour | pattern of papaia-manager (`templates/base.html`, `core/settings_store.py`, `DEFAULT_TAGLINE`); no code copied | MIT, Fidonis GmbH |
| `icons.ts`: 18 further icons from the papaia Studio set, and `star`, `grip-vertical`, `sticky-note`, `archive`, `share-2`, `qr-code`, `frame` added by hand from Lucide 0.460.0 | papaia Studio `lucide.ts`; Lucide 0.460.0 | ISC, text below |

The papaia Studio console uses its own placeholder mark; it is not copied.

Notice of papaia Studio (Apache-2.0, section 4 (d)):

```text
papaia Studio
Copyright 2026 Fidonis GmbH and contributors

This product is licensed under the Apache License, Version 2.0 (the "License").
You may not use this product except in compliance with the License. A copy of
the License is included in the LICENSE file and is available at
http://www.apache.org/licenses/LICENSE-2.0

The console bundles the following third-party assets, vendored as files:

- Inter, copyright 2016 The Inter Project Authors, SIL Open Font License 1.1
- JetBrains Mono, copyright 2020 The JetBrains Mono Project Authors, SIL Open
  Font License 1.1
- Lucide icons, copyright Lucide Contributors and Cole Bemis, ISC License
```

Lucide licence:

```text
ISC License

Copyright (c) for portions of Lucide are held by Cole Bemis 2013-2022 as part of Feather (MIT). All other copyright (c) for Lucide are held by Lucide Contributors 2022.

Permission to use, copy, modify, and/or distribute this software for any
purpose with or without fee is hereby granted, provided that the above
copyright notice and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
```

React Flow (`@xyflow/react`, MIT) asks to keep its attribution unless one
is a subscriber; its MIT licence allows hiding it. The designs hide it on the
canvas (`proOptions.hideAttribution`) and name React Flow on the licence page
(`#/lizenzen`).

## M0 spikes (throw-away, never shipped)

Python dependencies are listed per spike in `spikes/<x>/README.md` and
`docs/m0/MP-<x>.md` and checked by `make check-licenses` (every `spikes/*/uv.lock`).
npm dependencies of `spikes/d-editor` are listed in `docs/m0/raw/d/npm-licenses.md`
(checked by `spikes/d-editor/scripts/licenses.mjs`; `make check-licenses` does not
cover npm yet — to be added in M1).

Notable entries:

| Component | Spike | License | Note |
|---|---|---|---|
| `cel-expr-python` 0.1.4 | c | Apache-2.0 (wheel `LICENSE`, metadata) | statically links abseil, protobuf, ANTLR4 runtime, RE2; their license texts are not in the wheel — to be resolved for the SBOM |
| `cel-python` 0.5.0 | c | Apache-2.0 (license file only, no metadata) | kept in a non-default dependency group; not on the allowlist |
| `paho-mqtt` 2.2.0 | f | EPL-2.0 OR BSD-3-Clause | BSD-3-Clause option used |
| `certifi` | b, f | MPL-2.0 | exception per ADR 0019 |
| `lightningcss` | d | MPL-2.0 | build only |
| Mosquitto (image `eclipse-mosquitto`, spike f; Alpine package, spike g) | f, g | EPL, as checked in the image (see MP-f, MP-g) | separate test service |
| Samba (in the spike image `flow-spike-g-tools`) | g | GPL-3.0-or-later AND LGPL-3.0-or-later | standalone SMB test service only, never part of an artefact |
| busybox, iproute2 (Alpine base of spike images) | g | GPL-2.0 | system programs of the base image, test only |
