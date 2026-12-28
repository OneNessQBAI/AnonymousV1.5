SHELL := /bin/bash
PY ?= python3
VENV ?= .venv
BIN := $(VENV)/bin
PIP := $(BIN)/pip
PYTHON := $(BIN)/python

.DEFAULT_GOAL := help

.PHONY: help
help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[00;32m%-16s\033[0m %s\n", $$1, $$2}'

$(BIN)/python:
	$(PY) -m venv $(VENV)
	$(PIP) install --upgrade pip

.PHONY: install
install: $(BIN)/python ## Create the venv and install every dependency
	$(PIP) install -r requirements-dev.txt

.PHONY: setup
setup: ## Install every dependency (Docker, Python, Ollama, the model) and launch
	@if [ "$$(uname -s)" = "Darwin" ] || [ "$$(uname -s)" = "Linux" ]; then \
		./scripts/install.sh; \
	else \
		powershell -ExecutionPolicy Bypass -File scripts/install.ps1; \
	fi

.PHONY: setup-linux
setup-linux: ## Install every dependency on Linux or macOS and launch
	./scripts/install.sh

.PHONY: setup-windows
setup-windows: ## Install every dependency on Windows and launch
	powershell -ExecutionPolicy Bypass -File scripts/install.ps1

.PHONY: install-tools
install-tools: ## Install the tool corpus (needs a Kali or Debian host)
	./docker/install-tools.sh --install

.PHONY: verify-tools
verify-tools: ## Assert that the tool corpus is installed
	./docker/install-tools.sh --verify

.PHONY: manifest
manifest: ## Rebuild app/tools/manifest.json from the corpus
	$(PYTHON) scripts/build_manifest.py

.PHONY: test
test: ## Run the test-suite
	$(PYTHON) -m pytest -q

.PHONY: serve
serve: ## Run the API against the local model
	$(PYTHON) -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

.PHONY: web-install
web-install: ## Install the front-end dependencies
	cd web && npm install --no-audit --no-fund

.PHONY: web-dev
web-dev: ## Run the front end in development mode
	cd web && npm run dev

.PHONY: web-build
web-build: ## Build the static PWA into web/out
	cd web && node scripts/make-icons.mjs && npm run export

.PHONY: icons
icons: ## Regenerate the PWA icons
	cd web && node scripts/make-icons.mjs

.PHONY: docker
docker: ## Build the container image
	docker build -f docker/Dockerfile -t anonymous-v15:latest --build-arg INSTALL_WORDLISTS=0 .

.PHONY: docker-verify
docker-verify: ## Assert that the tool corpus inside the image is complete
	docker run --rm --entrypoint /opt/anon15/docker/install-tools.sh anonymous-v15:latest --verify

.PHONY: docker-run
docker-run: ## Run the container with compose
	docker compose up -d --build
	@echo "console: http://127.0.0.1:8000"

.PHONY: docker-shell
docker-shell: ## Open a shell inside the running container
	docker compose exec anon15 shell

.PHONY: clean
clean: ## Remove build artefacts and caches
	rm -rf .pytest_cache **/__pycache__ web/.next web/out
	find . -name '*.pyc' -delete
