import 'dart:async';

import 'package:dio/dio.dart';

import '../storage/token_store.dart';
import 'generated/kioku_api.dart' show kPublicEndpoint;
import 'generated/models.dart';

/// Calls `POST /auth/refresh` (on a Dio *without* this interceptor).
typedef RefreshTokens = Future<TokenPairResponse> Function(String refreshToken);

/// Attaches the access token and transparently refreshes it on 401 (D-8).
///
/// Refresh is **single-flight**: the backend rotates the refresh token on every use and
/// treats a reused one as theft (revoking the device), so two concurrent refreshes with the
/// same token would log the user out. All requests that hit 401 while a refresh is running
/// wait for that one refresh, then retry once with the new access token.
///
/// * A request that fails with an access token that has already been replaced retries with
///   the current one, without another refresh.
/// * A retried request is never refreshed again: no loops.
/// * The refresh endpoint rejecting the token (4xx) ends the session: tokens are cleared and
///   [onSessionExpired] is called once. A network error or 5xx keeps the session (the app
///   works offline); the original 401 is passed on.
/// * The new pair is stored with a compare-and-set, so a refresh that finishes after a
///   logout cannot bring the session back.
class AuthInterceptor extends Interceptor {
  AuthInterceptor({
    required this._dio,
    required this._tokens,
    required this._refresh,
    required this._onSessionExpired,
    DateTime Function()? clock,
  }) : _clock = clock ?? DateTime.now;

  static const _sentTokenKey = 'kioku.auth.sent_token';
  static const _retriedKey = 'kioku.auth.retried';

  final Dio _dio;
  final TokenStore _tokens;
  final RefreshTokens _refresh;
  final void Function() _onSessionExpired;
  final DateTime Function() _clock;

  Future<_Outcome>? _inflight;

  @override
  Future<void> onRequest(RequestOptions options, RequestInterceptorHandler handler) async {
    if (options.extra[kPublicEndpoint] != true) {
      final current = await _tokens.read();
      if (current != null) {
        options.headers['Authorization'] = 'Bearer ${current.accessToken}';
        options.extra[_sentTokenKey] = current.accessToken;
      } else {
        options.headers.remove('Authorization');
        options.extra.remove(_sentTokenKey);
      }
    }
    handler.next(options);
  }

  @override
  Future<void> onError(DioException err, ErrorInterceptorHandler handler) async {
    final options = err.requestOptions;
    final sent = options.extra[_sentTokenKey];
    if (err.response?.statusCode != 401 ||
        options.extra[kPublicEndpoint] == true ||
        options.extra[_retriedKey] == true ||
        sent is! String ||
        !_replayable(options.data)) {
      return handler.next(err);
    }

    final outcome = await _refreshAfter(sent);
    if (outcome is! _Refreshed) return handler.next(err);

    final data = options.data;
    final retry = options.copyWith(
      data: data is FormData ? data.clone() : data,
      extra: {...options.extra, _retriedKey: true},
    );
    try {
      handler.resolve(await _dio.fetch<dynamic>(retry));
    } on DioException catch (e) {
      handler.next(e);
    }
  }

  /// Bodies that can be sent a second time (a raw stream cannot).
  static bool _replayable(Object? data) => data is! Stream;

  Future<_Outcome> _refreshAfter(String sentAccessToken) async {
    final current = await _tokens.read();
    if (current == null) return const _Ended();
    if (current.accessToken != sentAccessToken) return _Refreshed(current);
    return _inflight ??= _refreshOnce(current).whenComplete(() => _inflight = null);
  }

  Future<_Outcome> _refreshOnce(AuthTokens current) async {
    final TokenPairResponse pair;
    try {
      pair = await _refresh(current.refreshToken);
    } on DioException catch (e) {
      final status = e.response?.statusCode;
      if (status != null && status >= 400 && status < 500 && status != 429) {
        // Rejected (expired, revoked, reused): the session is over.
        final cleared = await _clearIfCurrent(current);
        if (cleared) _onSessionExpired();
        return const _Ended();
      }
      return const _Failed();
    }

    final next = AuthTokens(
      deviceId: pair.deviceId,
      accessToken: pair.accessToken,
      refreshToken: pair.refreshToken,
      accessExpiresAt: _clock().toUtc().add(Duration(seconds: pair.expiresIn)),
      refreshExpiresAt: pair.refreshExpiresAt,
    );
    final stored = await _tokens.replace(expected: current, next: next);
    return stored ? _Refreshed(next) : const _Ended();
  }

  Future<bool> _clearIfCurrent(AuthTokens expected) async {
    final now = await _tokens.read();
    if (now == null || now.refreshToken != expected.refreshToken) return false;
    await _tokens.clear();
    return true;
  }
}

sealed class _Outcome {
  const _Outcome();
}

final class _Refreshed extends _Outcome {
  const _Refreshed(this.tokens);
  final AuthTokens tokens;
}

/// The session is gone (rejected refresh, logout meanwhile).
final class _Ended extends _Outcome {
  const _Ended();
}

/// Transient failure (network, 5xx, 429): keep the session.
final class _Failed extends _Outcome {
  const _Failed();
}
