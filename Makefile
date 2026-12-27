COMPOSE := docker compose -f deploy/docker-compose.dev.yml
BACKEND := cd backend &&
APP := cd app &&

.PHONY: dev down test test-unit test-corpus test-system test-perf test-live coverage lint fmt migrate \
	app-get app-gen app-openapi app-client app-db-schema app-test app-analyze app-web-assets app-run-web

dev: ## Start the local stack (postgres, minio, api with reload)
	$(COMPOSE) up --build

down: ## Stop the local stack
	$(COMPOSE) down

test: ## All backend tests (integration tests need Docker)
	$(BACKEND) uv run pytest

test-unit: ## Tests that don't need Docker
	$(BACKEND) uv run pytest -m "not integration"

test-corpus: ## Real-world EPUB corpus (downloads public-domain books into tests/corpus/.cache)
	$(BACKEND) uv run python -I tests/corpus/fetch.py && uv run pytest -m corpus tests/corpus -q

coverage: ## All backend tests with line+branch coverage (HTML report in backend/htmlcov)
	$(BACKEND) uv run pytest --cov --cov-report=term-missing:skip-covered --cov-report=html

# Builds the images, starts the production Compose stack (+ local-test and system-test
# overrides) as project $(SYSTEST_PROJECT), bootstraps it with the admin CLI, runs
# backend/tests/system over HTTPS, then tears everything down. Needs Docker; ~10 minutes.
test-system: ## Black-box system + resilience tests on the Compose stack (PYTEST_ARGS=...)
	deploy/scripts/system-test.sh run $(PYTEST_ARGS)

test-perf: ## Performance and load tests (Docker; ~10 min); results in bench/backend/results/
	$(BACKEND) KIOKU_PERF=1 uv run pytest tests/perf -m perf -s

test-live: ## One real ElevenLabs request (~25 credits; key from ELEVENLABS_API_KEY or backend/.env)
	$(BACKEND) uv run pytest -m live tests/live -q

lint: ## Lint, format check, type check
	$(BACKEND) uv run ruff check . && uv run ruff format --check . && uv run pyright

fmt: ## Auto-format and apply safe lint fixes
	$(BACKEND) uv run ruff format . && uv run ruff check --fix .

migrate: ## Apply DB migrations (alembic upgrade head; DATABASE_URL defaults to localhost)
	$(BACKEND) uv run alembic upgrade head

# --- Flutter app (app/) -----------------------------------------------------------------------

DRIFT_WEB_VERSION := 2.36.0
SQLITE3_WEB_VERSION := 3.9.4

app-get: ## Fetch Flutter dependencies
	$(APP) flutter pub get

app-gen: ## Generated app code: drift (build_runner) + Dart API client from the committed OpenAPI
	$(APP) dart run build_runner build --delete-conflicting-outputs && python3 tool/gen_client.py

app-openapi: ## Export the backend's OpenAPI schema to app/openapi/kioku.openapi.json
	unset VIRTUAL_ENV; $(BACKEND) uv run python -c "import json; from app.main import create_app; print(json.dumps(create_app().openapi(), indent=2, ensure_ascii=False))" > ../app/openapi/kioku.openapi.json.tmp \
		&& mv ../app/openapi/kioku.openapi.json.tmp ../app/openapi/kioku.openapi.json

app-client: app-openapi ## Re-export the OpenAPI schema from the backend and regenerate the Dart client
	$(APP) python3 tool/gen_client.py

app-db-schema: ## After bumping the drift schemaVersion: snapshot schema + generate migration helpers/tests
	$(APP) dart run drift_dev make-migrations

app-test: ## Flutter unit + widget tests (integration tests against a live backend are tagged and excluded)
	$(APP) flutter test --exclude-tags live

app-analyze: ## flutter analyze (strict) + check the generated client matches the OpenAPI schema
	$(APP) flutter analyze && python3 tool/gen_client.py --check

app-web-assets: ## Download drift's web runtime (sqlite3.wasm, drift_worker.js) into app/web (gitignored)
	curl -fsSL -o app/web/sqlite3.wasm https://github.com/simolus3/sqlite3.dart/releases/download/sqlite3-$(SQLITE3_WEB_VERSION)/sqlite3.wasm
	curl -fsSL -o app/web/drift_worker.js https://github.com/simolus3/drift/releases/download/drift-$(DRIFT_WEB_VERSION)/drift_worker.js

app-run-web: ## Run the app in Chrome against the local backend (`make dev`)
	$(APP) flutter run -d chrome --web-port 5173 --dart-define-from-file=config/dev.json
