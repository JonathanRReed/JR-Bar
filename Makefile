.PHONY: bootstrap fast fast-fix final-test format lint test test-full test-serial test-portable swift-test swift-probe proofs-smoke package package-python clean-install install-pkg verify verify-portable release release-check clean

# The packaged app: build/macos-pkg/app/JR-Bar.app plus dist/JR-Bar-<version>.pkg,
# dist/JR-Bar-<version>.zip and, with the Sparkle key in the keychain,
# dist/appcast.xml. Signs with the best identity in the keychain and
# notarizes when the jrbar-notary profile exists (packaging/README.md).
PYTHON ?= $(shell ROOT_DIR="$(CURDIR)" bash scripts/python-env.sh --print-python)
export PYTHON
export PYTHONPATH := $(CURDIR)/src$(if $(PYTHONPATH),:$(PYTHONPATH))
VERSION := $(shell sed -n 's/^version = "\([^"]*\)"$$/\1/p' pyproject.toml | head -1)

bootstrap:
	./scripts/bootstrap-dev.sh

fast:
	"$(PYTHON)" scripts/verify_fast.py

fast-fix:
	"$(PYTHON)" scripts/verify_fast.py --fix

final-test:
	./scripts/final-test.sh

format:
	"$(PYTHON)" -m ruff check --fix src tests packaging scripts

lint:
	"$(PYTHON)" -m ruff check src tests packaging scripts

# The developer run keeps representative cases and skips the marked scale,
# exhaustive parameter extremes and native-tool checks. CI and release use
# unfiltered pytest, as do test-full and test-serial.
JRBAR_PYTEST_WORKERS ?= 8
test:
	"$(PYTHON)" -m pytest tests -q -n "$(JRBAR_PYTEST_WORKERS)" --dist loadfile -m "not full_suite"

# Also records which tests run which code, so `make fast` can pick the tests for a change.
test-full:
	PYTHONPATH="$(CURDIR):$(PYTHONPATH)" "$(PYTHON)" -m pytest tests -q -n "$(JRBAR_PYTEST_WORKERS)" --dist loadfile -p scripts.test_map

test-serial:
	"$(PYTHON)" -m pytest tests -q

test-portable:
	./scripts/verify.sh --no-bootstrap --portable --skip-build

# The app's Swift suites (SwiftPM, Command Line Tools). final-test runs this,
# so a crashing suite fails the final gate; `make package` and `make release`
# do not, so run final-test before them. `make fast` stays Python-only.
swift-test:
	"$(PYTHON)" scripts/check_temp_leaks.py --swift

# Run render proofs in their own serial invocation. Do not export the
# render flag into the behaviour suite. Keep the PNGs by setting the
# directory, and pass --skip-build in SWIFT_PROOF_TEST_FLAGS after a build.
SWIFT_PROOF_TEST_FLAGS ?=
proofs-smoke:
	@filter=$$("$(PYTHON)" scripts/swift_test_gates.py proof-filter) || exit $$?; \
	dir="$${JRBAR_RENDER_PROOF_DIR:-$$(mktemp -d "$${TMPDIR:-/tmp}/jrbar-proofs-smoke.XXXXXX")}"; \
	cd app && JRBAR_RENDER_PROOF=1 JRBAR_RENDER_PROOF_DIR="$$dir" swift test $(SWIFT_PROOF_TEST_FLAGS) --no-parallel \
	  --filter "$$filter"; status=$$?; \
	if [ -z "$$JRBAR_RENDER_PROOF_DIR" ]; then rm -rf "$$dir"; fi; exit $$status

# Run one opt-in benchmark or interactive probe, for example PROBE=reply-decode.
swift-probe:
	"$(PYTHON)" scripts/swift_test_gates.py probe "$(PROBE)"

package:
	./packaging/build_macos_pkg.sh

# Installs dist/JR-Bar-<version>.pkg for this user (~/Applications, no
# password: the distribution allows a home-directory install) after removing
# any JR-Bar.app already there, then opens it. `sudo installer -pkg
# dist/JR-Bar-$(VERSION).pkg -target /` is the /Applications install.
clean-install: install-pkg

install-pkg:
	@test -f dist/JR-Bar-$(VERSION).pkg || { echo "dist/JR-Bar-$(VERSION).pkg is missing: run make package" >&2; exit 1; }
	./scripts/install-agents.sh --pkg dist/JR-Bar-$(VERSION).pkg

# The Python wheel and sdist (developer artifacts), not the app.
package-python:
	rm -rf build/python-release dist/jrbar-*.whl dist/jrbar-*.tar.gz
	"$(PYTHON)" -m build --no-isolation --outdir dist
	"$(PYTHON)" -m twine check dist/jrbar-*.whl dist/jrbar-*.tar.gz
	"$(PYTHON)" scripts/verify_clean_install.py

verify:
	./scripts/verify.sh

verify-portable:
	./scripts/verify.sh --portable

# The checked front door. release.sh refuses a dirty tree, a branch other than
# main, a local main that is not origin/main, a CHANGELOG top section that is
# not this version's or still says unreleased, an existing tag and a build
# number that did not go up, writes the notes, then hands off to
# scripts/publish_release.sh. It publishes.
release:
	./scripts/release.sh

# The same checks and the notes, with nothing published. The release gate,
# signing and the check for an existing GitHub release wait for publish time.
release-check:
	./scripts/release.sh --dry-run

clean:
	rm -rf build dist .pytest_cache .ruff_cache .coverage htmlcov
	find src tests packaging scripts -type d -name __pycache__ -prune -exec rm -rf {} +
