import 'package:drift/drift.dart' hide isNull, isNotNull;
import 'package:drift/native.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kioku/core/db/app_database.dart';
import 'package:kioku/core/db/daos/outbox_dao.dart';

void main() {
  late AppDatabase db;
  final t0 = DateTime.utc(2026, 12, 27, 12);

  setUp(() => db = AppDatabase(NativeDatabase.memory()));
  tearDown(() => db.close());

  Future<void> seedBook([String id = 'b1']) => db.libraryDao.upsertBooks([
    BooksCompanion.insert(
      id: id,
      title: 'Đồi gió hú',
      status: 'ready',
      createdAt: t0,
      syncedAt: t0,
    ),
  ]);

  ChaptersCompanion chapter(String id, int idx, {String? key}) => ChaptersCompanion.insert(
    id: id,
    bookId: 'b1',
    idx: idx,
    title: 'Chương ${idx + 1}',
    chapterKey: Value(key),
  );

  group('library', () {
    test('upsert updates in place', () async {
      await seedBook();
      await db.libraryDao.upsertBooks([
        BooksCompanion.insert(
          id: 'b1',
          title: 'Wuthering Heights',
          status: 'ready',
          createdAt: t0,
          syncedAt: t0,
        ),
      ]);
      final books = await db.libraryDao.watchBooks().first;
      expect(books.single.title, 'Wuthering Heights');
      expect(books.single.authorsJson, '[]');
    });

    test('replaceChapters keeps exactly the given list', () async {
      await seedBook();
      await db.libraryDao.replaceChapters('b1', [
        chapter('c1', 0),
        chapter('c2', 1),
        chapter('c3', 2),
      ]);
      await db.libraryDao.replaceChapters('b1', [chapter('c1', 0), chapter('c3', 1)]);
      final chapters = await db.libraryDao.watchChapters('b1').first;
      expect(chapters.map((c) => c.id), ['c1', 'c3']);
    });

    test('deleting a book cascades to chapters, downloads, progress, bookmarks', () async {
      await seedBook();
      await db.libraryDao.replaceChapters('b1', [chapter('c1', 0, key: 'k1')]);
      await db.libraryDao.saveDownload(
        DownloadsCompanion.insert(
          chapterId: 'c1',
          renderId: 'r1',
          chapterKey: 'k1',
          audioPath: '/a.m4a',
          downloadedAt: t0,
        ),
      );
      await db.listeningDao.saveProgressIfNewer(
        ProgressCompanion.insert(
          bookId: 'b1',
          renderId: 'r1',
          chapterId: 'c1',
          positionMs: 5,
          updatedAt: t0,
        ),
      );
      await db.listeningDao.saveBookmark(
        BookmarksCompanion.insert(
          id: 'bm1',
          bookId: 'b1',
          chapterId: 'c1',
          positionMs: 5,
          createdAt: t0,
        ),
      );

      await db.libraryDao.deleteBook('b1');

      expect(await db.select(db.chapters).get(), isEmpty);
      expect(await db.select(db.downloads).get(), isEmpty);
      expect(await db.select(db.progress).get(), isEmpty);
      expect(await db.select(db.bookmarks).get(), isEmpty);
    });

    test('foreign keys are enforced', () async {
      expect(
        () => db.libraryDao.replaceChapters('nope', [
          ChaptersCompanion.insert(id: 'c9', bookId: 'nope', idx: 0, title: 'x'),
        ]),
        throwsA(isA<SqliteException>()),
      );
    });

    test('downloads with a different chapter_key are outdated', () async {
      await seedBook();
      await db.libraryDao.replaceChapters('b1', [
        chapter('c1', 0, key: 'new'),
        chapter('c2', 1, key: 'same'),
      ]);
      for (final (id, key) in [('c1', 'old'), ('c2', 'same')]) {
        await db.libraryDao.saveDownload(
          DownloadsCompanion.insert(
            chapterId: id,
            renderId: 'r1',
            chapterKey: key,
            audioPath: '/$id.m4a',
            downloadedAt: t0,
          ),
        );
      }
      final outdated = await db.libraryDao.outdatedDownloads();
      expect(outdated.map((d) => d.chapterId), ['c1']);
      expect(
        (await db.libraryDao.downloadFor(renderId: 'r1', chapterId: 'c2'))!.chapterKey,
        'same',
      );
    });
  });

  group('listening', () {
    ProgressCompanion at(int ms, DateTime when) => ProgressCompanion.insert(
      bookId: 'b1',
      renderId: 'r1',
      chapterId: 'c1',
      positionMs: ms,
      updatedAt: when,
    );

    test('progress is last-write-wins on updated_at', () async {
      await seedBook();
      expect(await db.listeningDao.saveProgressIfNewer(at(100, t0)), isTrue);
      expect(
        await db.listeningDao.saveProgressIfNewer(at(50, t0.subtract(const Duration(seconds: 1)))),
        isFalse,
      );
      expect(await db.listeningDao.saveProgressIfNewer(at(60, t0)), isFalse); // tie: keep stored
      expect(
        await db.listeningDao.saveProgressIfNewer(at(200, t0.add(const Duration(seconds: 1)))),
        isTrue,
      );
      final p = await db.listeningDao.progressFor('b1');
      expect(p!.positionMs, 200);
      expect(p.speed, 1.0);
    });

    test('bookmarks ordered by chapter then position', () async {
      await seedBook();
      for (final (id, ch, pos) in [('x', 'c2', 1), ('y', 'c1', 9), ('z', 'c1', 3)]) {
        await db.listeningDao.saveBookmark(
          BookmarksCompanion.insert(
            id: id,
            bookId: 'b1',
            chapterId: ch,
            positionMs: pos,
            createdAt: t0,
          ),
        );
      }
      final list = await db.listeningDao.watchBookmarks('b1').first;
      expect(list.map((b) => b.id), ['z', 'y', 'x']);
      await db.listeningDao.deleteBookmark('y');
      expect((await db.listeningDao.watchBookmarks('b1').first).map((b) => b.id), ['z', 'x']);
    });
  });

  group('outbox', () {
    test('supersede keeps only the latest op for an entity', () async {
      final dao = db.outboxDao;
      await dao.enqueue(
        kind: 'progress.put',
        entityId: 'b1',
        payload: '{"p":1}',
        now: t0,
        supersede: true,
      );
      await dao.enqueue(kind: 'bookmark.create', entityId: 'bm1', payload: '{}', now: t0);
      await dao.enqueue(
        kind: 'progress.put',
        entityId: 'b1',
        payload: '{"p":2}',
        now: t0,
        supersede: true,
      );
      await dao.enqueue(
        kind: 'progress.put',
        entityId: 'b2',
        payload: '{"p":9}',
        now: t0,
        supersede: true,
      );
      final due = await dao.due(t0);
      expect(due.map((o) => (o.kind, o.entityId, o.payload)), [
        ('bookmark.create', 'bm1', '{}'),
        ('progress.put', 'b1', '{"p":2}'),
        ('progress.put', 'b2', '{"p":9}'),
      ]);
      expect(await dao.watchPendingCount().first, 3);
    });

    test('failures back off exponentially; success removes the op', () async {
      final dao = db.outboxDao;
      final id = await dao.enqueue(
        kind: 'bookmark.delete',
        entityId: 'bm1',
        payload: '{}',
        now: t0,
      );
      await dao.markFailed(id, error: 'offline', now: t0);
      expect(await dao.due(t0), isEmpty);
      expect(await dao.due(t0.add(const Duration(seconds: 5))), hasLength(1));
      await dao.markFailed(id, error: 'offline', now: t0);
      final row = (await dao.due(t0.add(const Duration(seconds: 10)))).single;
      expect(row.attempts, 2);
      expect(row.lastError, 'offline');
      await dao.markSucceeded(id);
      expect(await dao.watchPendingCount().first, 0);
    });

    test('backoff is capped', () {
      expect(OutboxDao.backoff(1), const Duration(seconds: 5));
      expect(OutboxDao.backoff(3), const Duration(seconds: 20));
      expect(OutboxDao.backoff(50), OutboxDao.maxBackoff);
    });
  });
}
