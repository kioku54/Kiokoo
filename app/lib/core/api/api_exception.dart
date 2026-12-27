import 'package:dio/dio.dart';

/// What went wrong with an API call, in terms the UI can branch on.
enum ApiFailureKind {
  /// No response: offline, DNS, TLS, timeout.
  network,

  /// 401: bad credentials, or the session is gone.
  unauthorized,

  /// 429: see [ApiException.retryAfter].
  rateLimited,

  /// Any other 4xx/5xx.
  server,

  /// The request was cancelled by the app.
  cancelled,
}

/// A failed API call. The backend always answers errors with
/// `{"error": {"code": "...", "message": "..."}}` (backend/app/api/errors.py); [code] is the
/// stable snake_case identifier, [message] is English and only meant for logs.
class ApiException implements Exception {
  const ApiException({
    required this.kind,
    this.statusCode,
    this.code,
    this.message,
    this.retryAfter,
  });

  factory ApiException.fromDio(DioException e, {DateTime? now}) {
    switch (e.type) {
      case DioExceptionType.cancel:
        return const ApiException(kind: ApiFailureKind.cancelled);
      case DioExceptionType.connectionError:
      case DioExceptionType.connectionTimeout:
      case DioExceptionType.sendTimeout:
      case DioExceptionType.receiveTimeout:
      case DioExceptionType.transformTimeout:
        return ApiException(kind: ApiFailureKind.network, message: e.message);
      case DioExceptionType.badCertificate:
      case DioExceptionType.badResponse:
      case DioExceptionType.unknown:
        break;
    }
    final response = e.response;
    if (response == null) {
      return ApiException(kind: ApiFailureKind.network, message: e.message);
    }
    final status = response.statusCode;
    final (code, message) = _errorBody(response.data);
    return ApiException(
      kind: switch (status) {
        401 => ApiFailureKind.unauthorized,
        429 => ApiFailureKind.rateLimited,
        _ => ApiFailureKind.server,
      },
      statusCode: status,
      code: code,
      message: message,
      retryAfter: status == 429
          ? parseRetryAfter(response.headers.value('retry-after'), now: now)
          : null,
    );
  }

  final ApiFailureKind kind;
  final int? statusCode;
  final String? code;
  final String? message;

  /// From the `Retry-After` header of a 429, when present and valid.
  final Duration? retryAfter;

  static (String?, String?) _errorBody(Object? data) {
    if (data is Map && data['error'] is Map) {
      final error = data['error'] as Map;
      final code = error['code'];
      final message = error['message'];
      return (code is String ? code : null, message is String ? message : null);
    }
    return (null, null);
  }

  /// `Retry-After` is either delta-seconds or an HTTP-date (RFC 9110 §10.2.3).
  static Duration? parseRetryAfter(String? value, {DateTime? now}) {
    if (value == null) return null;
    final trimmed = value.trim();
    final seconds = int.tryParse(trimmed);
    if (seconds != null) return seconds < 0 ? null : Duration(seconds: seconds);
    try {
      final at = HttpDate.parse(trimmed);
      final diff = at.difference(now ?? DateTime.now());
      return diff.isNegative ? Duration.zero : diff;
    } on FormatException {
      return null;
    }
  }

  @override
  String toString() => 'ApiException($kind, status: $statusCode, code: $code)';
}

/// Minimal RFC 1123 date parser (`Sun, 06 Nov 1994 08:49:37 GMT`), so this file does not
/// need `dart:io` (which is unavailable on the web).
abstract final class HttpDate {
  static const _months = {
    'Jan': 1, 'Feb': 2, 'Mar': 3, 'Apr': 4, 'May': 5, 'Jun': 6, //
    'Jul': 7, 'Aug': 8, 'Sep': 9, 'Oct': 10, 'Nov': 11, 'Dec': 12,
  };
  static final _re = RegExp(
    r'^[A-Za-z]{3}, (\d{2}) ([A-Za-z]{3}) (\d{4}) (\d{2}):(\d{2}):(\d{2}) GMT$',
  );

  static DateTime parse(String value) {
    final m = _re.firstMatch(value);
    final month = m == null ? null : _months[m.group(2)];
    if (m == null || month == null) throw FormatException('not an HTTP date', value);
    return DateTime.utc(
      int.parse(m.group(3)!),
      month,
      int.parse(m.group(1)!),
      int.parse(m.group(4)!),
      int.parse(m.group(5)!),
      int.parse(m.group(6)!),
    );
  }
}
