# Developer shortcuts. Run `make help` to list them.
# Requires uv (https://docs.astral.sh/uv/) for `make install`, Node.js for `make web`, Docker for `make docker`.

VENV   ?= .venv
PYTHON ?= 3.12
BIN    := $(VENV)/bin
PORT   ?= 7878

.PHONY: help install test lint check web up docker

help:  ## List the available targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  make %-8s %s\n", $$1, $$2}'

install:  ## Create the virtualenv, install LeanQA in editable mode with dev tools, download Chromium
	@test -x $(BIN)/python || uv venv --python $(PYTHON) $(VENV)
	VIRTUAL_ENV=$(VENV) uv pip install -e ".[dev,ocr]"
	$(BIN)/leanqa install-browser

TEST_WORKERS ?= auto

test:  ## Run the test suite (unit + end-to-end in a real browser), in parallel (TEST_WORKERS=0: one process)
	$(BIN)/pytest -q -n $(TEST_WORKERS)

lint:  ## Check the code style
	$(BIN)/ruff check src tests

check: lint test  ## Everything to run before a push: the code style, then the whole test suite
	@echo "check: lint and tests passed; run 'make web' as well when web/ changed"

web:  ## Build the web panel into src/leanqa/web_dist
	cd web && npm ci && npm run build

up:  ## Start the panel (http://localhost:7878; override with PORT=...)
	$(BIN)/leanqa up --port $(PORT)

docker:  ## Build the image and start LeanQA with Docker Compose
	docker compose up -d --build
