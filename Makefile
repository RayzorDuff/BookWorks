SHELL := /bin/bash
PYTHON_BOOTSTRAP ?= python3
VENV := .venv
PYTHON := $(VENV)/bin/python

.PHONY: validate-collection build-collection setup test examples smoke clean distclean update-deps ci release-bookworks

ci: setup test examples

clean:
	rm -rf build examples/*/build
	@find examples -path '*/output/*' ! -name '.gitkeep' -type f -delete

distclean: clean
	rm -rf $(VENV)

update-deps:
	$(PYTHON) -m pip install --upgrade pip setuptools wheel
	$(PYTHON) -m pip install --upgrade -r requirements.txt

release-bookworks:
	@test -n "$(VERSION)" || (echo "Usage: make release-bookworks VERSION=x.y.z" >&2; exit 2)
	$(PYTHON) shared/scripts/release_bookworks.py --version "$(VERSION)"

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
