# Clean room and working rules

These rules bind every contributor of papaia Flow and every tool a contributor
uses to read, write or generate code for this repository. A change that
violates one of them is rejected and undone.

## Clean room

1. **No access to the source material of other workflow products.** Do not
   open, fetch, unpack or read their source code, packages, documentation
   sources, templates or the program code inside their container images —
   neither over the network nor locally. This includes non-permissively
   licensed parts such as "enterprise" directories. Using such a product as a
   user and reading its published documentation in a browser is the only
   permitted contact, and it never happens in the development environment of
   this repository.
2. **Nothing is copied or reproduced** from such material: no code, node
   catalogue, parameter schemas, UI or documentation texts, icons, screenshots,
   example workflows or expression syntax.
3. **Own terminology only** (see [glossary.md](glossary.md)): flow, step, block
   (editor catalogue entry only), trigger, connection, run, approval, edge. Do
   not use "node" as a product term and do not use the identifiers of other
   tools.
4. **Tools follow the same rules.** Any tool that reads or writes code for this
   repository is configured so that it cannot fetch the material listed in
   rule 1, and instructions given to such a tool never contain that material
   or a request to rebuild another product.
5. **Other workflow products are not named** in this repository — not in code,
   documentation, commit messages, issues, package, repository or domain names.
   Claims of compatibility with, or of being a replacement or alternative to,
   another product are not made.

`make lint` runs `scripts/check_foreign_marks.py` (C4-04, C4-05), which fails on
foreign license notices, blocked identifiers and blocked marketing phrases.
Whether a contributor may get write access is recorded in the rights register
([provenance/](provenance/README.md)); ADR 0020 and ADR 0037 give the
background.

## Working rules

In addition to [CONTRIBUTING.md](../CONTRIBUTING.md):

1. **Security requirements are never weakened for speed.** If a requirement
   cannot be met, stop and report instead of working around it.
2. **No invented measurements.** A threshold counts as met only when a
   reproducible test shows it; every measurement record names the command that
   reproduces it.
3. **Tests first.** For every requirement, the acceptance test is written
   before the implementation, and [traceability.md](traceability.md) is
   updated in the same change.
4. **Other repositories are not modified from here.** Required changes
   elsewhere are written up as a proposal with a patch file under
   [upstream/](upstream/).
5. **Only the product documentation lives at the repository root.** The
   allowed Markdown files there are `CHANGELOG.md`, `CONTRIBUTING.md`,
   `README.md`, `SECURITY.md`, `THIRD_PARTY_LICENSES.md` and `TRADEMARK.md`,
   and `AGENTS.md` as a short neutral pointer to `CONTRIBUTING.md`;
   `make lint` runs `scripts/check_root_markdown.py`, which fails on any other
   root-level Markdown file (PLT-55). Further documentation goes into `docs/`.
