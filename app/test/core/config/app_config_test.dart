import 'package:flutter_test/flutter_test.dart';
import 'package:kioku/core/config/app_config.dart';

void main() {
  test('dev defaults to localhost', () {
    final c = AppConfig.parse(flavorName: 'dev', apiBaseUrl: '');
    expect(c.flavor, Flavor.dev);
    expect(c.apiBaseUrl, 'http://localhost:8000');
  });

  test('keeps only the origin', () {
    final c = AppConfig.parse(flavorName: 'prod', apiBaseUrl: 'https://api.example.com/api/v1/');
    expect(c.apiBaseUrl, 'https://api.example.com');
  });

  test('prod requires https and an explicit URL', () {
    expect(() => AppConfig.parse(flavorName: 'prod', apiBaseUrl: ''), throwsArgumentError);
    expect(
      () => AppConfig.parse(flavorName: 'prod', apiBaseUrl: 'http://api.example.com'),
      throwsArgumentError,
    );
  });

  test('unknown flavor is rejected', () {
    expect(() => AppConfig.parse(flavorName: 'staging', apiBaseUrl: ''), throwsArgumentError);
  });
}
