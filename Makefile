# papaia Flow developer entry points. CI calls the same targets, so a green
# `make lint test` locally means a green pipeline.

SHELL := bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help
MAKEFLAGS += --no-builtin-rules

# `--locked` fails when uv.lock is out of date instead of silently rewriting it.
UV_RUN ?= uv run --locked

DEV_DIR := deploy/compose/dev
DEV_COMPOSE := docker compose -f $(DEV_DIR)/docker-compose.yml --env-file $(DEV_DIR)/.env
TEST_DIR := deploy/compose/test
TEST_COMPOSE := docker compose -f $(TEST_DIR)/docker-compose.yml --env-file $(TEST_DIR)/.env

SHELLCHECK_VERSION := 0.11.0
SHELLCHECK_IMAGE ?= docker.io/koalaman/shellcheck:v$(SHELLCHECK_VERSION)@sha256:61862eba1fcf09a484ebcc6feea46f1782532571a34ed51fedf90dd25f925a8d
# A local shellcheck is used when it is the pinned version; otherwise the
# pinned container. Other versions name other checks (SC2317 against SC2329).
SHELLCHECK ?= $(shell s="$$(command -v shellcheck 2>/dev/null)" && "$$s" --version | grep -qx 'version: $(SHELLCHECK_VERSION)' && echo "$$s" || echo 'docker run --rm -v "$(CURDIR):/mnt" -w /mnt $(SHELLCHECK_IMAGE)')
HADOLINT_IMAGE ?= docker.io/hadolint/hadolint:v2.15.1@sha256:32dac94127fd60b7b7e3fbfc65e1383b9b5e25c9bfd7b8536de7a539fe68a12d
GITLEAKS_IMAGE ?= ghcr.io/gitleaks/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f
TRIVY_IMAGE ?= ghcr.io/aquasecurity/trivy:0.69.1@sha256:1c78ed1ef824ab8bb05b04359d186e4c1229d0b3e67005faacb54a7d71974f73
COSIGN_IMAGE ?= ghcr.io/sigstore/cosign/cosign:v2.4.1@sha256:b03690aa52bfe94054187142fba24dc54137650682810633901767d8a3e15b31

# papaia-kit as a check tool in its own uv project (tools/kit, wheel pinned in kit.lock).
KIT := $(UV_RUN) --project tools/kit papaia-kit

.PHONY: help
help: ## List available targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

.PHONY: bootstrap
bootstrap: ## Install the Python tool chain and the pre-commit hooks
	uv sync --locked
	@if command -v pre-commit >/dev/null 2>&1; then pre-commit install; \
	else echo "pre-commit not found; skipping hook installation (pipx install pre-commit)"; fi

# ---------------------------------------------------------------------------
# Lint
# ---------------------------------------------------------------------------
.PHONY: lint
lint: check-words check-static check-code-step check-root-markdown check-traceability check-release check-capability-compat check-foreign-marks check-edition-boundary check-licenses check-connect-client check-error-catalogue check-validation-texts check-catalogue-fixture check-template-fixture check-names check-manifest check-catalog-consumer check-images check-bundle check-ci-surfaces check-console-ui lint-py lint-yaml lint-shell lint-docker ## Run every check, linter and type checker

.PHONY: check-words
# words-baseline.toml lists the few places where a denied term is the file name
# of the contributor reference allowed at the root (PLT-55); any other hit fails,
# and so does an entry whose hit is gone.
check-words: ## Denied terms of the platform word check in tracked and new files (PLT-27)
	$(KIT) repo words --baseline words-baseline.toml

