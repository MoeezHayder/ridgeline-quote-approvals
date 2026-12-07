VENV ?= .venv
PY := $(VENV)/bin/python
PORT ?= 5000

export PYTHONPATH := src

.PHONY: install run mock process test lint format

install:
	test -d $(VENV) || python3.13 -m venv $(VENV)
	$(PY) -m pip install -r requirements-dev.txt

run:
	$(VENV)/bin/flask --app ridgeline.app:create_app run --port $(PORT)

mock:
	./scripts/run_mock_stock_api.sh

process:
	$(PY) -m ridgeline.cli.process_drafts

test:
	$(PY) -m pytest

lint:
	$(VENV)/bin/ruff check .
	$(VENV)/bin/ruff format --check .

format:
	$(VENV)/bin/ruff check --fix .
	$(VENV)/bin/ruff format .
