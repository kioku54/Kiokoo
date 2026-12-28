import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';

import '../../../core/api/api_client.dart';
import '../../../core/api/api_exception.dart';
import '../../../core/storage/install_id.dart';
import '../../../core/storage/secure_store.dart';
import '../../../core/storage/token_store.dart';

/// Login and logout against `/auth` (D-8). Throws [ApiException] on failure.
class AuthRepository {
  AuthRepository({
    required this._api,
    required this._tokens,
    required this._prefs,
    required this._installId,
    DateTime Function()? clock,
  }) : _clock = clock ?? DateTime.now;

  /// Remembers that this account uses TOTP, so the next login asks for the code up front
  /// instead of spending one of the 5 attempts / 15 min on a request that must fail.
  static const totpHintKey = 'kioku.auth.totp_hint';

  final AuthApi _api;
  final TokenStore _tokens;
  final SecureKeyValueStore _prefs;
  final InstallIdStore _installId;
  final DateTime Function() _clock;

  Future<bool> hasSession() async => await _tokens.read() != null;

  Future<bool> totpHint() async => await _prefs.read(totpHintKey) == '1';

  Future<void> login({required String username, required String password, String? totp}) async {
    final TokenPairResponse pair;
    try {
      pair = await _api.login(
        body: LoginRequest(
          username: username,
          password: password,
          totp: totp,
          deviceName: await deviceName(),
          // Same installation → the server reuses its device row instead of adding one.
          installId: await _installId.get(),
        ),
      );
    } on DioException catch (e) {
      throw ApiException.fromDio(e, now: _clock());
    }
    await _tokens.write(
      AuthTokens(
        deviceId: pair.deviceId,
        accessToken: pair.accessToken,
        refreshToken: pair.refreshToken,
        accessExpiresAt: _clock().toUtc().add(Duration(seconds: pair.expiresIn)),
        refreshExpiresAt: pair.refreshExpiresAt,
      ),
    );
    if (totp != null && totp.isNotEmpty) await _prefs.write(totpHintKey, '1');
  }

  /// Revokes this device on the server (best effort, short timeout) and always forgets the
  /// local tokens, even offline: the user asked to be signed out.
  Future<void> logout() async {
    if (await _tokens.read() != null) {
      try {
        await _api.logout().timeout(const Duration(seconds: 5));
      } on Object catch (e) {
        debugPrint('logout: server revoke failed (${e.runtimeType}); clearing local session');
      }
    }
    await _tokens.clear();
  }

  /// Name shown in Settings → devices, e.g. `Kioku · android · 1a2b3c4d`.
  Future<String> deviceName() async {
    final id = await _installId.get();
    final platform = kIsWeb ? 'web' : defaultTargetPlatform.name;
    return 'Kioku · $platform · ${id.substring(0, 8)}';
  }
}
