# The Letter Room. `make up` takes a clean clone to a running system.
# Needs Docker, Python 3.12+ and Node 20+.

SHELL := /bin/bash
PYTHON ?= $(shell command -v python3.12 || command -v python3)
VENV := .venv
BIN := $(VENV)/bin
LLM ?= fake
PACK ?= flag_pack

.DEFAULT_GOAL := help
.PHONY: help up down clean reset setup infra token test test-all crash engine eval flag

help: ## List the targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-z-]+:.*## / {printf "  make %-9s %s\n", $$1, $$2}' $(MAKEFILE_LIST)
	@echo "  LLM=live  Claude reads the letters (make up LLM=live, needs ANTHROPIC_API_KEY in .env)"

up: setup infra token ## Start everything: Postgres, Hatchet, simulators, workers, desk API and desk
	$(BIN)/python -m letter_room.devstack --web --llm $(LLM)

down: ## Stop Postgres and Hatchet, keeping their data
	docker compose down

clean: ## Stop and delete Postgres and Hatchet data (the next `make up` starts fresh)
	docker compose down -v

reset: setup infra ## Empty the letters and load the demo catalog (while make up is running)
	$(BIN)/python -m letter_room.cli reset

setup: .env $(VENV)/.installed web/node_modules/.package-lock.json ## Install Python and desk dependencies
	@git config core.hooksPath .githooks 2>/dev/null || true

.env:
	cp .env.example .env

$(VENV)/.installed: pyproject.toml
	@$(PYTHON) -c 'import sys; sys.exit(sys.version_info < (3, 12))' \
		|| { echo "Python 3.12 or newer is needed (found $(PYTHON))"; exit 1; }
	test -x $(BIN)/python || $(PYTHON) -m venv $(VENV)
	$(BIN)/pip install -q -U pip
	$(BIN)/pip install -q -e . --group dev
	@touch $@

web/node_modules/.package-lock.json: web/package-lock.json
	@command -v npm >/dev/null || { echo "Node 20 or newer is needed for the desk"; exit 1; }
	cd web && npm ci --no-audit --no-fund

infra: ## Start Postgres and Hatchet and wait until they are healthy
	@command -v docker >/dev/null || { echo "Docker is needed"; exit 1; }
	docker compose up -d --wait

token: setup infra ## Put a working Hatchet token in .env
	@$(BIN)/python scripts/hatchet_token.py

test: setup infra ## Unit and integration tests, and the desk's tests
	$(BIN)/pytest tests/unit tests/integration
	cd web && npm test

test-all: setup infra token ## Every default test, including the ones on a real Hatchet engine
	$(BIN)/pytest
	cd web && npm test

crash: setup infra token ## Kill workers mid-letter, and the seeded chaos loop
	$(BIN)/pytest -m crash

engine: setup infra token ## Restart Hatchet while a letter waits for an Elf
	$(BIN)/pytest -m engine

eval: setup ## Score the reader on the labelled letters (replays recorded answers, no key)
	$(BIN)/python -m letter_room.evaluate

flag: setup infra token ## Run a flag pack: make flag PACK=path/to/pack
	$(BIN)/python scripts/run_pack.py --pack $(PACK)
