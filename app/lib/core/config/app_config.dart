/// Build-time configuration, passed with `--dart-define-from-file=config/<flavor>.json`
/// (or individual `--dart-define`s). Nothing secret lives here: the app has no secrets of
/// its own, only the user's tokens in secure storage.
library;

enum Flavor { dev, prod }

class AppConfig {
  const AppConfig({required this.flavor, required this.apiBaseUrl});

  /// Reads `KIOKU_FLAVOR` and `KIOKU_API_BASE_URL` from the compile-time environment.
  factory AppConfig.fromEnvironment() {
    const flavorName = String.fromEnvironment('KIOKU_FLAVOR', defaultValue: 'dev');
    const apiBaseUrl = String.fromEnvironment('KIOKU_API_BASE_URL');
    return AppConfig.parse(flavorName: flavorName, apiBaseUrl: apiBaseUrl);
  }

  /// Validates raw values; throws [ArgumentError] on a misconfigured build so a prod build
  /// can never silently talk to a dev server or over plain HTTP.
  factory AppConfig.parse({required String flavorName, required String apiBaseUrl}) {
    final flavor = Flavor.values.asNameMap()[flavorName];
    if (flavor == null) {
      throw ArgumentError.value(flavorName, 'KIOKU_FLAVOR', 'expected dev or prod');
    }
    final raw = apiBaseUrl.isEmpty && flavor == Flavor.dev ? _devDefaultUrl : apiBaseUrl;
    final uri = Uri.tryParse(raw);
    if (uri == null || !uri.hasScheme || uri.host.isEmpty) {
      throw ArgumentError.value(apiBaseUrl, 'KIOKU_API_BASE_URL', 'expected an absolute URL');
    }
    if (flavor == Flavor.prod && uri.scheme != 'https') {
      throw ArgumentError.value(apiBaseUrl, 'KIOKU_API_BASE_URL', 'prod requires https');
    }
    // The generated client uses absolute paths (`/api/v1/...`): keep only the origin.
    final origin = uri.replace(path: '', query: null, fragment: null).toString();
    return AppConfig(
      flavor: flavor,
      apiBaseUrl: origin.endsWith('/') ? origin.substring(0, origin.length - 1) : origin,
    );
  }

  static const _devDefaultUrl = 'http://localhost:8000';

  final Flavor flavor;

  /// Origin of the API, e.g. `https://api.example.com` (no trailing slash, no path).
  final String apiBaseUrl;

  bool get isDev => flavor == Flavor.dev;
}
