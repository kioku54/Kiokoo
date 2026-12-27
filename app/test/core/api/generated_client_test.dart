import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kioku/core/api/api_client.dart';

import '../../support/fake_backend.dart';

void main() {
  group('models', () {
    test('nullable, enum, date-time and nested fields decode', () {
      final book = LibraryBook.fromJson({
        'id': 'b1',
        'title': 'Đồi gió hú',
        'authors': ['Emily Brontë'],
        'cover_url': null,
        'status': 'ready',
        'series': null,
        'series_index': 2,
        'tags': <String>[],
        'created_at': '2026-12-01T10:00:00Z',
        'default_render': {'id': 'r1', 'chapters_total': 34, 'chapters_done': 3},
        'progress': null,
      });
      expect(book.status, BookStatus.ready);
      expect(book.seriesIndex, 2.0);
      expect(book.createdAt, DateTime.utc(2026, 12, 1, 10));
      expect(book.defaultRender!.chaptersDone, 3);
      expect(book.progress, isNull);
    });

    test('unknown enum values do not crash', () {
      expect(BookStatus.fromJson('archived'), BookStatus.unknown);
      expect(() => BookStatus.unknown.toJson(), throwsStateError);
    });

    test('defaults apply when fields are missing', () {
      final prefs = NotificationPrefs.fromJson(const {});
      expect(prefs.mode, NotificationMode.milestones);
      expect(prefs.hideTitles, isFalse);
    });

    test('PATCH bodies: null omitted unless explicitly cleared', () {
      const update = BookUpdate(title: 'Mới', explicitNulls: {'series'});
      expect(update.toJson(), {'title': 'Mới', 'series': null});
    });

    test('date-times are sent in UTC', () {
      final body = ProgressIn(
        renderId: 'r',
        chapterId: 'c',
        positionMs: 10,
        updatedAt: DateTime.utc(2026, 12, 27, 5, 30),
      ).toJson();
      expect(body['updated_at'], '2026-12-27T05:30:00.000Z');
      expect(body['speed'], 1.0);
    });
  });

  group('api', () {
    late FakeAdapter adapter;
    late KiokuApi api;

    setUp(() {
      adapter = FakeAdapter((r) => emptyResponse(204));
      final dio = Dio(BaseOptions(baseUrl: 'http://api.test'))..httpClientAdapter = adapter;
      api = KiokuApi(dio);
    });

    test('path parameters are encoded and enums sent by value', () async {
      adapter.handler = (r) => jsonResponse(200, {
        'action': 'pause',
        'book_status': 'ready',
        'book_deleted': false,
        'renders_changed': 1,
        'jobs_changed': 3,
      });
      final result = await api.processing.action(bookId: 'a b', action: ProcessingAction.pause);
      expect(adapter.requests.single.options.method, 'POST');
      expect(
        adapter.requests.single.options.uri.toString(),
        'http://api.test/api/v1/processing/a%20b/pause',
      );
      expect(result.jobsChanged, 3);
    });

    test('null query parameters are left out', () async {
      adapter.handler = (r) => jsonResponse(200, <Object>[]);
      await api.books.list(q: 'gió', status: BookStatus.ready);
      expect(adapter.requests.single.options.uri.queryParameters, {'q': 'gió', 'status': 'ready'});
    });

    test('204 endpoints return void', () async {
      await api.devices.revoke(deviceId: 'd1');
      expect(adapter.requests.single.options.method, 'DELETE');
      expect(adapter.requests.single.path, '/api/v1/devices/d1');
    });

    test('login and refresh are marked public', () async {
      adapter.handler = (r) => jsonResponse(200, FakeAuthServer().loginBody());
      await api.auth.login(
        body: const LoginRequest(username: 'u', password: 'p', totp: '123456'),
      );
      expect(adapter.requests.single.options.extra[kPublicEndpoint], isTrue);
      expect(adapter.requests.single.json, {'username': 'u', 'password': 'p', 'totp': '123456'});
    });
  });
}
