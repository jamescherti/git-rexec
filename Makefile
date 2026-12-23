# Makefile

RUFF ?= ruff
MYPY ?= mypy
PYTEST ?= pytest
COVERAGE_FILES := .coverage .coverage.* coverage.json

ifeq ($(wildcard tests),tests)
TARGETS := git_rexec tests
CHECK_DEPS := format-check ruff-check typecheck pytest
else
TARGETS := git_rexec
CHECK_DEPS := format-check ruff-check typecheck
endif

.PHONY: all check pytest ruff-check format-check typecheck coverage-clean

all: check

check: $(CHECK_DEPS)

format-check:
	$(RUFF) format --check $(TARGETS)

ruff-check:
	$(RUFF) check $(TARGETS)

typecheck:
	$(MYPY) $(TARGETS)

pytest: coverage-clean
	$(PYTEST)

coverage-clean:
	rm -f $(COVERAGE_FILES)
