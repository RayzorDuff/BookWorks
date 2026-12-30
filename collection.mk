# Targets for a publication collection. In the collection's Makefile:
#   ENGINE ?= ../BookWorks
#   include $(ENGINE)/collection.mk
ENGINE ?= $(patsubst %/,%,$(dir $(lastword $(MAKEFILE_LIST))))
override ENGINE := $(abspath $(ENGINE))
SHELL := /bin/bash
# A collection with private dependencies gets its own environment, so they are
# never installed into the engine's.
PRIVATE_REQUIREMENTS := $(wildcard requirements-private.txt)
PYTHON_BOOTSTRAP ?= python3
PYTHON ?= $(if $(PRIVATE_REQUIREMENTS),$(CURDIR)/.venv,$(ENGINE)/.venv)/bin/python
BOOK ?=
BUILD_PROFILE ?=
export BOOKWORKS_COLLECTION_ROOT := $(CURDIR)
export PYTHONPATH := $(CURDIR)/shared/scripts:$(CURDIR)/shared/extensions:$(ENGINE)/shared/scripts:$(ENGINE)/shared:$(ENGINE)
export PYTHONDONTWRITEBYTECODE := 1
SCRIPTS := $(ENGINE)/shared/scripts

.PHONY: help setup doctor list validate build build-book build-book-style test check-source-assets validate-assets audit-assets
.PHONY: assets-inventory assets-archive assets-materialize assets-verify
.PHONY: clean distclean update-deps ci milestone-parcel-maps composite release-editions print-package print-preflight manuscript-check

help:
	@echo "Engine targets: setup doctor list validate test build build-book validate-assets audit-assets"
	@echo "                assets-inventory assets-archive assets-materialize assets-verify"
	@echo "                composite release-editions print-package print-preflight manuscript-check clean"
	@echo "This collection's targets:"
	@for t in $(sort $(COLLECTION_TARGETS)); do echo "  make $$t"; done

ifneq ($(PRIVATE_REQUIREMENTS),)
setup:
	test -x .venv/bin/python || $(PYTHON_BOOTSTRAP) -m venv .venv
	.venv/bin/python -m pip install -q -r $(ENGINE)/requirements.txt -r requirements-private.txt
else
setup:
	$(MAKE) -C $(ENGINE) setup
endif

doctor:
	$(PYTHON) $(SCRIPTS)/doctor.py

list:
	$(PYTHON) $(SCRIPTS)/list_books.py

check-source-assets:
	$(PYTHON) $(SCRIPTS)/check_source_assets.py

validate-assets:
	$(PYTHON) $(SCRIPTS)/validate_assets.py --strict

audit-assets:
	$(PYTHON) $(SCRIPTS)/validate_assets.py --audit

validate: check-source-assets
	$(PYTHON) $(SCRIPTS)/validate_books.py
	$(PYTHON) $(SCRIPTS)/validate_chapter_numbers.py
	$(PYTHON) $(SCRIPTS)/validate_generated_content_config.py
	$(PYTHON) $(SCRIPTS)/validate_generated_markers.py
	$(PYTHON) $(SCRIPTS)/validate_catalogs.py

test:
	$(PYTHON) $(ENGINE)/collection_tests.py

build-book:
	@test -n "$(BOOK)" || (echo "BOOK is required" >&2; exit 2)
	$(PYTHON) $(SCRIPTS)/build_book.py "$(BOOK)" $(if $(BUILD_PROFILE),--profile "$(BUILD_PROFILE)",)

build-book-style:
	@test -n "$(BOOK)" || (echo "BOOK is required" >&2; exit 2)
	$(PYTHON) $(SCRIPTS)/build_book.py "$(BOOK)" --style "$(STYLE_OVERRIDE)" $(if $(BUILD_PROFILE),--profile "$(BUILD_PROFILE)",)

build: validate
	$(PYTHON) $(SCRIPTS)/build_all_books.py

clean:
	rm -rf build
	@if [ -d publications ]; then find publications -path '*/output/*' ! -name '.gitkeep' -type f -delete; fi

distclean: clean

update-deps:
	$(MAKE) -C $(ENGINE) update-deps

ci: setup validate build

milestone-parcel-maps:
	@set -e; found=0; for config in publications/*/parcel-maps.yml; do \
		[ -f "$$config" ] || continue; found=1; book=$${config%/parcel-maps.yml}; \
		$(MAKE) generate-parcel-maps BOOK="$$book" PARCEL_MAP_FORCE=1; \
		$(MAKE) validate-parcel-maps BOOK="$$book"; \
		$(MAKE) archive-parcel-maps BOOK="$$book" $(if $(strip $(PARCEL_MAP_ARCHIVE_ROOT)),PARCEL_MAP_ARCHIVE_ROOT="$(PARCEL_MAP_ARCHIVE_ROOT)",); \
	done; [ $$found -eq 1 ] || echo "No parcel map configurations in this collection."

# Print production needs XeLaTeX components, as in the monorepo's print targets;
# LibreOffice output fails its preflight.
composite:
	BOOKWORKS_PDF_BACKEND=latex $(PYTHON) $(SCRIPTS)/build_composite.py --profile "$(or $(BUILD_PROFILE),both)"

release-editions:
	@test -n "$(SET)" || (echo "SET is required" >&2; exit 2)
	$(PYTHON) $(SCRIPTS)/release_editions.py --set "$(SET)" --build --jobs $(or $(JOBS),1)

print-package:
	@test -n "$(PRINT_DIR)" || (echo "PRINT_DIR is required" >&2; exit 2)
	$(PYTHON) $(SCRIPTS)/print_production.py --output "$(PRINT_DIR)" $(if $(PRINT_BOOK),--book "$(PRINT_BOOK)",)

print-preflight:
	@test -n "$(PRINT_DIR)" || (echo "PRINT_DIR is required" >&2; exit 2)
	$(PYTHON) $(SCRIPTS)/print_production.py --check "$(PRINT_DIR)"

manuscript-check:
	BOOKWORKS_PDF_BACKEND=latex $(PYTHON) $(SCRIPTS)/print_production.py --check-manuscripts --build

assets-inventory:
	$(PYTHON) $(SCRIPTS)/publication_assets.py inventory $(if $(BOOK),--book "$(BOOK)",)

assets-archive:
	$(PYTHON) $(SCRIPTS)/publication_assets.py archive $(if $(BOOK),--book "$(BOOK)",) $(if $(ARCHIVE_ROOT),--archive-root "$(ARCHIVE_ROOT)",) $(if $(CANVA_ROOT),--canva-root "$(CANVA_ROOT)",)

assets-materialize:
	$(PYTHON) $(SCRIPTS)/publication_assets.py materialize $(if $(BOOK),--book "$(BOOK)",) $(if $(ARCHIVE_ROOT),--archive-root "$(ARCHIVE_ROOT)",) $(if $(FROM),--from "$(FROM)",)

assets-verify:
	$(PYTHON) $(SCRIPTS)/publication_assets.py verify $(if $(BOOK),--book "$(BOOK)",) $(if $(FROM),--from "$(FROM)",)
