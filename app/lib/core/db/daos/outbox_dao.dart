import 'dart:math' as math;

import 'package:drift/drift.dart';

import '../app_database.dart';
import '../tables.dart';

part 'outbox_dao.g.dart';

/// Pending server mutations made while offline. A sync worker (M2.4/M2.6) drains [due]
/// operations in id order and reports each result with [markSucceeded] / [markFailed].
@DriftAccessor(tables: [Outbox])
class OutboxDao extends DatabaseAccessor<AppDatabase> with _$OutboxDaoMixin {
  OutboxDao(super.attachedDatabase);

  static const maxBackoff = Duration(hours: 1);

  /// Queues an operation. With [supersede], pending operations of the same [kind] for the
  /// same [entityId] are dropped first: only the latest matters (e.g. `progress.put`).
  Future<int> enqueue({
    required String kind,
    required String entityId,
    required String payload,
    required DateTime now,
    bool supersede = false,
  }) => transaction(() async {
    if (supersede) {
      await (delete(outbox)..where((t) => t.kind.equals(kind) & t.entityId.equals(entityId))).go();
    }
    return into(outbox).insert(
      OutboxCompanion.insert(
        kind: kind,
        entityId: entityId,
        payload: payload,
        createdAt: now,
        nextAttemptAt: now,
      ),
    );
  });

  /// Operations ready to send at [now], oldest first.
  Future<List<OutboxRow>> due(DateTime now, {int limit = 50}) =>
      (select(outbox)
            ..where((t) => t.nextAttemptAt.isSmallerOrEqualValue(now))
            ..orderBy([(t) => OrderingTerm.asc(t.id)])
            ..limit(limit))
          .get();

  Stream<int> watchPendingCount() {
    final count = outbox.id.count();
    return (selectOnly(outbox)..addColumns([count])).map((r) => r.read(count) ?? 0).watchSingle();
  }

  Future<int> markSucceeded(int id) => (delete(outbox)..where((t) => t.id.equals(id))).go();

  /// Records a failed attempt and schedules the next one with exponential backoff
  /// (5 s, 10 s, 20 s, ... capped at [maxBackoff]).
  Future<void> markFailed(int id, {required String error, required DateTime now}) =>
      transaction(() async {
        final row = await (select(outbox)..where((t) => t.id.equals(id))).getSingleOrNull();
        if (row == null) return;
        final attempts = row.attempts + 1;
        await (update(outbox)..where((t) => t.id.equals(id))).write(
          OutboxCompanion(
            attempts: Value(attempts),
            lastError: Value(error),
            nextAttemptAt: Value(now.add(backoff(attempts))),
          ),
        );
      });

  static Duration backoff(int attempts) {
    final seconds = 5 * math.pow(2, math.min(attempts - 1, 20)).toInt();
    final d = Duration(seconds: seconds);
    return d > maxBackoff ? maxBackoff : d;
  }
}
