import 'package:drift/drift.dart';

/// Local mirror of the server library (A§8, A§9). Ids are the server's UUIDs as text.
/// Timestamps are stored as UTC.

@DataClassName('BookRow')
class Books extends Table {
  TextColumn get id => text()();
  TextColumn get title => text()();

  /// JSON array of author names.
  TextColumn get authorsJson => text().named('authors_json').withDefault(const Constant('[]'))();
  TextColumn get status => text()();
  TextColumn get coverUrl => text().nullable()();
  TextColumn get series => text().nullable()();
  RealColumn get seriesIndex => real().nullable()();
  TextColumn get defaultRenderId => text().nullable()();
  DateTimeColumn get createdAt => dateTime()();

  /// When this row was last refreshed from the server.
  DateTimeColumn get syncedAt => dateTime()();

  @override
  Set<Column<Object>> get primaryKey => {id};
}

@DataClassName('ChapterRow')
@TableIndex(name: 'chapters_book_idx', columns: {#bookId, #idx}, unique: true)
class Chapters extends Table {
  TextColumn get id => text()();
  TextColumn get bookId => text().references(Books, #id, onDelete: KeyAction.cascade)();
  IntColumn get idx => integer()();
  TextColumn get title => text()();
  TextColumn get groupTitle => text().nullable()();
  IntColumn get charCount => integer().nullable()();

  /// Audio status in the default render (`ChapterAudioStatus`), null if none.
  TextColumn get status => text().nullable()();
  IntColumn get durationMs => integer().nullable()();

  /// Content hash of the server's current audio; compared with [Downloads.chapterKey].
  TextColumn get chapterKey => text().nullable()();

  @override
  Set<Column<Object>> get primaryKey => {id};
}

/// Audio + timings downloaded for offline listening (A§8). A download whose [chapterKey]
/// differs from the chapter's current key is outdated.
@DataClassName('DownloadRow')
class Downloads extends Table {
  TextColumn get chapterId => text().references(Chapters, #id, onDelete: KeyAction.cascade)();
  TextColumn get renderId => text()();
  TextColumn get chapterKey => text()();
  TextColumn get audioPath => text()();
  TextColumn get timingsPath => text().nullable()();
  IntColumn get sizeBytes => integer().nullable()();
  DateTimeColumn get downloadedAt => dateTime()();

  @override
  Set<Column<Object>> get primaryKey => {renderId, chapterId};
}

/// Listening position per book (A§9.2): last-write-wins on [updatedAt].
@DataClassName('ProgressRow')
class Progress extends Table {
  TextColumn get bookId => text().references(Books, #id, onDelete: KeyAction.cascade)();
  TextColumn get renderId => text()();
  TextColumn get chapterId => text()();
  IntColumn get positionMs => integer()();
  RealColumn get speed => real().withDefault(const Constant(1.0))();
  BoolColumn get finished => boolean().withDefault(const Constant(false))();

  /// When the position was recorded (on whichever device): the newer one wins.
  DateTimeColumn get updatedAt => dateTime()();

  @override
  Set<Column<Object>> get primaryKey => {bookId};
}

@DataClassName('BookmarkRow')
class Bookmarks extends Table {
  /// Client-generated UUID, sent as `BookmarkIn.id` so a retried create is idempotent.
  TextColumn get id => text()();
  TextColumn get bookId => text().references(Books, #id, onDelete: KeyAction.cascade)();
  TextColumn get chapterId => text()();
  IntColumn get positionMs => integer()();
  TextColumn get note => text().nullable()();
  DateTimeColumn get createdAt => dateTime()();

  @override
  Set<Column<Object>> get primaryKey => {id};
}

/// Mutations made offline, waiting to be sent to the server in order.
@DataClassName('OutboxRow')
@TableIndex(name: 'outbox_due_idx', columns: {#nextAttemptAt})
class Outbox extends Table {
  IntColumn get id => integer().autoIncrement()();

  /// Operation, e.g. `progress.put`, `bookmark.create`, `bookmark.delete`.
  TextColumn get kind => text()();

  /// What the operation is about (e.g. the book id for `progress.put`). With [kind] it
  /// identifies operations that supersede each other (see `OutboxDao.enqueue`).
  TextColumn get entityId => text()();

  /// JSON request body / parameters.
  TextColumn get payload => text()();
  DateTimeColumn get createdAt => dateTime()();
  IntColumn get attempts => integer().withDefault(const Constant(0))();
  DateTimeColumn get nextAttemptAt => dateTime()();
  TextColumn get lastError => text().nullable()();
}
