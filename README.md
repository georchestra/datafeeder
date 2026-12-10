# Datafeeder

[![E2E tests](https://github.com/georchestra/datafeeder/actions/workflows/e2e-tests.yml/badge.svg?branch=main)](https://github.com/georchestra/datafeeder/actions/workflows/e2e-tests.yml?query=branch%3Amain)

Data ingestion module for geOrchestra - supports CSV, GeoPackage, GeoJSON, tabular JSON, Zipped-Shapefile, Parquet, GeoParquet files & OGC services, FTP, Database.

## Prerequisites

- Python 3.12
- Node 22.20.0+
- Docker & Docker Compose

You can use the provided Makefile to manage the development environment and run common tasks. `make help` is self-explanatory.

First install uv:

```bash
# Install uv if you don't have it yet
curl -LsSf https://astral.sh/uv/install.sh | sh
# verify that uv is usable
uv --version
```

## Docker quick-start

Then, you can setup the development environment:

````
Running services:
```bash
# Launch all services + GeoServer + GeoNetwork
make up

# Then launch the backend:
make run-backend

# And in another terminal, launch the frontend:
cd apps/frontend && npm install && npm start
````

`libs/data_manipulation` is bind-mounted into the Airflow containers, so source edits are picked up live. After changing `libs/data_manipulation/pyproject.toml` dependencies, rebuild with `docker compose up -d --build`.

### Develop without Airflow

When Airflow isn't needed (working on some UI, or integration with data or metadata provider), it may be faster to start the composition without it.
Instead of above commands you can use those ones:

```
# Launch without airflow
make up-no-airflow
# Then launch the backend:
make run-backend-with-local-task-executor
# And in another terminal, launch the frontend:
cd apps/frontend && npm install && npm start
```

To test recurrence without Airflow, use the Celery executor instead: `make up-celery`, then
`make run-backend-with-celery-task-executor`.

## Application Access

### Gateway for the Authentication

The Datafeeder application is accessible through a gateway that handles authentication and routing to the frontend and backend services.

- **URL**: http://localhost:8080/
- **Credentials**: `testadmin/testadmin`

It redirects, by default, to the frontend at http://localhost:8080/dataset/.

### Frontend

The Datafeeder frontend is built with Angular 20 and provides the user interface for managing data ingestion workflows. It features a modern, component-based architecture using Tailwind CSS for styling.

- **Gateway URL**: http://localhost:8080/dataset/
- **URL**: http://localhost:8001/

For detailed information about the frontend application structure, development setup, and guidelines, see the [frontend README](./apps/frontend/README.md).

### Backend

The Datafeeder backend is built with FastAPI and serves as the core API for data ingestion operations.

- **Gateway URL**: http://localhost:8080/datafeeder-backend/
- **Direct URL**: http://localhost:8000/
- **API Documentation**: http://localhost:8000/docs

### Airflow ELT

The ELT application uses Apache Airflow for data orchestration and workflow management.

- **URL**: http://localhost:8080/airflow
- **Direct URL**: http://localhost:8081
- **Airflow API Documentation**: http://localhost:8081/docs
- **Credentials**: `airflow/airflow`

### Task Executors

`TASK_EXECUTOR` selects the task execution engine:

- **Airflow** (default): full-featured workflow orchestration with web UI, task logs and run history
- **Local**: runs tasks in the backend process, without recurrence (see [Develop without Airflow](#develop-without-airflow))
- **Celery**: runs tasks in a Celery worker and recurrences with Celery beat, without task logs nor run history

### GeoServer and GeoNetwork

These services are included in the full setup of Datafeeder for geospatial data management.

- **GeoServer URL**: http://localhost:8080/geoserver
- **GeoNetwork URL**: http://localhost:8080/geonetwork

### AI metadata generation (optional)

Datafeeder can automatically generate metadata fields (abstract, keywords, topic category) using an LLM after a dataset is imported. This feature is **disabled by default**.

#### Setup

1. Copy the example file and fill in your values:

```bash
cp docker/.envs-ai.example docker/.envs-ai
```

2. Edit `docker/.envs-ai`:

```env
AI_ENABLED=true
AI_PROVIDER=ollama          # openai | ollama | mistral | openrouter
AI_MODEL=llama3.2:1b
AI_BASE_URL=http://ollama:11434
AI_API_KEY=                 # required for openai / mistral / openrouter
```

> ⚠️ **Never commit `docker/.envs-ai`** — it may contain API keys. It is already listed in `.gitignore`.

#### Disabling thinking mode

Some models (DeepSeek-R1, QwQ, etc.) run a reasoning step before answering, which significantly increases response time. Thinking mode is **disabled by default** in Datafeeder. If you use such a model and notice `<think>` tokens in the output or slow responses, ensure your model actually supports the `think=false` parameter — not all Ollama versions or llama.cpp builds honour it.

3. Start the stack with the AI mode:

```bash
make up-ai
```

- **Phoenix UI**: http://localhost:6006

## License

This project is licensed under the GNU General Public License v3.0. See the [LICENSE](LICENSE) file for details.
