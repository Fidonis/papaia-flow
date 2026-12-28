# Images, versions and supply chain

How the images of a Flow delivery are named, built, listed, scanned and
signed (FLO-47, PLT-36, PLT-37). The rules are checked by `make check-images`
(part of `make lint`); the configuration is `deploy/images/images.toml`.

## What a delivery names

Every `image:` of a delivery compose file (the add-on bundle under
`deploy/papaia-addon/`, and the standalone edition once it ships one) is

```text
${VARIABLE:-name:version@sha256:digest}
```

- a fixed version tag **and** the digest of the image index (amd64 and arm64);
  `latest`, `dev`, a branch name or a tag without a digest fail the check;
- the same value in `.env.example`, the same version in `papaia-app.yaml`;
- no `build:` — a delivery runs released images only.

The development environment (`deploy/compose/dev`) builds the image from the
checkout under a local tag; it is not a delivery and never shipped.

| Image | Variable | Source |
|---|---|---|
| `ghcr.io/fidonis/papaia-flow` | `PAPAIA_FLOW_IMAGE` | built here (`deploy/images/flow/Dockerfile`, target `services`) |
| `ghcr.io/fidonis/papaia-flow-postgres` | `PAPAIA_FLOW_POSTGRES_IMAGE` | built here (`deploy/images/postgres/Dockerfile`, target `postgres`): the official PostgreSQL 18 image without `gosu` |
| `alpine/socat` | `PAPAIA_FLOW_LINK_IMAGE` | upstream, pinned |
| `prom/prometheus` | `PAPAIA_FLOW_PROMETHEUS_IMAGE` | upstream, pinned |

An operator who mirrors the images sets the variables to the mirror's names
and keeps `:version@sha256:digest`; the digest is the same in every registry.

## How containers run

Every container runs with a read-only file system, `cap_drop: [ALL]`,
`no-new-privileges` and as a numeric user other than 0 (the Flow image sets
`USER 10001:10001`). Deviations are listed with their reason in
`deploy/images/images.toml`; the check fails on a deviation that is not
listed and on a listed one that no longer exists. A deviation of the rule
`capabilities` lists the capabilities, and `cap_add` of the service must be
exactly that list. The user is read as a number: `0`, `00` or `0000:1` are
root, a name is refused.

No deviation can allow any of the following; the check refuses them:

- a host namespace or the namespace of another container (`network_mode`,
  `pid`, `ipc`, `userns_mode`, `uts`, `cgroup` set to `host`, `container:<name>`
  or `service:<name>`);
- an unconfined seccomp or AppArmor profile, a switched-off label, a second
  `no-new-privileges` entry that is not `no-new-privileges:true`;
- `privileged`, devices, `group_add`, `sysctls`;
- a mount of the container runtime socket, of the host root, or of a host
  directory that holds the socket (`/var`, `/run`, `/var/run` and everything
  below the two run directories). The default of a variable counts as the
  source (`${DIR:-/run}`).

| Service | Deviation | Reason |
|---|---|---|
| `flow-pki-init` | root; `CHOWN`, `DAC_OVERRIDE`, `FOWNER` | one-shot setup without a network: writes keys into fresh volumes, hands each directory to uid 10001 and exits |

## Version

One version `X.Y.Z` per release: `version` in `deploy/papaia-addon/papaia-app.yaml`,
the package `papaia-flow-services`, the image tag, the image label
`org.opencontainers.image.version` and the git tag `vX.Y.Z`
(`python scripts/release_images.py tag vX.Y.Z` checks the tag; the release job
runs it first).

## Build

```bash
make image-build     # amd64 and arm64 into dist/images/ (OCI archive, one layout per platform)
make image-sbom      # CycloneDX list per platform into dist/images/
make image-scan      # the built image and every pinned image, each for amd64 and arm64; "critical" and "high" with a fix fail
make image-packages  # Debian packages of the built image at least at the declared fixed versions
make image-secrets   # secrets in history, settings and every layer of the built image (also deleted files)
make image-static    # the kit's static suite over the Flow code as the image ships it
make deps-scan       # every lock file (Python and npm); "critical" and "high" with a fix fail
make scan-gate-selftest  # the gate fails the seeded fixable findings and passes the seeded ones without a fix
```

The scanner and the signing tool run as containers pinned by digest, without
capabilities and as the calling user (`--user "$(id -u):$(id -g)"`, fixed in
the Makefile). The cache (`TRIVY_CACHE`, default `~/.cache/papaia-flow-trivy`),
`dist/images/` and the registry sign-in (`config.json`, mode 0600) belong to
that user; root without capabilities could neither write the first two nor
could another uid read the third.

