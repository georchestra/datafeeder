# Display help message by default
default: help

AIRFLOW_VERSION ?= 3.4.0
export AIRFLOW_VERSION

help: ## Display this help message
	@echo "Usage: make <target>"
	@echo
	@echo "Possible targets:"
	@grep -Eh '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "    %-30s%s\n", $$1, $$2}'

install-python: ## Install all dependencies using uv + write current user's UID into .env
	uv run poe install
	@grep -q '^AIRFLOW_UID=' .env && sed -i 's/^AIRFLOW_UID=.*/AIRFLOW_UID='"$$(id -u)"'/' .env || printf 'AIRFLOW_UID=%s\n' "$$(id -u)" >> .env

fix-and-check-all-python: install-python ## Fix all issues: linting and formatting
	-uv run poe lint:fix
	-uv run poe fmt:fix
	-uv run poe check --verbose

test-libs: install-python ## Run library tests with pytest
	cd libs/data_manipulation && uv run pytest tests/ -v

test-backend: install-python ## Run backend tests with pytest
	cd apps/backend && uv run pytest tests/ -v

test-backend-coverage: install-python ## Run backend tests with coverage report
	cd apps/backend && uv run pytest tests/ -v --cov=src --cov-report=html --cov-report=term

build-libs: install-python ## Build all shared libraries
	uv build libs/data_manipulation

up: build-libs ## Start all services including Airflow, GeoServer and GeoNetwork using Docker Compose
	docker compose --profile airflow up -d --wait --build

up-no-airflow: build-libs ## Start all services including GeoServer and GeoNetwork using Docker Compose (no Airflow, replaced with the local executor)
	docker compose --profile local-executor up -d --wait --build

up-ai: build-libs ## Start all services with AI metadata generation and Phoenix observability (requires docker/.envs-ai)
	docker compose --profile geoserver --profile geonetwork up -d --wait --build

up-celery: build-libs ## Start all services including GeoServer and GeoNetwork using Docker Compose (no Airflow, replaced with Celery)
	docker compose --profile celery up -d --wait --build

down: ## Stop all services using Docker Compose
	docker compose --profile airflow --profile local-executor --profile celery down

down-v: ## Stop all services and remove volumes using Docker Compose
	docker compose --profile airflow --profile local-executor --profile celery down -v

# Override with BACKEND_RELOAD= to run the backend without auto-reload (CI)
BACKEND_RELOAD ?= --reload --reload-dir ../../apps/backend --reload-dir ../../libs

run-backend: install-python ## Run the backend application
	cd apps/backend && \
	DATAFEEDER_CONFIG="$(CURDIR)/apps/backend/datafeeder.env" \
	AI_ENV_FILE="$(CURDIR)/docker/.envs-ai" sh -c \
	  'uv run alembic upgrade head && uv run uvicorn src.main:app --host 0.0.0.0 --port 8000 $(BACKEND_RELOAD)'

run-backend-with-local-task-executor: install-python ## Run the backend application, using datafeeder-gdal (make up-no-airflow) for ogr2ogr
	cd apps/backend && \
	DATAFEEDER_CONFIG="$(CURDIR)/apps/backend/datafeeder.env" BACKEND_INTERNAL_URL="http://localhost:8000" TASK_EXECUTOR=LOCAL \
	AI_ENV_FILE="$(CURDIR)/docker/.envs-ai" \
	DATAFEEDER_GDAL_DOCKER_EXEC_TARGET=datafeeder-gdal sh -c \
	  'uv run alembic upgrade head && uv run uvicorn src.main:app --host 0.0.0.0 --port 8000 $(BACKEND_RELOAD)'

run-backend-with-celery-task-executor: install-python ## Run the backend application, sending tasks to the Celery worker (make up-celery)
	cd apps/backend && \
	DATAFEEDER_CONFIG="$(CURDIR)/apps/backend/datafeeder.env" BACKEND_INTERNAL_URL="http://localhost:8000" TASK_EXECUTOR=CELERY sh -c \
	  'uv run alembic upgrade head && uv run uvicorn src.main:app --host 0.0.0.0 --port 8000 $(BACKEND_RELOAD)'

docs-serve: ## Serve the documentation locally with live-reload (http://127.0.0.1:8000)
	uv run --with-requirements mkdocs_requirements.txt mkdocs serve

docs-build: ## Build the static documentation site into ./site
	uv run --with-requirements mkdocs_requirements.txt mkdocs build

.PHONY: default help install-python fix-and-check-all-python build-libs up up-no-airflow up-celery down down-v run-backend run-backend-with-celery-task-executor docs-serve docs-build
