#
# Author: James Cherti
# URL: https://github.com/jamescherti/git-rexec
# Version: 1.1.4
#
# Copyright (C) 2019-2026 James Cherti
#
# This program is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free Software
# Foundation, either version 3 of the License, or (at your option) any later
# version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT
# ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE. See the GNU General Public License for more
# details.
#
# You should have received a copy of the GNU General Public License along with
# this program. If not, see <https://www.gnu.org/licenses/>.
#

PYTHON ?= python3

export PYTHONPATH := $(CURDIR)

SOURCES := git_rexec/*.py tests/*.py

.PHONY: all check test lint format-check typecheck coverage-clean

all: check

# Run every quality gate: formatting, lint, types, tests.
check: format-check lint typecheck test

# --- Static analysis ---

format-check:
	ruff format --check $(SOURCES)

lint:
	ruff check $(SOURCES)

typecheck:
	mypy $(SOURCES)

# --- Tests ---

test: coverage-clean
	$(PYTHON) -m pytest -p no:libtmux -v --cov=. --cov-report=term-missing \
		--cov-report=json tests

# Remove stale coverage data so each test run measures only the current run.
COVERAGE_FILES := .coverage coverage.json
coverage-clean:
	$(PYTHON) -c "import pathlib, sys; \
	[pathlib.Path(p).unlink(missing_ok=True) for p in sys.argv[1:]]" $(COVERAGE_FILES)
