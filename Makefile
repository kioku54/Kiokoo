COMPOSE := docker compose -f deploy/docker-compose.dev.yml
BACKEND := cd backend &&

.PHONY: dev down test test-unit test-perf lint fmt migrate

dev: ## Start the local stack (postgres, minio, api with reload)
	$(COMPOSE) up --build

down: ## Stop the local stack
	$(COMPOSE) down

test: ## All backend tests (integration tests need Docker)
	$(BACKEND) uv run pytest

test-unit: ## Tests that don't need Docker
	$(BACKEND) uv run pytest -m "not integration"

test-perf: ## Performance and load tests (Docker; ~10 min); results in bench/backend/results/
	$(BACKEND) KIOKU_PERF=1 uv run pytest tests/perf -m perf -s

lint: ## Lint, format check, type check
	$(BACKEND) uv run ruff check . && uv run ruff format --check . && uv run pyright

fmt: ## Auto-format and apply safe lint fixes
	$(BACKEND) uv run ruff format . && uv run ruff check --fix .

migrate: ## Apply DB migrations (alembic upgrade head; DATABASE_URL defaults to localhost)
	$(BACKEND) uv run alembic upgrade head