.PHONY: check-static
# Server code only; tests, examples and dependencies are skipped by the suite.
# The edition is read when present (`make core-isolated` builds without it).
check-static: ## Kit static suite: no code execution, no built queries or scopes (PLT-63, PLT-12)
	$(KIT) conformance static --root . $(wildcard packages/*/src editions/standalone/src)

.PHONY: check-code-step
check-code-step: ## No block runs supplied code; a code step only with sandbox and probes (FLO-54, ADR 0135)
	$(UV_RUN) python scripts/check_code_step.py

.PHONY: secrets
# Every commit reachable from HEAD; the report shows places, never the values.
# The worktree and the git directory are mounted read-only at their own paths,
# so a linked worktree works in the container as well.
secrets: ## Secret scan over the full git history (gitleaks on PATH, else its pinned image)
	@if command -v gitleaks >/dev/null 2>&1; then \
		gitleaks git --config .gitleaks.toml --redact --no-banner --exit-code 1 --log-opts=HEAD .; \
	else \
		common="$$(cd "$$(git rev-parse --git-common-dir)" && pwd)"; \
		docker run --rm --network none -v "$(CURDIR):$(CURDIR):ro" -v "$$common:$$common:ro" -w "$(CURDIR)" \
			-e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0='*' \
			$(GITLEAKS_IMAGE) git --config .gitleaks.toml --redact --no-banner --exit-code 1 --log-opts=HEAD .; \
	fi

.PHONY: check-root-markdown
check-root-markdown: ## Only the allowed Markdown files at the repository root (PLT-55)
	$(UV_RUN) python scripts/check_root_markdown.py

.PHONY: check-traceability
check-traceability: ## Every MUSS requirement has a passing test and a CI job; the standalone edition says experimental
	$(UV_RUN) python scripts/check_traceability.py

.PHONY: check-release
check-release: ## One version in every manifest, dated changelogs, README install and upgrade, notices (FLO-47, PLT-37, PLT-40)
	$(UV_RUN) python scripts/check_release.py

.PHONY: check-release-final
check-release-final: check-exceptions-signed ## The version tag: check-release, no changelog entries left under [Unreleased], no pending exception
	$(UV_RUN) python scripts/check_release.py --final
	$(UV_RUN) python scripts/capability_compat.py released

.PHONY: capability-compat
capability-compat: ## Write the earlier capability hashes a live workflow may keep (issue 206, ADR 0066 addendum 1)
	$(UV_RUN) python scripts/capability_compat.py write

.PHONY: check-capability-compat
check-capability-compat: ## That file is current; the released capabilities that halt are listed
	$(UV_RUN) python scripts/capability_compat.py check
	@$(UV_RUN) python scripts/capability_compat.py report

.PHONY: capability-release
capability-release: ## Record the shipped capabilities as those of release VERSION (before its tag)
	$(UV_RUN) python scripts/capability_compat.py dump deploy/released-capabilities/$(VERSION).json
	$(UV_RUN) python scripts/capability_compat.py write

.PHONY: check-exceptions-signed
# Not part of `make lint`: a milestone branch may carry pending entries; the
# version tag may not (job `release` of the workflow Images).
check-exceptions-signed: ## The version tag: every entry of security/exceptions.yaml is countersigned
	$(UV_RUN) python scripts/release_images.py signed

.PHONY: check-upstream
# Weekly (workflow Upstream): registry index only, anonymous pull token.
check-upstream: ## The tag of every image with an exception entry still points to the pinned digest
	$(IMAGES) upstream

.PHONY: check-foreign-marks
check-foreign-marks: ## Foreign notices, blocked identifiers and phrases (C4-04, C4-05)
	$(UV_RUN) python scripts/check_foreign_marks.py

.PHONY: check-edition-boundary
check-edition-boundary: ## The core does not import, depend on or load an edition (ADR 0109)
	$(UV_RUN) python scripts/check_edition_boundary.py

.PHONY: check-connect-client
check-connect-client: ## The vendored client of the connection registry matches its lock (PLT-53, ADR 0158)
	$(UV_RUN) python scripts/vendor_connect_client.py --check

.PHONY: check-error-catalogue
check-error-catalogue: ## Every error code in German and English (FA-30)
	$(UV_RUN) python scripts/check_error_catalogue.py

.PHONY: check-validation-texts
check-validation-texts: ## Every check and plan code with a plain text in German and English (FLO-05-A4)
	$(UV_RUN) python scripts/check_validation_texts.py

.PHONY: check-catalogue-fixture
check-catalogue-fixture: ## The console's catalogue fixture is the catalogue flow-api serves (FLO-05-A1)
	$(UV_RUN) python scripts/catalogue_fixture.py --check

.PHONY: check-template-fixture
check-template-fixture: ## The console's template fixture holds the shipped templates (FL-04)
	$(UV_RUN) python scripts/template_fixture.py --check

.PHONY: check-names
check-names: ## Flow's clients, scopes and roles follow the naming register of the platform (PLT-12, FLO-35)
	$(KIT) names check --kind client $$($(UV_RUN) python scripts/flow_names.py clients)
	$(KIT) names check --kind scope $$($(UV_RUN) python scripts/flow_names.py scopes)
	$(KIT) names check --kind audience $$($(UV_RUN) python scripts/flow_names.py audiences)
	$(KIT) names check --kind role $$($(UV_RUN) python scripts/flow_names.py roles)

.PHONY: check-manifest
# Schema of the section, names against the register, the checks beyond the
# schema. The compose file is not passed: it uses YAML anchors, which the
# suite's strict loader refuses.
check-manifest: ## Kit manifest suite: `exposes:` of the add-on manifest (PLT-08, PLT-05)
	$(KIT) conformance manifest deploy/papaia-addon/papaia-app.yaml

.PHONY: check-catalog-consumer
# The reader the services read the platform catalog with (the locked wheel
# under vendor/papaia-kit), against the shared reader vectors of the contract.
check-catalog-consumer: ## Kit catalog-consumer suite with the reader of the services (FLO-26, PLT-49)
	$(UV_RUN) papaia-kit conformance catalog-consumer

.PHONY: check-images
check-images: ## Deliveries pin every image by version and digest, hardened, not root (FLO-47, PLT-36)
	$(UV_RUN) python scripts/release_images.py check

.PHONY: check-bundle
check-bundle: ## Every part of the add-on bundle is there: files, mounts, images, services, variables (FLO-48)
	$(UV_RUN) python scripts/check_addon_bundle.py

.PHONY: check-ci-surfaces
check-ci-surfaces: ## An app under apps/ runs its unit tests (lines >= 70 %) and browser tests in CI (FLO-48-A5)
	$(UV_RUN) python scripts/check_ci_surfaces.py

.PHONY: check-console-ui
# The kit of the services (the locked wheel under vendor/papaia-kit) checks the
# console's frame: word check W1...W5 over the texts (design/m3 and spikes are
# prototypes and never shipped), the text export, the page list part and the
# contrast of every token pair in both themes (FLO-02-A3, A5; PLT-27).
check-console-ui: ## Console frame: word check, text export, page list, token contrast (FLO-02, PLT-27)
	$(UV_RUN) papaia-kit words check --exclude 'design/**' --exclude 'spikes/**'
	$(UV_RUN) python -m papaia_flow_services.console_shell --export . --check
	$(UV_RUN) python -c "from pathlib import Path; from papaia_kit.ui.pages import load_part; \
		load_part(Path('ui/pages.yaml').read_bytes())"
	$(UV_RUN) papaia-kit tokens contrast > /dev/null

.PHONY: console-texts
console-texts: ## Write i18n/export from the console's and flow-api's texts
	$(UV_RUN) python -m papaia_flow_services.console_shell --export .

.PHONY: check-licenses
check-licenses: ## Licenses of every locked Python environment and npm lock file (C4-03, PLT-40)
	$(UV_RUN) python scripts/check_licenses.py --project . --ignore papaia-flow-repo
	cd tools/kit && uv sync --locked --quiet && uv run --locked python "$(CURDIR)/scripts/check_licenses.py" \
		--project . --allowlist "$(CURDIR)/license-allowlist.toml" --ignore papaia-flow-kit-tools
	@for lock in $$(git ls-files -co --exclude-standard -- '*package-lock.json'); do \
		echo "check-licenses $$lock"; \
		$(KIT) licenses check --npm-lock "$$lock" --exceptions license-exceptions.toml || exit 1; \
	done
	@for lock in $$(git ls-files -co --exclude-standard -- 'spikes/*/uv.lock'); do \
		dir="$$(dirname "$$lock")"; name="$$(basename "$$dir")"; echo "check-licenses $$dir"; \
		(cd "$$dir" && uv sync --locked --quiet && uv run --locked python "$(CURDIR)/scripts/check_licenses.py" \
			--project . --allowlist "$(CURDIR)/license-allowlist.toml" --ignore "spike-$$name") || exit 1; \
	done

.PHONY: check-commits
check-commits: ## DCO and rights register for RANGE=base..head (C4-01, C4-02)
	@test -n "$(RANGE)" || { echo "usage: make check-commits RANGE=origin/main..HEAD"; exit 2; }
	$(UV_RUN) python scripts/check_commits.py "$(RANGE)"

.PHONY: lint-py
lint-py: ## ruff (lint + format check) and mypy --strict
	$(UV_RUN) ruff check .
	$(UV_RUN) ruff format --check .
	$(UV_RUN) mypy scripts deploy/tests deploy/flow-smoke deploy/compose/dev/keycloak
	$(UV_RUN) mypy packages/flow-definition/src packages/flow-definition/tests
	$(UV_RUN) mypy packages/flow-release/src packages/flow-release/tests
	$(UV_RUN) mypy packages/flow-model/src packages/flow-model/tests
	$(UV_RUN) mypy packages/flow-engine/src packages/flow-engine/tests
	$(UV_RUN) mypy packages/flow-interpreter/src packages/flow-interpreter/tests
	$(UV_RUN) mypy packages/flow-contract/src packages/flow-contract/tests
	$(UV_RUN) mypy packages/flow-contract-core/src packages/flow-contract-core/tests
	$(UV_RUN) mypy packages/flow-providers/src packages/flow-providers/tests
	$(UV_RUN) mypy packages/flow-sdk/src packages/flow-sdk/tests
	$(UV_RUN) mypy packages/flow-services/src packages/flow-services/tests
	$(UV_RUN) mypy packages/flow-access/src packages/flow-access/tests

.PHONY: lint-yaml
lint-yaml: ## yamllint with the repository config
	$(UV_RUN) yamllint --strict .

.PHONY: lint-shell
lint-shell: ## shellcheck all shell scripts
	@files="$$(git ls-files -co --exclude-standard -- '*.sh')"; \
	if [[ -n "$$files" ]]; then echo "$$files" | xargs $(SHELLCHECK) --severity=style; else echo "no shell scripts"; fi

.PHONY: lint-docker
lint-docker: ## hadolint all Dockerfiles (local binary, else the hadolint container)
	@files="$$(git ls-files -co --exclude-standard -- '*Dockerfile*')"; \
	if [[ -z "$$files" ]]; then echo "no Dockerfiles"; \
	elif command -v hadolint >/dev/null 2>&1; then echo "$$files" | xargs hadolint; \
	elif command -v docker >/dev/null 2>&1; then \
		for df in $$files; do echo "hadolint $$df"; docker run --rm -i $(HADOLINT_IMAGE) < "$$df" || exit 1; done; \
	else echo "neither hadolint nor docker available; skipping (CI runs it)"; fi

# ---------------------------------------------------------------------------
# Test
# ---------------------------------------------------------------------------
.PHONY: sdk-wheels
sdk-wheels: ## Wheels a provider builds from without the Flow side (B-02, ADR 0102)
	uv build --package papaia-flow-contract-core --wheel -o dist/sdk-wheels
	uv build --package papaia-flow-sdk --wheel -o dist/sdk-wheels

.PHONY: test-injection
test-injection: ## Kit corpus of injected instructions against a released definition (PLT-60-A5, ADR 0159)
	$(UV_RUN) pytest -q packages/flow-services/tests/test_injection_corpus.py

.PHONY: test
# The Flow side of the contract (papaia_flow_contract) and the services
# (papaia_flow_services) work on PostgreSQL; their coverage is measured by test-db.
test: ## Unit tests of the packages and the repository checks, static tests of the dev environment
	$(UV_RUN) pytest -m "not pairing" scripts/tests deploy/tests \
		packages/flow-definition/tests packages/flow-release/tests packages/flow-model/tests \
		packages/flow-engine/tests packages/flow-interpreter/tests \
		packages/flow-contract/tests packages/flow-contract-core/tests packages/flow-providers/tests \
		packages/flow-sdk/tests packages/flow-services/tests packages/flow-access/tests \
		--cov=scripts --cov=papaia_flow_definition --cov=papaia_flow_release \
		--cov=papaia_flow_model --cov=papaia_flow_engine --cov=papaia_flow_interpreter \
		--cov=papaia_flow_providers --cov=papaia_flow_sdk --cov=papaia_flow_access --cov-report=term-missing --cov-fail-under=80

# ---------------------------------------------------------------------------
# Console (apps/console, FL-01): unit tests with Vitest, browser tests with
# Playwright against the test issuer on loopback (e2e/server.py).
# ---------------------------------------------------------------------------
CONSOLE_DIR := apps/console

.PHONY: console-deps
console-deps: ## Install the console's locked npm dependencies
	cd $(CONSOLE_DIR) && npm ci --no-audit --no-fund --ignore-scripts

.PHONY: console-test
console-test: console-deps ## Console: type check and unit tests with at least 70 % of the lines
	cd $(CONSOLE_DIR) && npm run typecheck
	cd $(CONSOLE_DIR) && npx vitest run --coverage --coverage.thresholds.lines=70

.PHONY: console-build
console-build: console-deps ## Console: build dist/ for flow-api (FLOW_CONSOLE_DIR)
	cd $(CONSOLE_DIR) && npm run build

.PHONY: console-e2e
console-e2e: console-build ## Console: sign-in browser tests against the test issuer (Chromium)
	cd $(CONSOLE_DIR) && npx playwright test

.PHONY: console-e2e-delivery
# FLOW_DELIVERY_URL, FLOW_DELIVERY_USER, FLOW_DELIVERY_PASSWORD and
# FLOW_DELIVERY_NAME name the installation and a person with a flow-* role;
# FLOW_DELIVERY_SELF_SIGNED=1 for an installation with its own Flow CA;
# FLOW_DELIVERY_RELEASE, FLOW_DELIVERY_REVIEWER_NAME and FLOW_DELIVERY_FORM
# for the review and form pages (e2e-delivery/review-form.spec.ts);
# FLOW_DELIVERY_APPROVAL, the task of an approval waiting for the person,
# for the task page (e2e-delivery/approval.spec.ts).
console-e2e-delivery: console-deps ## Console: sign in, overview, sign out against a running delivery (Chromium)
	cd $(CONSOLE_DIR) && npx playwright test --config playwright.delivery.config.ts

.PHONY: console-a11y
# The built console in Chromium against the stand-ins of e2e/ on loopback
# (playwright.a11y.config.ts; FLOW_A11Y_PORT moves its four ports). The kit's
# parts of the checks (axe baseline, landmark and reflow rules) come from .pk/.
console-a11y: design-tools console-build ## Console: accessibility, keyboard, reflow and zoom of every page, both themes (FLO-13, PLT-75)
	cd $(CONSOLE_DIR) && npx tsc --noEmit -p tsconfig.a11y.json
	cd $(CONSOLE_DIR) && npx playwright test --config playwright.a11y.config.ts

.PHONY: design-tools
# pk-conform of the vendored kit package (vendor/papaia-kit/js, digest in
# kit-js.lock) with its locked peers and Chromium into .pk/.
design-tools: ## Install pk-conform of the vendored kit, its locked peers and Chromium into .pk/
	scripts/design-tools.sh

.PHONY: design
design: design-tools console-build ## Design check of the console's pages, both themes (PLT-83; optional PORT=, REPORT=)
	scripts/design-check.sh "$(or $(PORT),63140)" "$(or $(REPORT),design-report.json)"

.PHONY: test-db
test-db: ## Database tests of the execution layer against a throw-away PostgreSQL 18.7
	@$(MAKE) --no-print-directory test-db-up
	@status=0; FLOW_TEST_DSN="$$($(TEST_DIR)/make-env.sh)" $(UV_RUN) pytest packages/flow-engine/tests \
		packages/flow-interpreter/tests packages/flow-contract/tests packages/flow-contract-core/tests \
		packages/flow-providers/tests packages/flow-sdk/tests packages/flow-services/tests \
		--cov=papaia_flow_engine --cov=papaia_flow_interpreter --cov=papaia_flow_contract \
		--cov=papaia_flow_contract_core \
		--cov=papaia_flow_providers --cov=papaia_flow_sdk --cov=papaia_flow_services \
		--cov-report=term-missing --cov-fail-under=90 || status=$$?; \
		$(MAKE) --no-print-directory test-db-down; exit $$status

.PHONY: test-providers-live
# Nightly and on releases/** (.github/workflows/providers.yml); needs Docker.
test-providers-live: ## Mail, mqtt and sql providers against throw-away servers with TLS, no test skipped (FLO-48)
	deploy/compose/providers/run.sh

.PHONY: test-matrix
test-matrix: ## Rights matrix over API and CLI, report in docs/m2/raw/matrix-report.md (SE-10)
	@$(MAKE) --no-print-directory test-db-up
	@status=0; FLOW_TEST_DSN="$$($(TEST_DIR)/make-env.sh)" FLOW_MATRIX_REPORT=docs/m2/raw/matrix-report.md \
		$(UV_RUN) pytest packages/flow-services/tests/test_matrix_report.py -q -p no:cacheprovider \
		|| status=$$?; $(MAKE) --no-print-directory test-db-down; exit $$status

.PHONY: test-db-up
test-db-up: ## Start the throw-away test database
	@$(TEST_DIR)/make-env.sh >/dev/null
	$(TEST_COMPOSE) up -d --wait

.PHONY: test-db-down
test-db-down: ## Stop and remove the throw-away test database
	$(TEST_COMPOSE) down -v

.PHONY: test-model-nightly
test-model-nightly: ## Property test of the run model with 1,000,000 sequences (AR-26, nightly)
	FLOW_MODEL_SEQUENCES=1000000 $(UV_RUN) pytest \
		packages/flow-model/tests/test_property.py::test_explore -q -p no:cacheprovider

# ---------------------------------------------------------------------------
# Release images (FLO-47, PLT-36, PLT-37; docs/operations/images.md)
# ---------------------------------------------------------------------------
IMAGE_OUT ?= dist/images
IMAGES := $(UV_RUN) python scripts/release_images.py
# The short names of the images built here (deploy/images/images.toml); a
# failing or an empty list stops the target that loops over them.
OWN_NAMES := names="$$($(IMAGES) names)" && test -n "$$names" \
	|| { echo "no image declared in deploy/images/images.toml" >&2; exit 1; }
# The scanner runs as a container without capabilities and as the calling
# user: root without capabilities cannot write a cache or an output directory
# that belongs to the caller (a Linux host passes the ownership through). It
# reads the archive and the checkout read-only and keeps its database in
# $(TRIVY_CACHE).
TRIVY_CACHE ?= $(HOME)/.cache/papaia-flow-trivy
DOCKER_RUN_OPTS ?=
TRIVY := docker run --rm $(DOCKER_RUN_OPTS) --user "$$(id -u):$$(id -g)" \
	--cap-drop ALL --security-opt no-new-privileges:true -e HOME=/tmp \
	-v "$(TRIVY_CACHE):/cache" -v "$(CURDIR):/work:ro" -w /work \
	-v "$(abspath $(IMAGE_OUT)):/out" $(TRIVY_IMAGE) --cache-dir /cache
# The signing container runs the same way; the registry sign-in is a file of
# the calling user (mode 0600) and is read as that user. Its home is a scratch
# directory in memory, so no uid needs an entry or a directory in the image.
COSIGN := docker run --rm $(DOCKER_RUN_OPTS) --user "$$(id -u):$$(id -g)" \
	--cap-drop ALL --security-opt no-new-privileges:true \
	--tmpfs /home/sign:mode=1777 -e HOME=/home/sign \
	-e COSIGN_PRIVATE_KEY -e COSIGN_PASSWORD -v "$(abspath $(IMAGE_OUT)):/out:ro" \
	-v "$${DOCKER_CONFIG:-$$HOME/.docker}/config.json:/docker/config.json:ro" -e DOCKER_CONFIG=/docker \
	$(COSIGN_IMAGE)
# The scanner writes its complete report (every severity, fixed and not fixed);
# scripts/scan_gate.py decides with security/exceptions.yaml: a "critical" or
# "high" finding with a fix fails, one without a fix is listed in no-fix.txt
# (docs/operations/images.md, section "Findings"). The reports, no-fix.txt and
# summary.md land in $(SCAN_OUT), the CI artifact scan-reports.
TRIVY_REPORT := --format json --list-all-pkgs --scanners vuln --no-progress --timeout 20m
SCAN_OUT := $(IMAGE_OUT)/scan
GATE := $(UV_RUN) python scripts/scan_gate.py

.PHONY: image-build
# Every image is built also after a stale pin, so one run names every digest.
image-build: ## Build the images for amd64 and arm64 into $(IMAGE_OUT) (OCI archive and one layout per platform, no push)
	@$(OWN_NAMES); status=0; \
	for name in $$names; do \
		$(IMAGES) build --image "$$name" --out $(IMAGE_OUT) $(IMAGE_BUILD_FLAGS) || status=$$?; \
	done; exit $$status

.PHONY: image-pin
image-pin: ## Write the digests of the last image-build into the deliveries
	@$(OWN_NAMES); \
	for name in $$names; do \
		digest="$$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["containerimage.digest"])' "$(IMAGE_OUT)/$$name.build.json")" || exit 1; \
		$(IMAGES) pin --image "$$name" --digest "$$digest" || exit 1; \
	done
	$(IMAGES) check

.PHONY: image-sbom
image-sbom: ## CycloneDX list of the built image per platform into $(IMAGE_OUT)
	@mkdir -p "$(TRIVY_CACHE)" $(IMAGE_OUT)
	@$(OWN_NAMES); \
	for name in $$names; do for arch in amd64 arm64; do \
		$(TRIVY) image --input "/out/$$name.$$arch" --format cyclonedx \
			--no-progress --output "/out/$$name.$$arch.cdx.json" || exit 1; \
		echo "image-sbom: $(IMAGE_OUT)/$$name.$$arch.cdx.json"; \
	done; done

.PHONY: image-scan
# The list of pinned images comes from the deliveries (release_images.py refs
# --foreign); a failing or an empty list fails the target instead of scanning nothing.
# Each report is written anew; the gate reads only the reports of this run.
image-scan: ## Scan the built image and every pinned image (amd64, arm64); "critical" and "high" with a fix fail
	@mkdir -p "$(TRIVY_CACHE)" "$(SCAN_OUT)/images"
	@$(OWN_NAMES); \
	refs="$$($(IMAGES) refs --foreign)" || exit 1; \
	test -n "$$refs" || { echo "image-scan: no pinned image to scan" >&2; exit 1; }; \
	scans=(); \
	for short in $$names; do \
		own="$$($(IMAGES) built --image "$$short" --out $(IMAGE_OUT))" || exit 1; \
		for arch in amd64 arm64; do \
			echo "image-scan: $$own linux/$$arch"; \
			report="$$short.linux-$$arch.json"; \
			$(TRIVY) image --input "/out/$$short.$$arch" $(TRIVY_REPORT) \
				--output "/out/scan/images/$$report" || exit 1; \
			scans+=(--scan own "$$own" "linux/$$arch" "$(SCAN_OUT)/images/$$report"); \
		done; \
	done; \
	for ref in $$refs; do \
		name="$${ref%%@*}"; name="$${name//\//_}"; name="$${name//:/-}"; \
		for arch in amd64 arm64; do \
			echo "image-scan: $$ref linux/$$arch"; \
			report="$$name.linux-$$arch.json"; \
			$(TRIVY) image --platform "linux/$$arch" "$$ref" $(TRIVY_REPORT) \
				--output "/out/scan/images/$$report" || exit 1; \
			scans+=(--scan foreign "$$ref" "linux/$$arch" "$(SCAN_OUT)/images/$$report"); \
		done; \
	done; \
	$(GATE) --out "$(SCAN_OUT)/images" "$${scans[@]}"

# Seeded reports (scripts/tests/fixtures/scan) run through the gate in every
# pull request and every night: a gate that stopped gating fails the run.
GATE_FIXTURES := scripts/tests/fixtures/scan
GATE_SEED := ghcr.io/fidonis/papaia-flow:0.0.0@sha256:0000000000000000000000000000000000000000000000000000000000000000
GATE_SELFTEST_OUT := $(IMAGE_OUT)/gate-selftest

.PHONY: scan-gate-selftest
scan-gate-selftest: ## The scan gate fails seeded fixable findings and passes seeded ones without a fix
	@mkdir -p "$(GATE_SELFTEST_OUT)"
	@log="$(GATE_SELFTEST_OUT)/fixable.log"; status=0; \
	GITHUB_STEP_SUMMARY= $(GATE) --out "$(GATE_SELFTEST_OUT)/fixable" \
		--scan own "$(GATE_SEED)" linux/amd64 "$(GATE_FIXTURES)/fixable.json" > "$$log" 2>&1 || status=$$?; \
	cat "$$log"; \
	if [[ $$status -ne 1 ]]; then \
		echo "scan-gate-selftest: the gate did not fail the seeded fixable findings (exit $$status)" >&2; exit 1; \
	fi; \
	for vid in CVE-2026-990001 CVE-2026-990002; do \
		grep -q "^FAIL .* $$vid " "$$log" \
			|| { echo "scan-gate-selftest: $$vid is not named as failing" >&2; exit 1; }; \
	done; \
	GITHUB_STEP_SUMMARY= $(GATE) --out "$(GATE_SELFTEST_OUT)/no-fix" \
		--scan own "$(GATE_SEED)" linux/amd64 "$(GATE_FIXTURES)/no-fix.json" \
		|| { echo "scan-gate-selftest: the gate failed the seeded findings without a fix" >&2; exit 1; }; \
	test "$$(wc -l < "$(GATE_SELFTEST_OUT)/no-fix/no-fix.txt")" -eq 2 \
		|| { echo "scan-gate-selftest: the seeded findings without a fix are not listed" >&2; exit 1; }; \
	echo "scan-gate-selftest: seeded fixable findings fail, seeded findings without a fix pass"

.PHONY: image-packages
# The floors come from deploy/images/images.toml ([[package]]); a failing list
# stops the target, an empty one has nothing to hold the image to.
image-packages: ## Debian packages of the built image at least at the declared fixed versions, both platforms
	@floors="$$($(IMAGES) packages)" || exit 1; \
	test -n "$$floors" || { echo "image-packages: no package declared"; exit 0; }; \
	for arch in amd64 arm64; do \
		echo "image-packages: papaia-flow linux/$$arch"; \
		$(UV_RUN) python scripts/image_contents.py packages "$(IMAGE_OUT)/papaia-flow.$$arch" $$floors || exit 1; \
	done

.PHONY: image-secrets
# Also a file a later layer deletes: it stays in the image (FLO-53-A5).
image-secrets: ## Secret scan over history, settings and every layer of the built image, both platforms (PLT-65-A4)
	@$(OWN_NAMES); \
	for name in $$names; do for arch in amd64 arm64; do \
		$(UV_RUN) python scripts/image_contents.py secrets "$(IMAGE_OUT)/$$name.$$arch" || exit 1; \
	done; done

.PHONY: image-static
# The Flow code as the image ships it, under the paths of the repository, so
# the exception list of check-static applies unchanged.
image-static: ## Kit static suite over the Flow code of the built image, both platforms (PLT-63-A1)
	@for arch in amd64 arm64; do \
		tree="$(IMAGE_OUT)/shipped-code.$$arch"; \
		dirs="$$($(UV_RUN) python scripts/image_contents.py extract "$(IMAGE_OUT)/papaia-flow.$$arch" --out "$$tree")" \
			|| exit 1; \
		test -n "$$dirs" || { echo "image-static: no Flow code in the image" >&2; exit 1; }; \
		echo "image-static: papaia-flow linux/$$arch"; \
		$(KIT) conformance static --root "$$tree" --exceptions static-exceptions.toml $$dirs || exit 1; \
	done

.PHONY: deps-scan
deps-scan: ## Scan every lock file (Python and npm); "critical" and "high" with a fix fail
	@mkdir -p "$(TRIVY_CACHE)" "$(SCAN_OUT)/deps"
	$(TRIVY) fs $(TRIVY_REPORT) --skip-dirs spikes --skip-dirs node_modules --skip-dirs .venv \
		--output /out/scan/deps/lock-files.json /work
	$(GATE) --out "$(SCAN_OUT)/deps" --scan own lock-files source "$(SCAN_OUT)/deps/lock-files.json"

.PHONY: image-push
# The archive build runs first and must give the pinned digest; only then a
# command names the registry (publish in scripts/release_images.py). The registry build
# is compared with the pin once more. The prefix is read from the environment
# and checked by the script; no recipe line carries its text.
image-push: ## Push the image to IMAGE_PUSH_PREFIX, only after the build gave the pinned digest
	@test -n "$${IMAGE_PUSH_PREFIX:-}" || { echo "usage: make image-push IMAGE_PUSH_PREFIX=registry.example/path"; exit 2; }
	@$(OWN_NAMES); \
	for name in $$names; do $(IMAGES) build --out $(IMAGE_OUT) --image "$$name" --verify-pin || exit 1; done; \
	for name in $$names; do \
		$(IMAGES) build --out $(IMAGE_OUT) --push "$${IMAGE_PUSH_PREFIX:-}" --image "$$name" $(IMAGE_BUILD_FLAGS) || exit 1; \
	done

.PHONY: image-sign
# The signature and the attestations are stored in the registry next to the
# image. They are not written to the public transparency log by default: an
# entry there would publish the digest and the path of a private registry.
# `COSIGN_FLAGS=` (empty) writes the log entries, for a public release.
COSIGN_FLAGS ?= --tlog-upload=false
# The key and its passphrase are read from the environment (COSIGN_PRIVATE_KEY,
# COSIGN_PASSWORD) and passed on by name only; they never appear in a command.
# The reference to sign (prefix/name@digest of the pin) comes checked from the
# script; a prefix that is no registry path stops the target.
image-sign: ## Sign the pushed image and attach its CycloneDX lists (cosign, key from the environment)
	@test -n "$${IMAGE_PUSH_PREFIX:-}" || { echo "usage: make image-sign IMAGE_PUSH_PREFIX=registry.example/path"; exit 2; }
	@test -n "$${COSIGN_PRIVATE_KEY:-}" || { echo "COSIGN_PRIVATE_KEY is not set"; exit 2; }
	@$(OWN_NAMES); \
	for name in $$names; do \
		ref="$$($(IMAGES) sign-ref --image "$$name")" || exit 2; \
		$(COSIGN) sign --yes --recursive --key env://COSIGN_PRIVATE_KEY $(COSIGN_FLAGS) "$$ref" || exit 1; \
		for arch in amd64 arm64; do \
			$(COSIGN) attest --yes --type cyclonedx --predicate "/out/$$name.$$arch.cdx.json" \
				--key env://COSIGN_PRIVATE_KEY $(COSIGN_FLAGS) "$$ref" || exit 1; \
		done; \
		echo "image-sign: signed $$ref"; \
	done

# ---------------------------------------------------------------------------
# Standalone edition (ADR 0109): its own uv project under editions/standalone,
# not a member of the root workspace.
# ---------------------------------------------------------------------------
EDITION_DIR := editions/standalone

.PHONY: core-isolated
# The committed tree (HEAD) without editions/, in a fresh temporary directory
# with its own environment: the core builds, lints and tests without the
# edition. The directory is left for inspection; its path is printed.
core-isolated: ## Build, lint and test the core from HEAD without editions/ (ADR 0109)
	@tmp="$$(mktemp -d "$${TMPDIR:-/tmp}/papaia-flow-core.XXXXXX")"; \
	git archive HEAD -- . ':!editions' | tar -x -C "$$tmp"; \
	if [[ -e "$$tmp/editions" ]]; then echo "editions/ in the core tree" >&2; exit 1; fi; \
	echo "core-isolated: $$(git rev-parse --short HEAD) without editions/ in $$tmp"; \
	cd "$$tmp" && git init -q && git add -A && uv sync --frozen --quiet \
		&& $(MAKE) --no-print-directory lint test

.PHONY: edition-lint
edition-lint: ## ruff, mypy, shellcheck and the license allowlist of the standalone edition
	cd $(EDITION_DIR) && uv sync --locked --quiet
	cd $(EDITION_DIR) && $(UV_RUN) ruff check . && $(UV_RUN) ruff format --check .
	cd $(EDITION_DIR) && $(UV_RUN) mypy src tests idp backup acceptance
	shellcheck --severity=style $(EDITION_DIR)/flowctl $(EDITION_DIR)/acceptance/sa-lima.sh
	cd $(EDITION_DIR) && $(UV_RUN) python "$(CURDIR)/scripts/check_licenses.py" --project . \
		--allowlist "$(CURDIR)/license-allowlist.toml" --ignore papaia-flow-standalone

.PHONY: edition-test
edition-test: ## Tests of the standalone edition
	cd $(EDITION_DIR) && uv sync --locked --quiet
	cd $(EDITION_DIR) && $(UV_RUN) pytest tests -q -p no:cacheprovider

.PHONY: edge-test
# The edge as the delivery runs it, in both identity modes, next to stand-ins
# of flow-api and the identity provider (FLO-19). Prefix of the containers and
# network, published port and subnet can be set for a shared host.
EDGE_TEST_NAME ?=
EDGE_TEST_PORT ?=
EDGE_TEST_SUBNET ?=
edge-test: ## Run the TLS edge of the standalone delivery in a container and ask it from the host
	cd $(EDITION_DIR) && uv sync --locked --quiet
	cd $(EDITION_DIR) && FLOW_EDGE_TEST=1 FLOW_EDGE_TEST_NAME="$(EDGE_TEST_NAME)" \
		FLOW_EDGE_TEST_PORT="$(EDGE_TEST_PORT)" FLOW_EDGE_TEST_SUBNET="$(EDGE_TEST_SUBNET)" \
		$(UV_RUN) pytest tests/test_edge_tls.py -q -p no:cacheprovider -k live

.PHONY: standalone-smoke
# The image is built as `make addon-smoke` builds it; the script installs the
# wheel of the edition into a container of it without a network and starts
# the core next to it. Image and container name can be set for a shared host.
STANDALONE_SMOKE_IMAGE ?= papaia-flow:standalone-smoke
standalone-smoke: ## Install the edition offline into the Flow image and start the core with it (container, no network)
	docker build -q -f deploy/images/flow/Dockerfile --target services -t $(STANDALONE_SMOKE_IMAGE) .
	FLOW_IMAGE=$(STANDALONE_SMOKE_IMAGE) $(EDITION_DIR)/tests/container-smoke.sh
	$(MAKE) edge-test

# ---------------------------------------------------------------------------
# Development environment
# ---------------------------------------------------------------------------
.PHONY: dev-env
dev-env: ## Write deploy/compose/dev/.env with random secrets (once) and render the realm
	$(DEV_DIR)/make-env.sh

.PHONY: dev-up
dev-up: dev-env ## Start PostgreSQL and Keycloak with synthetic users
	$(DEV_COMPOSE) up -d --wait

.PHONY: dev-flow-up
dev-flow-up: dev-env ## Build the Flow image and start the dev stack with the Flow services (profile flow)
	$(DEV_COMPOSE) --profile flow up -d --build
	@$(MAKE) --no-print-directory dev-idp

.PHONY: dev-idp
# Public keys only (JWKS) land in $(IDP_KEYS); the admin token goes over a pipe.
IDP_KEYS := $(DEV_DIR)/.idp-keys

dev-idp: ## Bring the dev realm into the state Flow needs with flow-idp setup (ADR 0057)
	@mkdir -p $(IDP_KEYS)/identities $(IDP_KEYS)/directory
	@for i in $$(seq 1 60); do $(DEV_COMPOSE) --profile flow exec -T flow-control test -f /run/flow/idp-client-jwks.json 2>/dev/null && break; sleep 3; done
	@$(DEV_COMPOSE) --profile flow exec -T flow-control cat /run/flow/idp-client-jwks.json > $(IDP_KEYS)/idp-client-jwks.json
	@for id in svc-flow-demo svc-flow-events; do \
	  $(DEV_COMPOSE) --profile flow exec -T flow-control cat /run/flow/idp-identities/$$id-jwks.json > $(IDP_KEYS)/identities/$$id-jwks.json; \
	done
	@$(DEV_COMPOSE) --profile flow exec -T flow-control cat /run/flow/idp-directory/flow-directory-jwks.json > $(IDP_KEYS)/directory/flow-directory-jwks.json
	@$(MAKE) --no-print-directory -s dev-admin-token | $(UV_RUN) flow-idp setup \
	  --config $(DEV_DIR)/keycloak/idp-setup.toml --keys-dir $(IDP_KEYS) \
	  --idp "http://localhost:$${FLOW_DEV_KC_PORT:-58080}" --admin-token-file /dev/stdin $(IDP_FLAGS)

.PHONY: dev-admin-token
dev-admin-token: ## Print an admin token of the dev Keycloak (waits until it answers)
	@for i in $$(seq 1 60); do \
	  curl -fsS -d grant_type=password -d client_id=admin-cli -d username=admin \
	    --data-urlencode "password=$$(sed -n 's/^FLOW_DEV_KC_ADMIN_PASSWORD=//p' $(DEV_DIR)/.env)" \
	    "http://localhost:$${FLOW_DEV_KC_PORT:-58080}/realms/master/protocol/openid-connect/token" 2>/dev/null \
	  | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])' 2>/dev/null && exit 0; sleep 3; done; \
	echo "keycloak not ready" >&2; exit 1

