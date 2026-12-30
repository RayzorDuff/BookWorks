SHELL := /bin/bash
PYTHON_BOOTSTRAP ?= python3
VENV := .venv
PYTHON := $(VENV)/bin/python

.PHONY: validate-collection build-collection setup test examples smoke clean distclean update-deps ci
.PHONY: prepare-release release-notes release-check release release-bookworks

ci: setup test examples

clean:
	rm -rf build examples/*/build
	@find examples -path '*/output/*' ! -name '.gitkeep' -type f -delete

distclean: clean
	rm -rf $(VENV)

update-deps:
	$(PYTHON) -m pip install --upgrade pip setuptools wheel
	$(PYTHON) -m pip install --upgrade -r requirements.txt

prepare-release:
	@test -n "$(VERSION)" || (echo "Usage: make prepare-release VERSION=x.y.z [RELEASE_DATE=YYYY-MM-DD] [DRY_RUN=1]" >&2; exit 2)
	$(PYTHON) shared/scripts/release_bookworks.py prepare --version "$(VERSION)" \
		$(if $(RELEASE_DATE),--release-date "$(RELEASE_DATE)",) \
		$(if $(filter 1 true yes,$(DRY_RUN)),--dry-run,) \
		$(if $(filter 1 true yes,$(ALLOW_DIRTY)),--allow-dirty,) \
		$(if $(filter 1 true yes,$(SKIP_CHECKS)),--skip-checks,)

release-notes:
	$(PYTHON) shared/scripts/release_bookworks.py notes \
		$(if $(VERSION),--version "$(VERSION)",) \
		$(if $(OUTPUT),--output "$(OUTPUT)",)

release-check:
	$(PYTHON) shared/scripts/release_bookworks.py check \
		$(if $(VERSION),--version "$(VERSION)",) \
		$(if $(filter 1 true yes,$(SKIP_CHECKS)),--skip-checks,)

release:
	@test -n "$(VERSION)" || (echo "Usage: make release VERSION=x.y.z [PUBLISH=1 EXPECTED_SHA=<40-hex>] [CANONICAL_TAG_PUSH=1]" >&2; exit 2)
	$(PYTHON) shared/scripts/release_bookworks.py publish --version "$(VERSION)" \
		$(if $(filter 1 true yes,$(PUBLISH)),--publish,) \
		$(if $(EXPECTED_SHA),--expected-sha "$(EXPECTED_SHA)",) \
		$(if $(REPO),--repo "$(REPO)",) \
		$(if $(EXPECTED_REPO_ID),--expected-repo-id "$(EXPECTED_REPO_ID)",) \
		$(if $(PUSH_URL),--push-url "$(PUSH_URL)",) \
		$(if $(filter 1 true yes,$(CANONICAL_TAG_PUSH)),--canonical-tag-push,) \
		$(if $(filter 1 true yes,$(SKIP_CHECKS)),--skip-checks,)

# Compatibility alias for standalone engine release preparation.
release-bookworks: prepare-release

setup:
	test -x $(PYTHON) || $(PYTHON_BOOTSTRAP) -m venv $(VENV)
	$(PYTHON) -m pip install -q -r requirements.txt

test:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) -m unittest discover -s shared/tests

examples:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) examples/print-collection/run.py
	@set -e; for manifest in examples/*/bookworks.yml; do d=$$(dirname $$manifest); \
	  if [ -f $$d/bookworks.local.example.yml ]; then sed "s#/absolute/path/to/this/collection#$(CURDIR)/$$d#" $$d/bookworks.local.example.yml > $$d/.bookworks.local.yml; fi; \
	  $(MAKE) -C $$d -f $(CURDIR)/collection.mk ENGINE=$(CURDIR) PYTHON=$(abspath $(PYTHON)) validate build; done

smoke:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) examples/smoke.py

validate-collection build-collection:
	@test -n "$(COLLECTION)" || (echo "COLLECTION is required" >&2; exit 2)
	$(MAKE) -C "$(COLLECTION)" -f $(CURDIR)/collection.mk ENGINE=$(CURDIR) PYTHON=$(abspath $(PYTHON)) $(@:-collection=)
