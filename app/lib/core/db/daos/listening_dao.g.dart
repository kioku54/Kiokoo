// GENERATED CODE - DO NOT MODIFY BY HAND

part of 'listening_dao.dart';

// ignore_for_file: type=lint
mixin _$ListeningDaoMixin on DatabaseAccessor<AppDatabase> {
  $BooksTable get books => attachedDatabase.books;
  $ProgressTable get progress => attachedDatabase.progress;
  $BookmarksTable get bookmarks => attachedDatabase.bookmarks;
  ListeningDaoManager get managers => ListeningDaoManager(this);
}

class ListeningDaoManager {
  final _$ListeningDaoMixin _db;
  ListeningDaoManager(this._db);
  $$BooksTableTableManager get books =>
      $$BooksTableTableManager(_db.attachedDatabase, _db.books);
  $$ProgressTableTableManager get progress =>
      $$ProgressTableTableManager(_db.attachedDatabase, _db.progress);
  $$BookmarksTableTableManager get bookmarks =>
      $$BookmarksTableTableManager(_db.attachedDatabase, _db.bookmarks);
}