.PHONY: dev-smoke
dev-smoke: ## Smoke test the running dev environment
	FLOW_DEV_SMOKE=1 $(UV_RUN) pytest -m pairing deploy/tests -q -p no:cacheprovider

.PHONY: addon-smoke
addon-smoke: ## Start the papaia add-on bundle hardened next to a throw-away Keycloak (ADR 0074)
	docker build -q -f deploy/images/flow/Dockerfile --target services -t papaia-flow:addon-smoke .
	docker build -q -f deploy/images/postgres/Dockerfile --target postgres --build-arg VERSION=addon-smoke \
		-t papaia-flow-postgres:addon-smoke .
	deploy/papaia-addon/tests/smoke.sh

.PHONY: dev-demo
dev-demo: ## End-to-end demo against the running dev stack (docs/m1/demo.md)
	$(DEV_DIR)/demo/demo.sh

.PHONY: dev-demo-a5
dev-demo-a5: ## Reference workflow A5 (files/move_file) against the running dev stack
	$(DEV_DIR)/demo/demo-a5.sh

.PHONY: dev-demo-r3
dev-demo-r3: ## Reference workflow R3 with stand-ins (sql, llm, notify) against the running dev stack
	$(DEV_DIR)/demo/demo-r3.sh

.PHONY: dev-demo-caller
dev-demo-caller: ## A 'caller' run with the person's token held by flow-control (ADR 0055)
	$(DEV_DIR)/demo/demo-caller.sh