The build is meant to be repeatable, so that the digest in the compose file
can be rebuilt from the tagged tree: bases pinned by digest, dependencies from
`uv.lock`, the build backend pinned with hashes
(`deploy/images/flow/build-constraints.txt`), all file times fixed
(`SOURCE_DATE_EPOCH=0`, `rewrite-timestamp`), hash-based byte code, no
attestation inside the index. The builder is part of the result: CI uses the
BuildKit named in `.github/workflows/images.yml`.

The image holds `packages/`, `pyproject.toml`, `uv.lock` and the build
constraints only, so writing the digest into the compose file does not change
the image.

### The PostgreSQL image

`papaia-flow-postgres` is the official image `postgres:18.7` without its Go
helper `gosu` (ADR 0220). It runs as `999:999` (postgres of the image) without
any capability and refuses to start as root. Its tag is the version of Flow;
the version of PostgreSQL stands in the base image of the Dockerfile.

Before the base moves to another digest, compare it with the one pinned until
then:

1. `postgres --version`: the same major version. A new major version needs
   `pg_upgrade` or a dump and restore, never only a new image.
2. The version of `libc6`: it sorts text, and an index built with another order
   gives wrong answers. PostgreSQL warns about a changed `collversion`; a new
   order needs `REINDEX DATABASE` in the upgrade notes of the release.

The scan treats it as an own image: a "critical" or "high" finding with a fix
takes no exception. The base is re-pinned to the rebuilt tag, or the package is
upgraded as in the Flow image.

`make image-secrets` finds two private keys in the layers of the official image:
the self-test keys inside GnuTLS and the example key of Debian's `ssl-cert`.
Both are public. `PUBLIC_KEYS` in `scripts/image_contents.py` names these files by
path and SHA-256. A new base brings new hashes: check that they are the same two
upstream files before entering them. Any other key stays a finding.

## Release

1. Set the version (manifest, packages, changelog): move the entries under
   `[Unreleased]` into the dated section `## [X.Y.Z] - YYYY-MM-DD` of both
   changelogs. `make check-release` (part of `make lint`) accepts entries
   under `[Unreleased]` between two releases; `make check-release-final`,
   which the job `release` runs before anything is pushed, refuses them.
2. `make image-build image-sbom image-scan`, then `make image-pin`: the digest
   of the build is written into the compose files and `.env.example`. Commit.
3. Tag that commit `vX.Y.Z` on the default branch. The job `release` of the
   workflow `Images` refuses a tag whose commit is not on the default branch,
   a tag that is not the manifest version, an entry of
   `security/exceptions.yaml` that is still `countersignature: pending`
   (`make check-exceptions-signed`, which names id, package and image of each;
   `make check-release-final` runs it as well) and a changelog with entries
   left under `[Unreleased]`. It then builds the archive
   again and compares its digest with the pin; `make image-push` repeats that
   comparison itself and only then issues the build that names
   `IMAGE_PUSH_PREFIX` (repository variable). The digest the registry build
   reports is compared with the pin a second time. Then the job signs the
   index and every platform image with cosign and attaches the CycloneDX lists
   as attestations (`make image-sign`). The key and its passphrase come from
   the secrets `COSIGN_PRIVATE_KEY` and `COSIGN_PASSWORD`; they are read from
   the environment and never written anywhere.
4. A digest that differs in the archive build fails the job before anything
   is pushed: pin the new digest (step 2) and tag again. If only the second
   comparison fails (the registry build differs from the archive build made
   just before it), the image is already in the registry under the version
   tag; it is not signed, the job fails and names the tag to remove.

`make image-sign` signs the reference `python scripts/release_images.py
sign-ref` prints: `IMAGE_PUSH_PREFIX` is read from the environment, must be
`host[:port][/path]` in lowercase, and is joined with the image name and the
pinned digest. A prefix of another shape stops the target before the signing
tool starts.

### Before the first release: settings of the repository

The job checks that the tagged commit is on the default branch, but that
check is part of the workflow file of the tagged commit: whoever may push a
tag can tag a commit with another workflow file. The job alone is therefore no
lock. Two settings of the repository close this, both set by the repository
owner before the first release:

1. Protect the tags `v*` (tag rule: only the release role creates, moves or
   deletes them).
2. Create the environment `release` with protection (required reviewers,
   deployment limited to the protected `v*` tags) and store
   `COSIGN_PRIVATE_KEY` and `COSIGN_PASSWORD` as secrets of that environment
   only, not of the repository. The job `release` names the environment
   `release`; without these settings the environment is created unprotected
   on the first run and protects nothing.

