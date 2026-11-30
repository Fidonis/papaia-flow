# papaia Flow: contributor reference

papaia Flow is the workflow engine of the papAIa platform, shipped as an add-on
of the papAIa core and as a standalone edition (preview).

Start with [CONTRIBUTING.md](CONTRIBUTING.md) and the clean-room rules in
[docs/clean-room.md](docs/clean-room.md). Decisions are in [docs/adr/](docs/adr/),
requirement IDs and their tests in [docs/traceability.md](docs/traceability.md),
the product terms in [docs/glossary.md](docs/glossary.md).

- Setup: `uv sync --locked`; the console: `make console-deps`.
- Checks: `make lint` (repository checks, word check `check-words`, licence
  allowlist `check-licenses`, ruff, mypy, yamllint, shellcheck, hadolint).
- Tests: `make test`, `make test-db` (throw-away PostgreSQL), `make console-test`,
  `make core-isolated` (the core without the edition), `make edition-lint` and
  `make edition-test`; `make help` lists every target.
- Layout: `packages/` (Python packages), `apps/console/` (web console),
  `deploy/` (add-on bundle, image, development stacks), `editions/standalone/`,
  `scripts/` (repository checks), `docs/`.
- Conventions: Conventional Commits; every commit signed off (`git commit -s`,
  DCO); new dependencies only per `license-allowlist.toml`, listed in
  `THIRD_PARTY_LICENSES.md`.