.PHONY: dev-doctor-realm
dev-doctor-realm: ## flow-doctor checks of the dev realm (T-14, T-17, T-27; ADR 0056)
	@curl -fsS -d grant_type=password -d client_id=admin-cli -d username=admin \
	  --data-urlencode "password=$$(sed -n 's/^FLOW_DEV_KC_ADMIN_PASSWORD=//p' $(DEV_DIR)/.env)" \
	  "http://localhost:$${FLOW_DEV_KC_PORT:-58080}/realms/master/protocol/openid-connect/token" \
	  | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])' \
	  | $(UV_RUN) flow-doctor --realm flow-dev --idp "http://localhost:$${FLOW_DEV_KC_PORT:-58080}" --admin-token-file /dev/stdin

.PHONY: dev-demo-tokens
dev-demo-tokens: ## Per-step tokens and context assertion as caller and service (ADR 0056)
	$(DEV_DIR)/demo/demo-tokens.sh

.PHONY: dev-down
dev-down: ## Stop the dev environment (volumes are kept)
	$(DEV_COMPOSE) --profile flow down

.PHONY: dev-reset
dev-reset: ## Stop the dev environment and delete its volumes
	$(DEV_COMPOSE) --profile flow down -v

# ---------------------------------------------------------------------------
# M3 designs (clickable, mock data, no backend; design/m3/README.md)
# ---------------------------------------------------------------------------
DESIGN_PORT ?= 56420

.PHONY: design-m3
design-m3: ## Serve the M3 clickable designs on http://127.0.0.1:$(DESIGN_PORT)
	cd design/m3 && npm ci --no-audit --no-fund && DESIGN_PORT=$(DESIGN_PORT) npm run dev

.PHONY: design-m3-check
design-m3-check: ## Type check, licence and contrast check, browser smoke test of the M3 designs
	cd design/m3 && npm ci --no-audit --no-fund && npm run typecheck && npm run licenses && npm run contrast && DESIGN_PORT=$(DESIGN_PORT) npx playwright test
