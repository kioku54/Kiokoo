import 'dart:async';
import 'dart:convert';

import 'package:meta/meta.dart';

import 'secure_store.dart';

/// The device's token pair. Stored as one JSON value under one key, so the access and the
/// (rotated) refresh token are always written together: a crash can never leave a new
/// access token next to an old, already-rotated refresh token.
@immutable
class AuthTokens {
  const AuthTokens({
    required this.deviceId,
    required this.accessToken,
    required this.refreshToken,
    required this.accessExpiresAt,
    required this.refreshExpiresAt,
  });

  factory AuthTokens.fromJson(Map<String, dynamic> json) => AuthTokens(
    deviceId: json['device_id'] as String,
    accessToken: json['access_token'] as String,
    refreshToken: json['refresh_token'] as String,
    accessExpiresAt: DateTime.parse(json['access_expires_at'] as String),
    refreshExpiresAt: DateTime.parse(json['refresh_expires_at'] as String),
  );

  /// Server-assigned id of this login (`devices.id`), used for `PUT /devices/{id}/push-token`.
  final String deviceId;
  final String accessToken;
  final String refreshToken;
  final DateTime accessExpiresAt;
  final DateTime refreshExpiresAt;

  Map<String, dynamic> toJson() => {
    'device_id': deviceId,
    'access_token': accessToken,
    'refresh_token': refreshToken,
    'access_expires_at': accessExpiresAt.toUtc().toIso8601String(),
    'refresh_expires_at': refreshExpiresAt.toUtc().toIso8601String(),
  };

  /// Never print tokens.
  @override
  String toString() => 'AuthTokens(device: $deviceId)';
}

/// Holds the current [AuthTokens], cached in memory, persisted in secure storage.
///
/// Updates are applied to the cache synchronously and persisted in call order, so readers
/// in this isolate always see the latest value. [replace] is a compare-and-set: a refresh
/// that finishes after a logout (or a new login) must not resurrect the old session.
class TokenStore {
  TokenStore(this._kv);

  static const storageKey = 'kioku.auth.tokens.v1';

  final SecureKeyValueStore _kv;
  AuthTokens? _cached;
  bool _loaded = false;
  Future<void> _writes = Future.value();

  Future<AuthTokens?> read() async {
    if (!_loaded) {
      await _writes;
      if (!_loaded) {
        final raw = await _kv.read(storageKey);
        if (!_loaded) {
          _cached = _decode(raw);
          _loaded = true;
        }
      }
    }
    return _cached;
  }

  /// Stores a new session (after login).
  Future<void> write(AuthTokens tokens) => _set(tokens);

  /// Replaces [expected] by [next] if [expected] is still the current session (same refresh
  /// token). Returns false, writing nothing, when the session changed meanwhile.
  Future<bool> replace({required AuthTokens expected, required AuthTokens next}) async {
    final current = await read();
    if (current == null || current.refreshToken != expected.refreshToken) return false;
    await _set(next);
    return true;
  }

  Future<void> clear() => _set(null);

  Future<void> _set(AuthTokens? tokens) {
    _cached = tokens;
    _loaded = true;
    final write = _writes.then(
      (_) => tokens == null
          ? _kv.delete(storageKey)
          : _kv.write(storageKey, jsonEncode(tokens.toJson())),
    );
    // Keep the chain alive after a failed write; the failure still reaches this caller.
    _writes = write.catchError((Object _) {});
    return write;
  }

  static AuthTokens? _decode(String? raw) {
    if (raw == null) return null;
    try {
      return AuthTokens.fromJson(jsonDecode(raw) as Map<String, dynamic>);
    } on Object {
      return null; // corrupt or from an incompatible version: treat as logged out
    }
  }
}
