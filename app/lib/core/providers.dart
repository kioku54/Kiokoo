import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'api/api_client.dart';
import 'config/app_config.dart';
import 'db/app_database.dart';
import 'storage/install_id.dart';
import 'storage/secure_store.dart';
import 'storage/token_store.dart';

/// Overridden in `main()` with the build's configuration.
final appConfigProvider = Provider<AppConfig>(
  (ref) => throw UnimplementedError('appConfigProvider must be overridden'),
);

final secureStoreProvider = Provider<SecureKeyValueStore>((ref) => FlutterSecureKeyValueStore());

final tokenStoreProvider = Provider<TokenStore>(
  (ref) => TokenStore(ref.watch(secureStoreProvider)),
);

final installIdProvider = Provider<InstallIdStore>(
  (ref) => InstallIdStore(ref.watch(secureStoreProvider)),
);

/// Replaces the HTTP transport (tests); null = the platform default.
final httpClientAdapterProvider = Provider<HttpClientAdapter?>((ref) => null);

/// Fires when the server ends the session (refresh rejected). `AuthController` listens and
/// routes to login. A plain stream keeps the API layer independent of the auth feature.
class SessionEvents {
  final _expired = StreamController<void>.broadcast();

  Stream<void> get expired => _expired.stream;

  void sessionExpired() {
    if (!_expired.isClosed) _expired.add(null);
  }

  Future<void> close() => _expired.close();
}

final sessionEventsProvider = Provider<SessionEvents>((ref) {
  final events = SessionEvents();
  ref.onDispose(events.close);
  return events;
});

final kiokuApiProvider = Provider<KiokuApi>((ref) {
  final events = ref.watch(sessionEventsProvider);
  return createKiokuApi(
    config: ref.watch(appConfigProvider),
    tokens: ref.watch(tokenStoreProvider),
    adapter: ref.watch(httpClientAdapterProvider),
    onSessionExpired: events.sessionExpired,
  );
});

final appDatabaseProvider = Provider<AppDatabase>((ref) {
  final db = AppDatabase.open();
  ref.onDispose(db.close);
  return db;
});
