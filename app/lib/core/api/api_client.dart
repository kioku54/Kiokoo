import 'package:dio/dio.dart';

import '../config/app_config.dart';
import '../storage/token_store.dart';
import 'auth_interceptor.dart';
import 'generated/kioku_api.dart';
import 'generated/models.dart';

export 'generated/kioku_api.dart';
export 'generated/models.dart';

BaseOptions _baseOptions(AppConfig config) => BaseOptions(
  baseUrl: config.apiBaseUrl,
  connectTimeout: const Duration(seconds: 10),
  // Generous: some calls (books/init on a large file, lexicon PUT) do real work.
  receiveTimeout: const Duration(seconds: 30),
  sendTimeout: const Duration(seconds: 30),
  contentType: Headers.jsonContentType,
  responseType: ResponseType.json,
);

/// The app's API client: a dio with the [AuthInterceptor], wrapped by the generated [KiokuApi].
///
/// [adapter] replaces the HTTP transport (tests).
KiokuApi createKiokuApi({
  required AppConfig config,
  required TokenStore tokens,
  required void Function() onSessionExpired,
  HttpClientAdapter? adapter,
  DateTime Function()? clock,
}) {
  final dio = createAuthenticatedDio(
    config: config,
    tokens: tokens,
    onSessionExpired: onSessionExpired,
    adapter: adapter,
    clock: clock,
  );
  return KiokuApi(dio);
}

Dio createAuthenticatedDio({
  required AppConfig config,
  required TokenStore tokens,
  required void Function() onSessionExpired,
  HttpClientAdapter? adapter,
  DateTime Function()? clock,
}) {
  // The refresh call goes through a separate dio without the auth interceptor, so a 401 from
  // /auth/refresh can never recurse into another refresh.
  final refreshDio = Dio(_baseOptions(config));
  final dio = Dio(_baseOptions(config));
  if (adapter != null) {
    refreshDio.httpClientAdapter = adapter;
    dio.httpClientAdapter = adapter;
  }
  final authApi = AuthApi(refreshDio);
  dio.interceptors.add(
    AuthInterceptor(
      dio: dio,
      tokens: tokens,
      refresh: (refreshToken) => authApi.refresh(body: RefreshRequest(refreshToken: refreshToken)),
      onSessionExpired: onSessionExpired,
      clock: clock,
    ),
  );
  return dio;
}
