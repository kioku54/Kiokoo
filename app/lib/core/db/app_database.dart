import 'package:drift/drift.dart';
import 'package:drift_flutter/drift_flutter.dart';

import 'daos/library_dao.dart';
import 'daos/listening_dao.dart';
import 'daos/outbox_dao.dart';
import 'tables.dart';

part 'app_database.g.dart';

/// The app's local SQLite database (drift).
///
/// Migrations: bump [schemaVersion], then run `make app-db-schema` (drift_dev
/// `make-migrations`): it snapshots the new schema under `drift_schemas/`, regenerates the
/// step-by-step helpers in `app_database.steps.dart` and the schema test fixtures under
/// `test/drift/kioku/`. Write the step in [migration] with `stepByStep(from1To2: ...)` and
/// extend `test/drift/kioku/migration_test.dart`.
@DriftDatabase(
  tables: [Books, Chapters, Downloads, Progress, Bookmarks, Outbox],
  daos: [LibraryDao, ListeningDao, OutboxDao],
)
class AppDatabase extends _$AppDatabase {
  AppDatabase(super.e);

  /// The on-device database (`kioku.sqlite` in the app support directory; IndexedDB/OPFS on
  /// the web, which needs `web/sqlite3.wasm` and `web/drift_worker.js`, see app/README.md).
  factory AppDatabase.open() => AppDatabase(
    driftDatabase(
      name: 'kioku',
      web: DriftWebOptions(
        sqlite3Wasm: Uri.parse('sqlite3.wasm'),
        driftWorker: Uri.parse('drift_worker.js'),
      ),
    ),
  );

  @override
  int get schemaVersion => 1;

  @override
  MigrationStrategy get migration => MigrationStrategy(
    onCreate: (m) => m.createAll(),
    onUpgrade: (m, from, to) async {
      // No upgrades yet (schema v1). Future versions: stepByStep(...) from app_database.steps.dart.
      throw UnsupportedError('no migration from schema $from to $to');
    },
    beforeOpen: (details) async {
      await customStatement('PRAGMA foreign_keys = ON');
    },
  );
}
