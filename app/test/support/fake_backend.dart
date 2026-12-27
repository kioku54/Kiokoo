import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:kioku/core/storage/token_store.dart';

/// A recorded request.
class Recorded {
  Recorded(this.options, this.body);

  final RequestOptions options;
  final String? body;

  String get path => options.uri.path;
  String? get authorization => options.headers['Authorization'] as String?;
  Map<String, dynamic>? get json =>
      body == null || body!.isEmpty ? null : jsonDecode(body!) as Map<String, dynamic>;
}

typedef Handler = FutureOr<ResponseBody> Function(Recorded request);

/// An [HttpClientAdapter] that answers from a Dart function and records every request.
class FakeAdapter implements HttpClientAdapter {
  FakeAdapter(this.handler);

  Handler handler;
  final List<Recorded> requests = [];

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    String? body;
    if (requestStream != null) {
      final bytes = await requestStream.fold<List<int>>([], (acc, chunk) => acc..addAll(chunk));
      body = utf8.decode(bytes);
    }
    final recorded = Recorded(options, body);
    requests.add(recorded);
    return handler(recorded);
  }

  @override
  void close({bool force = false}) {}

  Iterable<Recorded> to(String path) => requests.where((r) => r.path == path);
}

ResponseBody jsonResponse(int status, Object? body, {Map<String, List<String>>? headers}) =>
    ResponseBody.fromString(
      jsonEncode(body),
      status,
      headers: {
        Headers.contentTypeHeader: [Headers.jsonContentType],
        ...?headers,
      },
    );

ResponseBody errorResponse(int status, String code, {Map<String, List<String>>? headers}) =>
    jsonResponse(status, {
      'error': {'code': code, 'message': code},
    }, headers: headers);

ResponseBody emptyResponse(int status) => ResponseBody.fromString('', status);

const refreshPath = '/api/v1/auth/refresh';
const loginPath = '/api/v1/auth/login';
const logoutPath = '/api/v1/auth/logout';
const deviceId = '7f8e2a8c-0000-4000-8000-000000000001';

/// Simulates the backend's token rules (backend/app/auth/service.py): access tokens are
/// valid until replaced, refresh tokens rotate on every use, and reusing an old refresh
/// token revokes the device. So a test fails loudly if the client ever refreshes twice with
/// the same token.
class FakeAuthServer {
  FakeAuthServer({this.refreshDelay});

  /// Holds refresh responses until completed (to line up concurrent 401s).
  Completer<void>? refreshDelay;
  int _generation = 1;
  bool revoked = false;
  int refreshCalls = 0;

  String get access => 'access-$_generation';
  String get refresh => '$deviceId.refresh-$_generation';

  /// Tokens matching the server's current state.
  AuthTokens tokens() => AuthTokens(
    deviceId: deviceId,
    accessToken: access,
    refreshToken: refresh,
    accessExpiresAt: DateTime.utc(2030),
    refreshExpiresAt: DateTime.utc(2030),
  );

  /// Makes the current access token expire (the next refresh issues a new one).
  void expireAccess() => _expiredAccess = access;
  String? _expiredAccess;

  Map<String, Object?> _pair() => {
    'device_id': deviceId,
    'access_token': access,
    'token_type': 'bearer',
    'expires_in': 900,
    'refresh_token': refresh,
    'refresh_expires_at': '2030-01-01T00:00:00Z',
  };

  Future<ResponseBody> handleRefresh(Recorded r) async {
    refreshCalls++;
    final presented = r.json?['refresh_token'];
    await refreshDelay?.future;
    if (revoked) return errorResponse(401, 'invalid_token');
    if (presented != refresh) {
      revoked = true; // reuse detection
      return errorResponse(401, 'invalid_token');
    }
    _generation++;
    return jsonResponse(200, _pair());
  }

  bool accepts(String? authorization) =>
      !revoked && authorization == 'Bearer $access' && _expiredAccess != access;

  Map<String, Object?> loginBody() => _pair();
}
