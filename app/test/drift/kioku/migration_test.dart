import 'package:drift/drift.dart';
import 'package:drift_dev/api/migrations_native.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kioku/core/db/app_database.dart';

import 'generated/schema.dart';

/// Schema snapshots live in drift_schemas/kioku/ (`make app-db-schema`). When schemaVersion
/// is bumped, `make-migrations` regenerates `generated/` and the step helpers: add a test per
/// step here (`verifier.migrateAndValidate(db, n)` from `verifier.schemaAt(n - 1)`), ideally
/// with data (`verifier.testWithDataIntegrity`).
void main() {
  driftRuntimeOptions.dontWarnAboutMultipleDatabases = true;
  late SchemaVerifier verifier;

  setUpAll(() => verifier = SchemaVerifier(GeneratedHelper()));

  test('the code creates exactly the latest snapshot (forgot make app-db-schema?)', () async {
    final db = AppDatabase(await verifier.startAt(GeneratedHelper.versions.last));
    expect(db.schemaVersion, GeneratedHelper.versions.last);
    await verifier.migrateAndValidate(db, db.schemaVersion);
    await db.close();
  });
}
