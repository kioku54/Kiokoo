import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kioku/core/api/api_client.dart';
import 'package:kioku/core/config/app_config.dart';
import 'package:kioku/core/storage/secure_store.dart';
import 'package:kioku/core/storage/token_store.dart';

import '../../support/fake_backend.dart';

const _booksPath = '/api/v1/books';

void main() {
  late FakeAuthServer server;
  late FakeAdapter adapter;
  late InMemoryKeyValueStore kv;
  late TokenStore tokens;
  late int expiredCalls;
  late Dio dio;

  /// Default handler: refresh per [FakeAuthServer], `/books` needs a valid access token.
  Future<ResponseBody> backend(Recorded r) async {
    if (r.path == refreshPath) return server.handleRefresh(r);
    if (r.path == loginPath) return jsonResponse(200, server.loginBody());
    if (!server.accepts(r.authorization)) return errorResponse(401, 'invalid_token');
    return jsonResponse(200, <Object>[]);
  }

  setUp(() async {
    server = FakeAuthServer();
    adapter = FakeAdapter(backend);
    kv = InMemoryKeyValueStore();
    tokens = TokenStore(kv);
    expiredCalls = 0;
    dio = createAuthenticatedDio(
      config: const AppConfig(flavor: Flavor.dev, apiBaseUrl: 'http://api.test'),
      tokens: tokens,
      adapter: adapter,
      onSessionExpired: () => expiredCalls++,
      clock: () => DateTime.utc(2026, 12, 27, 12),
    );
    await tokens.write(server.tokens());
  });

  Future<Response<dynamic>> getBooks() => dio.get<dynamic>(_booksPath);

  Matcher isDio401() => isA<DioException>().having((e) => e.response?.statusCode, 'status', 401);

  test('attaches the access token', () async {
    await getBooks();
    expect(adapter.requests.single.authorization, 'Bearer access-1');
  });

  test('public endpoints get no Authorization header', () async {
    await KiokuApi(dio).auth.login(
      body: const LoginRequest(username: 'u', password: 'p'),
    );
    expect(adapter.to(loginPath).single.authorization, isNull);
  });

  test('without a session: no header, 401 passed through, no refresh', () async {
    await tokens.clear();
    await expectLater(getBooks(), throwsA(isDio401()));
    expect(adapter.requests.single.authorization, isNull);
    expect(server.refreshCalls, 0);
    expect(expiredCalls, 0);
  });

  test('401 → refresh once → retry with the new token; rotated pair stored together', () async {
    server.expireAccess();
    final response = await getBooks();

    expect(response.statusCode, 200);
    expect(server.refreshCalls, 1);
    expect(adapter.to(refreshPath).single.json, {'refresh_token': '$deviceId.refresh-1'});
    expect(adapter.to(_booksPath).map((r) => r.authorization), [
      'Bearer access-1',
      'Bearer access-2',
    ]);
    final stored = await TokenStore(kv).read(); // fresh instance: reads what was persisted
    expect(stored!.accessToken, 'access-2');
    expect(stored.refreshToken, '$deviceId.refresh-2');
    expect(stored.accessExpiresAt, DateTime.utc(2026, 12, 27, 12, 15));
    expect(kv.values.keys, [TokenStore.storageKey]); // one value: atomic
  });

  test('5 parallel requests hitting 401 → exactly one refresh, all retried once', () async {
    server
      ..expireAccess()
      ..refreshDelay = Completer<void>();
    final results = List.generate(5, (_) => getBooks());

    // Let all five fail with 401 and queue behind the single refresh.
    await pumpEventQueue();
    expect(adapter.to(_booksPath).length, 5);
    expect(server.refreshCalls, 1);
    server.refreshDelay!.complete();

    final responses = await Future.wait(results);
    expect(responses.map((r) => r.statusCode), everyElement(200));
    expect(server.refreshCalls, 1);
    expect(server.revoked, isFalse);
    final books = adapter.to(_booksPath).toList();
    expect(books.length, 10);
    expect(books.skip(5).map((r) => r.authorization), everyElement('Bearer access-2'));
    expect(expiredCalls, 0);
  });

  test('a 401 arriving after the refresh finished retries without refreshing again', () async {
    server.expireAccess();
    // Request A is held by the server until after B has refreshed.
    final holdA = Completer<void>();
    adapter.handler = (r) async {
      if (r.path == _booksPath && r.authorization == 'Bearer access-1' && !holdA.isCompleted) {
        if (adapter.to(_booksPath).length == 1) await holdA.future;
      }
      return backend(r);
    };
    final a = getBooks();
    await pumpEventQueue();
    final b = await getBooks(); // 401 → refresh → retry
    expect(b.statusCode, 200);
    holdA.complete();
    expect((await a).statusCode, 200);
    expect(server.refreshCalls, 1);
    expect(server.revoked, isFalse);
  });

  test('refresh rejected → session cleared, onSessionExpired once, no loop', () async {
    server
      ..expireAccess()
      ..revoked = true
      ..refreshDelay = Completer<void>();
    final results = List.generate(
      5,
      (_) => getBooks().then<Object?>((r) => r, onError: (Object e) => e),
    );
    await pumpEventQueue();
    server.refreshDelay!.complete();

    final outcomes = await Future.wait(results);
    expect(outcomes, everyElement(isDio401()));
    expect(server.refreshCalls, 1);
    expect(expiredCalls, 1);
    expect(await tokens.read(), isNull);
    expect(kv.values, isEmpty);
    expect(adapter.to(_booksPath).length, 5); // no retries
  });

  test('a retried request that gets 401 again is not refreshed again', () async {
    server.expireAccess();
    adapter.handler = (r) async {
      if (r.path == refreshPath) return server.handleRefresh(r);
      return errorResponse(401, 'invalid_token'); // even the new token is refused
    };
    await expectLater(getBooks(), throwsA(isDio401()));
    expect(server.refreshCalls, 1);
    expect(adapter.to(_booksPath).length, 2);
  });

  test('refresh network error keeps the session and passes the 401 on', () async {
    server.expireAccess();
    adapter.handler = (r) async {
      if (r.path == refreshPath) {
        throw DioException.connectionError(requestOptions: r.options, reason: 'offline');
      }
      return backend(r);
    };
    await expectLater(getBooks(), throwsA(isDio401()));
    expect(expiredCalls, 0);
    expect((await tokens.read())!.refreshToken, '$deviceId.refresh-1');
  });

  test('refresh 5xx keeps the session', () async {
    server.expireAccess();
    adapter.handler = (r) async =>
        r.path == refreshPath ? errorResponse(503, 'unavailable') : backend(r);
    await expectLater(getBooks(), throwsA(isDio401()));
    expect(expiredCalls, 0);
    expect(await tokens.read(), isNotNull);
  });

  test('logout during a refresh: the new pair is not stored, request fails', () async {
    server
      ..expireAccess()
      ..refreshDelay = Completer<void>();
    final pending = getBooks().then<Object?>((r) => r, onError: (Object e) => e);
    await pumpEventQueue();
    await tokens.clear(); // user logs out meanwhile
    server.refreshDelay!.complete();

    expect(await pending, isDio401());
    expect(await tokens.read(), isNull);
    expect(expiredCalls, 0);
  });

  test('non-401 errors pass through untouched', () async {
    adapter.handler = (r) async => errorResponse(404, 'not_found');
    await expectLater(
      getBooks(),
      throwsA(isA<DioException>().having((e) => e.response?.statusCode, 'status', 404)),
    );
    expect(server.refreshCalls, 0);
  });

  test('a 401 from a public endpoint (login) never triggers a refresh', () async {
    adapter.handler = (r) async => errorResponse(401, 'invalid_credentials');
    await expectLater(
      KiokuApi(dio).auth.login(
        body: const LoginRequest(username: 'u', password: 'x'),
      ),
      throwsA(isDio401()),
    );
    expect(server.refreshCalls, 0);
    expect(expiredCalls, 0);
  });

  test('JSON bodies are replayed on retry', () async {
    server.expireAccess();
    adapter.handler = (r) async {
      if (r.path == refreshPath) return server.handleRefresh(r);
      if (!server.accepts(r.authorization)) return errorResponse(401, 'invalid_token');
      return jsonResponse(201, {
        'id': '00000000-0000-4000-8000-0000000000b1',
        'book_id': '00000000-0000-4000-8000-0000000000b0',
        'chapter_id': '00000000-0000-4000-8000-0000000000c1',
        'position_ms': 1234,
        'note': null,
        'created_at': '2026-12-27T12:00:00Z',
      });
    };
    final created = await KiokuApi(dio).bookmarks.create(
      body: const BookmarkIn(chapterId: '00000000-0000-4000-8000-0000000000c1', positionMs: 1234),
    );
    expect(created.positionMs, 1234);
    final posts = adapter.to('/api/v1/bookmarks').toList();
    expect(posts.length, 2);
    expect(posts[1].json, posts[0].json);
  });
}
