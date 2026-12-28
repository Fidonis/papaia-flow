# Contributing to papaia Flow

Thanks for considering a contribution. This document describes how to file
issues, propose changes, and what is expected from contributors.

## Before your first contribution

papaia Flow is built under clean-room rules. Before you get write access, you
are listed in the rights register
([`docs/provenance/`](docs/provenance/README.md)). Read the rules in [`docs/clean-room.md`](docs/clean-room.md); they bind you and
every tool you use.

## Where to ask questions

- **General questions, ideas** → [GitHub Discussions](https://github.com/Fidonis/papaia-flow/discussions)
- **Bugs, feature requests, documentation issues** → [GitHub Issues](https://github.com/Fidonis/papaia-flow/issues/new/choose)
- **Security vulnerabilities** → [Private vulnerability reporting](https://github.com/Fidonis/papaia-flow/security/advisories/new), never a public issue

## Pull request workflow

1. Open or comment on the issue you intend to work on.
2. Branch from `main`: `feat/`, `fix/`, `docs/`, `refactor/`, `test/`, `ci/`,
   `chore/` followed by a short name.
3. Write the acceptance test of the requirement first, then the implementation,
   and update [`docs/traceability.md`](docs/traceability.md).
4. Commit in small steps with `git commit -s` (see *Developer Certificate of
   Origin*).
5. Open a pull request against `main` and complete every section of the
   template, including **Provenance** and, for a new dependency, its
   justification and license.
6. `make lint test` must be green locally; CI runs the same targets plus the
   secret scan over the full history (`make secrets`). A test that needs the
   running development stack carries `@pytest.mark.pairing`; `make test`
   leaves it out and `make dev-smoke` runs it.
7. PRs are squash-merged; the PR title becomes the commit message.

## Release branches and the image pin

Both deliveries (`deploy/papaia-addon/` and `editions/standalone/`) name the
Flow image by version and digest. On a release branch (`releases/*`) the
workflow `Images` builds the image with `--verify-pin` on every push, pull
request and merge queue run: if the build gives another digest than the
deliveries pin, the job fails and prints the command to re-pin. The default
branch may lag behind the pin.

1. Re-pin after the last code change of your pull request into a release
   branch: `make image-build image-pin` with the BuildKit named in
   `.github/workflows/images.yml` (another builder may pack the same files
   differently), or pin the digest the failed job printed with
   `uv run python scripts/release_images.py pin --digest sha256:<digest>`.
2. Commit the changed compose files and `.env.example` files.
3. The release is tagged on that commit; the tag job rebuilds the image,
   compares it with the pin once more and pushes and signs exactly that
   digest ([`docs/operations/images.md`](docs/operations/images.md)).

The image holds the code only, so writing the digest into the deliveries does
not change it.

## Capabilities of a release

A live workflow keeps the hash of every capability its version was approved
with, and a step halts when the shipped capability has another hash
(ADR 0066). So that an upgrade does not halt workflows over a compatible
change, the repository records what every release ships
(`deploy/released-capabilities/<version>.json`) and derives the earlier
hashes that stay valid (`compatible_capabilities.json`, ADR 0066
addendum 1).

1. After a change to the schema, effect or egress of a shipped provider run
   `make capability-compat` and commit the file; `make lint` fails otherwise
   and prints the released capabilities your change halts.
2. A capability that halts: make the change compatible, give the capability a
   new major, or, when you have checked that no released step is affected,
   write the change with its reason into
   `deploy/released-capabilities/accepted.json`.
3. Before the tag of a release run `make capability-release VERSION=<version>`
   on the commit to be tagged and commit the result; `make
   check-release-final` fails without it.

## Commit and PR title convention

[Conventional Commits](https://www.conventionalcommits.org/):
`<type>[(<scope>)][!]: <subject>` with the types `feat`, `fix`, `docs`,
`refactor`, `perf`, `style`, `test`, `ci`, `build`, `chore`, `revert`. The
subject is lowercase, imperative, without a trailing period. `!` marks a
breaking change.

## Developer Certificate of Origin

Every commit carries a `Signed-off-by: Name <email>` trailer matching its author
([DCO 1.1](https://developercertificate.org/)). The DCO certifies origin; it is
not a grant of rights. CI rejects commits without the trailer (C4-01) and
commits by authors who are not in the rights register (C4-02).

## Dependencies

New dependencies follow the dependency policy (ADR 0019). The allowed licenses
are listed in [`license-allowlist.toml`](license-allowlist.toml); `make lint`
fails for any dependency (including transitive ones) whose license is missing
or not on the list. Check the license at the source (the package's own license
file and metadata), add the dependency to
[`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md) and justify it in the PR.

Weak-copyleft libraries (MPL-2.0, EPL-2.0, LGPL) are only allowed unmodified,
dynamically linked and with an ADR. GPL, AGPL, SSPL, BUSL, "Sustainable Use"
and similar licenses are not accepted.

## Code style

| Language | Tool |
|---|---|
| Python | `ruff check`, `ruff format`, `mypy --strict` |
| YAML | `yamllint --strict` |
| Shell | `shellcheck` |
| Dockerfile | `hadolint` |

## License of your contributions (Inbound = Outbound)

This project is published under the [MIT license](LICENSE). By submitting a
contribution you agree that it is licensed under the same license. No separate
CLA is required; the rights chain towards Fidonis GmbH is documented in the
rights register.

This includes the directory `editions/` (ADR 0181): the standalone edition
is MIT licensed and takes contributions on the same terms.

## Trademarks

"Fidonis" and "papaia Flow" are trademarks of Fidonis GmbH; see
[TRADEMARK.md](TRADEMARK.md).
