import 'package:drift/drift.dart';

import '../app_database.dart';
import '../tables.dart';

part 'listening_dao.g.dart';

/// Listening progress and bookmarks.
@DriftAccessor(tables: [Progress, Bookmarks])
class ListeningDao extends DatabaseAccessor<AppDatabase> with _$ListeningDaoMixin {
  ListeningDao(super.attachedDatabase);

  Future<ProgressRow?> progressFor(String bookId) =>
      (select(progress)..where((t) => t.bookId.equals(bookId))).getSingleOrNull();

  Stream<ProgressRow?> watchProgress(String bookId) =>
      (select(progress)..where((t) => t.bookId.equals(bookId))).watchSingleOrNull();

  /// Stores [row] unless the stored position is newer (last-write-wins on `updated_at`,
  /// A§9.2). Used both for local writes and for positions coming from the server.
  /// Returns whether [row] was stored.
  Future<bool> saveProgressIfNewer(ProgressCompanion row) => transaction(() async {
    final existing = await progressFor(row.bookId.value);
    if (existing != null && !row.updatedAt.value.isAfter(existing.updatedAt)) return false;
    await into(progress).insertOnConflictUpdate(row);
    return true;
  });

  Stream<List<BookmarkRow>> watchBookmarks(String bookId) =>
      (select(bookmarks)
            ..where((t) => t.bookId.equals(bookId))
            ..orderBy([
              (t) => OrderingTerm.asc(t.chapterId),
              (t) => OrderingTerm.asc(t.positionMs),
            ]))
          .watch();

  Future<void> saveBookmark(BookmarksCompanion row) => into(bookmarks).insertOnConflictUpdate(row);

  Future<int> deleteBookmark(String id) => (delete(bookmarks)..where((t) => t.id.equals(id))).go();
}
