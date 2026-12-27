import 'package:drift/drift.dart';

import '../app_database.dart';
import '../tables.dart';

part 'library_dao.g.dart';

/// Books, chapters and offline downloads.
@DriftAccessor(tables: [Books, Chapters, Downloads])
class LibraryDao extends DatabaseAccessor<AppDatabase> with _$LibraryDaoMixin {
  LibraryDao(super.attachedDatabase);

  Future<void> upsertBooks(List<BooksCompanion> rows) =>
      batch((b) => b.insertAllOnConflictUpdate(books, rows));

  Stream<List<BookRow>> watchBooks() =>
      (select(books)..orderBy([(t) => OrderingTerm.desc(t.createdAt)])).watch();

  Future<BookRow?> bookById(String id) =>
      (select(books)..where((t) => t.id.equals(id))).getSingleOrNull();

  /// Deletes the book; its chapters, downloads (rows), progress and bookmarks cascade.
  /// Downloaded files must be removed from disk by the caller.
  Future<int> deleteBook(String id) => (delete(books)..where((t) => t.id.equals(id))).go();

  /// Makes the book's chapter list exactly [rows]: upserts them and deletes the others.
  Future<void> replaceChapters(String bookId, List<ChaptersCompanion> rows) =>
      transaction(() async {
        final keep = rows.map((r) => r.id.value).toList();
        await (delete(chapters)..where((t) => t.bookId.equals(bookId) & t.id.isNotIn(keep))).go();
        await batch((b) => b.insertAllOnConflictUpdate(chapters, rows));
      });

  Stream<List<ChapterRow>> watchChapters(String bookId) =>
      (select(chapters)
            ..where((t) => t.bookId.equals(bookId))
            ..orderBy([(t) => OrderingTerm.asc(t.idx)]))
          .watch();

  Future<void> saveDownload(DownloadsCompanion row) => into(downloads).insertOnConflictUpdate(row);

  Future<DownloadRow?> downloadFor({required String renderId, required String chapterId}) =>
      (select(downloads)..where((t) => t.renderId.equals(renderId) & t.chapterId.equals(chapterId)))
          .getSingleOrNull();

  Future<int> deleteDownload({required String renderId, required String chapterId}) => (delete(
    downloads,
  )..where((t) => t.renderId.equals(renderId) & t.chapterId.equals(chapterId))).go();

  /// Downloads whose audio no longer matches the server (the chapter was re-rendered, so its
  /// `chapter_key` changed): the app offers to download them again (A§8).
  Future<List<DownloadRow>> outdatedDownloads() {
    final query =
        select(downloads).join([innerJoin(chapters, chapters.id.equalsExp(downloads.chapterId))])
          ..where(
            chapters.chapterKey.isNotNull() &
                chapters.chapterKey.equalsExp(downloads.chapterKey).not(),
          );
    return query.map((r) => r.readTable(downloads)).get();
  }
}
