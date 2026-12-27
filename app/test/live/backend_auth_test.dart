/// End-to-end auth against a real backend (D-8). Excluded by default (tag `live`).
///
/// ```sh
/// make dev                                                   # repo root, other terminal
/// docker compose -f deploy/docker-compose.dev.yml exec api python -m app.cli create-user --username me
/// cd app && KIOKU_LIVE_API=http://localhost:8000 KIOKU_LIVE_USER=me KIOKU_LIVE_PASSWORD=... \
///   flutter test --tags live
/// ```
///
/// Each run logs in once (one new device row; it is revoked again at the end). Accounts with
/// TOTP are not supported here.
@Tags(['live'])
library;

import 'dart:io';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:dio/io.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kioku/core/api/api_client.dart';
import 'package:kioku/core/config/app_config.dart';
import 'package:kioku/core/storage/secure_store.dart';
import 'package:kioku/core/storage/token_store.dart';

/// Real HTTP, counting requests per path.
class _CountingAdapter implements HttpClientAdapter {
  final _inner = IOHttpClientAdapter();
  final counts = <String, int>{};

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) {
    counts.update(options.uri.path, (n) => n + 1, ifAbsent: () => 1);
    return _inner.fetch(options, requestStream, cancelFuture);
  }

  @override
  void close({bool force = false}) => _inner.close(force: force);
}

void main() {
  final env = Platform.environment;
  final base = env['KIOKU_LIVE_API'];
  final user = env['KIOKU_LIVE_USER'];
  final password = env['KIOKU_LIVE_PASSWORD'];
  final skip = base == null || user == null || password == null
      ? 'set KIOKU_LIVE_API, KIOKU_LIVE_USER, KIOKU_LIVE_PASSWORD'
      : null;

  test('login → refresh single-flight under 5 parallel 401s → logout', () async {
    final tokens = TokenStore(InMemoryKeyValueStore());
    final adapter = _CountingAdapter();
    var expired = 0;
    final api = createKiokuApi(
      config: AppConfig.parse(flavorName: 'dev', apiBaseUrl: base!),
      tokens: tokens,
      adapter: adapter,
      onSessionExpired: () => expired++,
    );

    final pair = await api.auth.login(
      body: LoginRequest(username: user!, password: password!, deviceName: 'kioku live test'),
    );
    final session = AuthTokens(
      deviceId: pair.deviceId,
      accessToken: pair.accessToken,
      refreshToken: pair.refreshToken,
      accessExpiresAt: DateTime.now().toUtc().add(Duration(seconds: pair.expiresIn)),
      refreshExpiresAt: pair.refreshExpiresAt,
    );
    await tokens.write(session);
    expect((await api.devices.list()).where((d) => d.isCurrent), hasLength(1));

    // Invalidate the access token locally: every call gets 401 and must share one refresh.
    final broken = AuthTokens(
      deviceId: session.deviceId,
      accessToken: 'not-a-jwt',
      refreshToken: session.refreshToken,
      accessExpiresAt: session.accessExpiresAt,
      refreshExpiresAt: session.refreshExpiresAt,
    );
    await tokens.write(broken);
    final lists = await Future.wait(List.generate(5, (_) => api.devices.list()));
    expect(lists, everyElement(isNotEmpty));
    expect(adapter.counts['/api/v1/auth/refresh'], 1);
    expect(expired, 0);
    final rotated = await tokens.read();
    expect(rotated!.refreshToken, isNot(session.refreshToken));

    // The rotated session still works; the old refresh token is now burnt (reuse detection
    // would revoke the device), so it is never sent again.
    expect(await api.devices.list(), isNotEmpty);
    await api.auth.logout();
  }, skip: skip);
}