### Signature and the public transparency log

`make image-sign` stores the signature and the attestations in the registry
next to the image and passes `--tlog-upload=false` (`COSIGN_FLAGS`): nothing
is written to the public transparency log, because an entry there would
publish the digest and the registry path of a private repository. Verification
then names the key and skips the log lookup (`--insecure-ignore-tlog=true`
below; the name is cosign's, the signature itself is checked in full against
the public key). For a public release the owner may decide for the public log:
run the release with `COSIGN_FLAGS=` (empty) and verify without
`--insecure-ignore-tlog`.

**Open decision (repository owner, before the first release).** The default
trades traceability for privacy: without a log entry nobody outside can show
when a signature was made or that a key was used for another image, and the
verification depends on the key alone. The two choices:

| Choice | Release | Verification | Published |
|---|---|---|---|
| no public log (default today) | `COSIGN_FLAGS=--tlog-upload=false` | `--insecure-ignore-tlog=true --key <public key>` | nothing |
| public log | `COSIGN_FLAGS=` | `--key <public key>` | digest and registry path of each signed image |

Decision: open. Record the choice and its date here when it is made; a change
of the default is a change of `COSIGN_FLAGS` in the `Makefile` and of the test
that fixes it.

On a release branch (`releases/*`) the pin names the image of the current
tree: the job `images` of the workflow `Images` builds with `--verify-pin` on
every push, pull request and merge queue run into such a branch and fails on a
stale pin, with the command to re-pin (`make image-build image-pin`, or
`python scripts/release_images.py pin --digest <the digest of that build>`).
Re-pin after the last code change, commit, then tag (CONTRIBUTING.md). On the
default branch the pin may lag behind the code until the next release branch.

Verifying a pulled image:

```bash
cosign verify --insecure-ignore-tlog=true --key <public key of the release> <registry>/papaia-flow@sha256:<digest>
cosign verify-attestation --insecure-ignore-tlog=true --type cyclonedx --key <public key> <registry>/papaia-flow@sha256:<digest>
```

The public key and the digests of a release are part of the suite's bill of
materials; the platform installer checks both before it starts a container.

## Findings

### The rule

`make image-scan` (the built image and every pinned image, each for amd64 and
arm64) and `make deps-scan` (every lock file) let the scanner write its
complete JSON report: every severity, fixed and not fixed, with the list of
all packages. `scripts/scan_gate.py` decides from the reports:

- A finding of severity "critical" or "high" **with** a fixed version fails
  the run. For the Flow image and the lock files it is fixed, never excepted.
  For a third-party image it can be excepted only by a time-boxed entry
  (below).
- A finding of severity "critical" or "high" **without** a fixed version
  passes. It is listed in `no-fix.txt`, in the job output and in the step
  summary, and is read in the monthly review.
- Findings of severity "medium", "low" and "unknown" are counted, not gated.

The scans run in every pull request and every night against the default
branch and each milestone branch (workflows `Images` and `Nightly`), so a fix
published later fails the next nightly run. Before the scans, the step
`Scan gate self test` (`make scan-gate-selftest`) runs the seeded reports of
`scripts/tests/fixtures/scan/` through the gate: the seeded fixable findings
must fail it and the seeded findings without a fix must pass it and be
listed, so a gate that stopped gating fails the run.

### Report

Every run keeps the artifact `scan-reports-<run id>-<attempt>` for 90 days,
also when the gate fails the run:

| Path in the artifact | Content |
|---|---|
| `images/*.linux-<arch>.json`, `deps/lock-files.json` | complete reports of the scanner |
| `images/no-fix.txt`, `deps/no-fix.txt` | one line per "critical" or "high" finding without a fix: image (or `lock-files`), platform (or `source`), id, package, installed version, severity; tab-separated |
| `images/summary.md`, `deps/summary.md` | counts per image and platform: failing, excepted, without fix, counted |

The counts also go to the step summary of the job. The gate prints ids,
packages and versions only, never titles or descriptions of the report.

### Exceptions

`security/exceptions.yaml` holds only entries for fixable findings of a
third-party image whose distribution already ships the fixed package while
the upstream image is not rebuilt with it yet. One entry per finding and
package of one pinned digest:

