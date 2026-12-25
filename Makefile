COMPOSE := docker compose -f deploy/docker-compose.dev.yml
BACKEND := cd backend &&

.PHONY: dev down test test-unit test-system lint fmt migrate

dev: ## Start the local stack (postgres, minio, api with reload)
	$(COMPOSE) up --build

down: ## Stop the local stack
	$(COMPOSE) down

test: ## All backend tests (integration tests need Docker)
	$(BACKEND) uv run pytest

test-unit: ## Tests that don't need Docker
	$(BACKEND) uv run pytest -m "not integration"

# Builds the images, starts the production Compose stack (+ local-test and system-test
# overrides) as project $(SYSTEST_PROJECT), bootstraps it with the admin CLI, runs
# backend/tests/system over HTTPS, then tears everything down. Needs Docker; ~10 minutes.
test-system: ## Black-box system + resilience tests on the Compose stack (PYTEST_ARGS=...)
	deploy/scripts/system-test.sh run $(PYTEST_ARGS)

lint: ## Lint, format check, type check
	$(BACKEND) uv run ruff check . && uv run ruff format --check . && uv run pyright

fmt: ## Auto-format and apply safe lint fixes
	$(BACKEND) uv run ruff format . && uv run ruff check --fix .

migrate: ## Apply DB migrations (alembic upgrade head; DATABASE_URL defaults to localhost)
	$(BACKEND) uv run alembic upgrade head
