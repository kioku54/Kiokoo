import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kioku/core/api/api_exception.dart';

DioException _bad(int status, Object? data, {Map<String, List<String>> headers = const {}}) {
  final options = RequestOptions(path: '/x');
  return DioException.badResponse(
    statusCode: status,
    requestOptions: options,
    response: Response<Object?>(
      requestOptions: options,
      statusCode: status,
      data: data,
      headers: Headers.fromMap(headers),
    ),
  );
}

void main() {
  test('parses the backend error body', () {
    final e = ApiException.fromDio(
      _bad(401, {
        'error': {'code': 'invalid_credentials', 'message': 'invalid credentials'},
      }),
    );
    expect(e.kind, ApiFailureKind.unauthorized);
    expect(e.code, 'invalid_credentials');
    expect(e.statusCode, 401);
  });

  test('429 with Retry-After seconds', () {
    final e = ApiException.fromDio(
      _bad(
        429,
        {
          'error': {'code': 'rate_limited', 'message': '...'},
        },
        headers: {
          'retry-after': ['840'],
        },
      ),
    );
    expect(e.kind, ApiFailureKind.rateLimited);
    expect(e.retryAfter, const Duration(seconds: 840));
  });

  test('Retry-After as HTTP date', () {
    expect(
      ApiException.parseRetryAfter(
        'Sun, 27 Dec 2026 12:02:00 GMT',
        now: DateTime.utc(2026, 12, 27, 12),
      ),
      const Duration(minutes: 2),
    );
    expect(ApiException.parseRetryAfter('garbage'), isNull);
    expect(ApiException.parseRetryAfter(null), isNull);
    expect(ApiException.parseRetryAfter('-5'), isNull);
  });

  test('non-JSON error bodies and 5xx', () {
    final e = ApiException.fromDio(_bad(502, '<html>bad gateway</html>'));
    expect(e.kind, ApiFailureKind.server);
    expect(e.code, isNull);
  });

  test('connection problems are network failures', () {
    final options = RequestOptions(path: '/x');
    expect(
      ApiException.fromDio(DioException.connectionError(requestOptions: options, reason: 'x')).kind,
      ApiFailureKind.network,
    );
    expect(
      ApiException.fromDio(
        DioException.connectionTimeout(requestOptions: options, timeout: Duration.zero),
      ).kind,
      ApiFailureKind.network,
    );
    expect(
      ApiException.fromDio(DioException.requestCancelled(requestOptions: options, reason: null))
          .kind,
      ApiFailureKind.cancelled,
    );
  });
}