```yaml
vulnerabilities:
  - id: CVE-2026-12345
    image: "postgres:18.7-trixie@sha256:<digest the deliveries pin>"
    package: libkrb5-3
    statement: >-
      Debian ships the fix (1.21.3-5+deb13u2); postgres:18.7-trixie is not rebuilt
      with it yet: sha256:<digest> is the current digest of the tag (checked
      2026-11-25, linux/amd64 and linux/arm64). Why the finding is not
      reachable in the delivery. Re-pin and delete the entry when upstream
      rebuilds.
    added: 2026-11-25
    expires: 2026-12-09        # at most 14 days after added
    countersignature: pending  # "signed YYYY-MM-DD" once the security officer signed
```

`make check-images` (part of `make lint`) and the gate refuse an entry
without a digest, for a digest the deliveries no longer pin, with a term
longer than 14 days, an `added` in the future, without the countersignature
field, or with a statement that does not name the checked tag, its current
digest, the date of the check (`checked YYYY-MM-DD`, between `added` and
today) and both platforms. The gate also fails the run for an expired entry and
for an entry that covers only findings without a fix (no fix means no entry:
`no-fix.txt` lists those findings instead). An entry holds for exactly its
image digest, package and id; it waives nothing for another digest, another
package or the Flow image. Every entry is listed for the security officer's
countersignature with the other exceptions of the repository; it counts as
pending until signed.

An entry may name its owner with `compose`, the repository-relative compose
file of the delivery that pins its image (the same meaning as `compose` of a
deviation in `deploy/images/images.toml`):

```yaml
  - id: CVE-2026-102554
    image: "quay.io/keycloak/keycloak:26.8.4@sha256:<digest the edition pins>"
    compose: editions/standalone/docker-compose.yml
    package: com.google.guava:guava
```

`compose` must be a compose file of a delivery and must pin exactly the
entry's image; any other file, a path outside the repository or a file that
pins another digest fails `make check-images` and the gate. An entry whose
image only files under `editions/` pin must name `compose`, so the core never
carries an entry without an owner. `make core-isolated` checks the core from
a tree without `editions/` (ADR 0109): there an entry an edition owns is not
held against the pins, since that tree ships none of the edition's images,
while its form (id, image digest, package, statement, dates, term,
countersignature) still is. The full tree holds every owned entry to the pins
of its compose file. Entries without `compose` are held to the pins of all
deliveries.

A pending entry acts on a milestone branch: `make lint`, the gate and the
workflow `Images` accept it there. No release tag is built with one: the job
`release` runs `make check-exceptions-signed` before anything is pushed and
fails while any entry is pending (an entry without a valid
`signed YYYY-MM-DD` counts as pending). The countersignature is the security
officer's alone.

**Upstream rebuilds.** Every tag with an exception entry is checked at least
weekly for a new digest: the workflow `Upstream` runs `make check-upstream`
every Monday on the default branch and on each milestone branch. It resolves
each tag in its registry (the index only, with an anonymous pull token, no
credentials of the repository) and fails, naming tag, pinned digest and
current digest, when the tag points to another digest. Re-pin within
3 working days of a failing run: resolve and scan the new digest on both
platforms, move only the entries whose findings the new digest still has
with a fix and no rebuilt image, and delete every entry of the old digest. A
re-pin never extends a term: a moved entry keeps its `added` and `expires`.

The older form with `paths` or `purls` and `expired_at` (at most 90 days) is
still checked by `make check-images`, but the gate never lets it waive a
finding with a fix of the Flow image or of a lock file; the file holds no
such entry.

### Monthly review

On the first working day of each month a maintainer reads `no-fix.txt` of the
latest `Images` or `Nightly` run on the milestone branch (or, without one, the
default branch), rebuilds or re-pins where a fix has appeared since, removes
entries of `security/exceptions.yaml` whose image was re-pinned, and adds a
row to the table below.

| Date | Run | Without fix per image (critical/high) | Actions |
|---|---|---|---|

A finding in a Debian package of the Flow image's base that has a fixed
version, while the newest digest of the pinned base tag does not carry it
yet, is not excepted. The final stages upgrade that package to exactly the
fixed version (`apt-get install --only-upgrade NAME=VERSION`, from the Debian
archive the base names, signature checks on, the package lists removed in the
same step) and the package is declared under `[[package]]` in
`deploy/images/images.toml` with the ids it fixes. `make check-images`
refuses any other package step in the Dockerfile (another installer, a
package or version that is not declared, a switched-off signature check);
`make image-packages` checks the built image for at least the declared
version on both platforms. Once the base digest carries the fix, move the
base pin and remove the step; the declaration stays as the floor. Because
the security archive lists only the newest update of a package, a later
Debian update makes the build fail until the declared version is raised.

A finding in an upstream image is answered by moving to the upstream release
that fixes it (version and digest in the compose file, `.env.example` and the
manifest); an exception is for a finding the newest upstream image still has.
