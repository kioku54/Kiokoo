# Kioku app (Flutter)

Android + iOS client for the Kioku backend (web build for development and tests only).
Milestone status: **M2.1** — skeleton, auth, API client, local DB. See
`docs/implementation-plan.md` §5 for M2.2–M2.7.

## Layout

```text
app/
├── config/                 dev.json, prod.example.json (--dart-define-from-file; no secrets)
├── openapi/                kioku.openapi.json: backend schema snapshot (input of the client)
├── tool/gen_client.py      OpenAPI → Dart models + dio API classes (stdlib Python, no Java)
├── drift_schemas/          drift schema snapshots per version (migration tests)
├── lib/
│   ├── main.dart, app.dart          bootstrap, MaterialApp.router, theme, l10n
│   ├── core/
│   │   ├── api/                     generated/ client, AuthInterceptor, ApiException
│   │   ├── config/                  AppConfig (flavor, API URL)
│   │   ├── db/                      drift database, tables, DAOs
│   │   ├── routing/                 go_router + auth redirect
│   │   ├── storage/                 secure storage, TokenStore, install id
│   │   ├── theme/                   Material 3 light/dark
│   │   └── providers.dart           Riverpod wiring of the core services
│   ├── features/
│   │   ├── auth/                    data/ (repository) · application/ (controllers) · presentation/
│   │   ├── library/  processing/  settings/      tab placeholders (M2.3, M2.6, M2.7)
│   │   └── upload/  player/  read_along/         M2.2, M2.4, M2.5
│   ├── shell/                       bottom-navigation shell
│   └── l10n/                        app_vi.arb (template, default), app_en.arb
└── test/                            unit + widget tests (support/fake_backend.dart)
```

Each feature follows `data/` (API + DB access) → `application/` (Riverpod notifiers) →
`presentation/` (widgets).

## Running

Requires Flutter 3.50 (stable). From the repo root:

```sh
make app-get                      # flutter pub get
make dev                          # backend stack on http://localhost:8000 (other terminal)
make app-run-web                  # Chrome, dev flavor
```

Device builds (need Xcode / Android SDK):

```sh
cd app
flutter run --dart-define-from-file=config/dev.json            # dev, http://localhost:8000
cp config/prod.example.json config/prod.json                   # set the real https URL
flutter build apk --release --dart-define-from-file=config/prod.json
```

`KIOKU_FLAVOR` is `dev` or `prod`; `KIOKU_API_BASE_URL` is the API origin. A prod build
refuses to start with a non-https URL. On the Android emulator the host's backend is
`http://10.0.2.2:8000` (make a `config/emulator.local.json`, gitignored). Plain HTTP is allowed
only in Android debug builds and, on iOS, only to local-network hosts (ATS
`NSAllowsLocalNetworking`).

**Web**: drift needs its web runtime: `make app-web-assets` downloads `sqlite3.wasm` and
`drift_worker.js` into `web/` (gitignored). The backend sends no CORS headers, so a browser
on another origin (`localhost:5173`) cannot call `localhost:8000` yet — see "Open points".

## Generated code

| What | Source | Command |
| --- | --- | --- |
| API client `lib/core/api/generated/` | `openapi/kioku.openapi.json` | `make app-client` (re-exports the schema from `backend/`, then generates) |
| drift `*.g.dart` | `lib/core/db/` | `make app-gen` (build_runner + client from the committed schema) |
| l10n `lib/l10n/app_localizations*.dart` | `lib/l10n/*.arb` | `flutter pub get` / any `flutter` build |

All generated files are committed; CI regenerates them and fails on any diff, and checks that
the OpenAPI snapshot matches the backend.

`tool/gen_client.py` supports exactly what FastAPI emits for this API and fails on anything
else. Per tag it produces a class (`api.books.list(...)`, `api.auth.login(body: ...)`), models
with `fromJson`/`toJson`, enums with an `unknown` fallback (a newer backend never crashes the
app), `explicitNulls` to send `null` in PATCH bodies, and marks endpoints without security
(login, refresh) as public so the auth interceptor leaves them alone.

## Auth (D-8)

* Tokens live in secure storage (Keychain / Keystore) as **one** JSON value, so the access
  token and the rotated refresh token are always written together.
* `AuthInterceptor` adds `Authorization: Bearer …`. On 401 it refreshes **single-flight**:
  concurrent 401s wait for the same refresh, then retry once. A rejected refresh (4xx) clears
  the session and routes to login with a notice; a network error keeps the session (offline
  use) and passes the 401 on. A refresh finishing after a logout is discarded.
* Login is two-step: username/password, then a 6-digit TOTP code. The backend returns the same
  401 for a wrong password and a missing code, so the app remembers that an account uses TOTP
  (asks for the code up front next time) and offers "enter a code" after a 401. If the
  backend later returns `totp_required`, the app jumps to the code step directly.
* 429 shows the `Retry-After` wait and disables sign-in until then.

## Local database

drift tables `books`, `chapters`, `downloads`, `progress`, `bookmarks`, `outbox` (pending
sync operations, superseding per entity, exponential backoff). Schema v1.

Migrations: bump `schemaVersion` in `lib/core/db/app_database.dart`, run `make app-db-schema`
(drift `make-migrations`: snapshots the schema into `drift_schemas/`, generates step helpers and
test fixtures), write the step with `stepByStep(...)`, extend `test/drift/kioku/migration_test.dart`.

## Tests

```sh
make app-test       # flutter test (unit + widget; in-memory SQLite)
make app-analyze    # flutter analyze + generated-client freshness
```

`test/support/fake_backend.dart` simulates the backend's token rotation and reuse detection,
so a double refresh would fail the tests the same way it would revoke a real device.
