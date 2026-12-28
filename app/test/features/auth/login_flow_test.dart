import 'dart:async';

import 'package:dio/dio.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:kioku/app.dart';
import 'package:kioku/core/config/app_config.dart';
import 'package:kioku/core/providers.dart';
import 'package:kioku/core/storage/install_id.dart';
import 'package:kioku/core/storage/secure_store.dart';
import 'package:kioku/core/storage/token_store.dart';
import 'package:kioku/features/auth/application/login_controller.dart';
import 'package:kioku/features/auth/data/auth_repository.dart';
import 'package:kioku/features/auth/presentation/login_screen.dart';
import 'package:kioku/features/library/presentation/library_screen.dart';
import 'package:kioku/l10n/app_localizations_vi.dart';
import 'package:material_ui/material_ui.dart';

import '../../support/fake_backend.dart';

final vi = AppLocalizationsVi();
final now = DateTime.utc(2026, 12, 27, 12);

class Harness {
  Harness({Handler? handler, Map<String, String>? stored})
    : kv = InMemoryKeyValueStore(stored),
      server = FakeAuthServer() {
    adapter = FakeAdapter(handler ?? defaultHandler);
  }

  final InMemoryKeyValueStore kv;
  final FakeAuthServer server;
  late final FakeAdapter adapter;

  Future<ResponseBody> defaultHandler(Recorded r) async {
    if (r.path == loginPath) return jsonResponse(200, server.loginBody());
    if (r.path == logoutPath) return emptyResponse(204);
    if (r.path == refreshPath) return server.handleRefresh(r);
    if (!server.accepts(r.authorization)) return errorResponse(401, 'invalid_token');
    return jsonResponse(200, <Object>[]);
  }

  Iterable<Recorded> get logins => adapter.to(loginPath);

  Future<void> pump(WidgetTester tester) async {
    await tester.pumpWidget(
      ProviderScope(
        overrides: [
          appConfigProvider.overrideWithValue(
            const AppConfig(flavor: Flavor.dev, apiBaseUrl: 'http://api.test'),
          ),
          secureStoreProvider.overrideWithValue(kv),
          httpClientAdapterProvider.overrideWithValue(adapter),
          clockProvider.overrideWithValue(() => now),
        ],
        child: const KiokuApp(),
      ),
    );
    await tester.pumpAndSettle();
  }
}

Future<void> enterCredentials(WidgetTester tester, {String password = 'secret'}) async {
  await tester.enterText(find.byKey(const Key('login.username')), 'khoa');
  await tester.enterText(find.byKey(const Key('login.password')), password);
}

Future<void> tapAndSettle(WidgetTester tester, String key) async {
  await tester.tap(find.byKey(Key(key)));
  await tester.pumpAndSettle();
}

String? errorText(WidgetTester tester) {
  final finder = find.descendant(
    of: find.byKey(const Key('login.error')),
    matching: find.byType(Text),
  );
  return finder.evaluate().isEmpty ? null : tester.widget<Text>(finder).data;
}

void main() {
  testWidgets('no stored session → login screen', (tester) async {
    await Harness().pump(tester);
    expect(find.byType(LoginScreen), findsOneWidget);
    expect(find.text(vi.loginTitle), findsWidgets);
  });

  testWidgets('stored session → library, without any request', (tester) async {
    final h = Harness();
    await TokenStore(h.kv).write(h.server.tokens());
    await h.pump(tester);
    expect(find.byType(LibraryScreen), findsOneWidget);
    expect(find.text(vi.tabProcessing), findsOneWidget);
    expect(h.adapter.requests, isEmpty);
  });

  testWidgets('empty form shows validation errors and sends nothing', (tester) async {
    final h = Harness();
    await h.pump(tester);
    await tapAndSettle(tester, 'login.submit');
    expect(find.text(vi.usernameRequired), findsOneWidget);
    expect(find.text(vi.passwordRequired), findsOneWidget);
    expect(h.adapter.requests, isEmpty);
  });

  testWidgets('successful login stores tokens and opens the library', (tester) async {
    final h = Harness();
    await h.pump(tester);
    await enterCredentials(tester);
    await tapAndSettle(tester, 'login.submit');

    expect(find.byType(LibraryScreen), findsOneWidget);
    final body = h.logins.single.json!;
    expect(body['username'], 'khoa');
    expect(body['password'], 'secret');
    expect(body.containsKey('totp'), isFalse);
    expect(body['device_name'], startsWith('Kioku · '));
    final installId = await h.kv.read(InstallIdStore.storageKey);
    expect(installId, isNotNull);
    expect(body['install_id'], installId);
    expect((body['device_name'] as String).endsWith(installId!.substring(0, 8)), isTrue);
    expect((await TokenStore(h.kv).read())!.accessToken, 'access-1');
  });

  testWidgets('wrong credentials show the error and stay on login', (tester) async {
    final h = Harness(handler: (r) => errorResponse(401, 'invalid_credentials'));
    await h.pump(tester);
    await enterCredentials(tester, password: 'wrong');
    await tapAndSettle(tester, 'login.submit');

    expect(find.byType(LoginScreen), findsOneWidget);
    expect(errorText(tester), vi.errorInvalidCredentials);
    expect(await TokenStore(h.kv).read(), isNull);
  });

  testWidgets('TOTP step: enter code, sign in, remember that TOTP is used', (tester) async {
    final h = Harness();
    await h.pump(tester);
    await enterCredentials(tester);
    await tapAndSettle(tester, 'login.useTotp');
    expect(find.text(vi.totpTitle), findsOneWidget);
    expect(h.adapter.requests, isEmpty);

    await tester.enterText(find.byKey(const Key('login.totp')), '12a34');
    await tapAndSettle(tester, 'login.verify');
    expect(find.text(vi.totpInvalidFormat), findsOneWidget); // digits filtered: "1234"

    await tester.enterText(find.byKey(const Key('login.totp')), '123456');
    await tapAndSettle(tester, 'login.verify');
    expect(find.byType(LibraryScreen), findsOneWidget);
    expect(h.logins.single.json!['totp'], '123456');
    expect(h.kv.values[AuthRepository.totpHintKey], '1');
  });

  testWidgets('known TOTP account goes to the code step before any request', (tester) async {
    final h = Harness(stored: {AuthRepository.totpHintKey: '1'});
    await h.pump(tester);
    await enterCredentials(tester);
    await tapAndSettle(tester, 'login.submit');
    expect(find.text(vi.totpTitle), findsOneWidget);
    expect(h.logins, isEmpty);
  });

  testWidgets('backend code totp_required switches to the code step without an error', (
    tester,
  ) async {
    final h = Harness(handler: (r) => errorResponse(401, 'totp_required'));
    await h.pump(tester);
    await enterCredentials(tester);
    await tapAndSettle(tester, 'login.submit');
    expect(find.text(vi.totpTitle), findsOneWidget);
    expect(errorText(tester), isNull);
  });

  testWidgets('wrong TOTP code shows its error; back returns to the password step', (tester) async {
    final h = Harness(handler: (r) => errorResponse(401, 'invalid_credentials'));
    await h.pump(tester);
    await enterCredentials(tester);
    await tapAndSettle(tester, 'login.useTotp');
    await tester.enterText(find.byKey(const Key('login.totp')), '000000');
    await tapAndSettle(tester, 'login.verify');
    expect(errorText(tester), vi.errorInvalidTotp);

    await tapAndSettle(tester, 'login.back');
    expect(find.byKey(const Key('login.username')), findsOneWidget);
    expect(errorText(tester), isNull);
  });

  testWidgets('429 shows the wait and disables sign-in until Retry-After', (tester) async {
    final h = Harness(
      handler: (r) => errorResponse(
        429,
        'rate_limited',
        headers: {
          'retry-after': ['840'],
        },
      ),
    );
    await h.pump(tester);
    await enterCredentials(tester);
    await tapAndSettle(tester, 'login.submit');

    expect(errorText(tester), vi.errorRateLimited(vi.durationMinutes(14)));
    final button = tester.widget<FilledButton>(find.byKey(const Key('login.submit')));
    expect(button.onPressed, isNull);
    await tester.tap(find.byKey(const Key('login.submit')));
    await tester.pumpAndSettle();
    expect(h.logins, hasLength(1));
  });

  testWidgets('network failure shows a connection error', (tester) async {
    final h = Harness(handler: (r) => throw DioExceptionForTest.connection(r));
    await h.pump(tester);
    await enterCredentials(tester);
    await tapAndSettle(tester, 'login.submit');
    expect(errorText(tester), vi.errorNetwork);
  });

  testWidgets('server error shows the status', (tester) async {
    final h = Harness(handler: (r) => errorResponse(500, 'internal'));
    await h.pump(tester);
    await enterCredentials(tester);
    await tapAndSettle(tester, 'login.submit');
    expect(errorText(tester), vi.errorServer('500'));
  });

  testWidgets('logout from Settings revokes the device and returns to login', (tester) async {
    final h = Harness();
    await TokenStore(h.kv).write(h.server.tokens());
    await h.pump(tester);

    await tester.tap(find.text(vi.tabSettings));
    await tester.pumpAndSettle();
    await tapAndSettle(tester, 'settings.logout');
    await tapAndSettle(tester, 'settings.logout.confirm');

    expect(find.byType(LoginScreen), findsOneWidget);
    expect(h.adapter.to(logoutPath).single.authorization, 'Bearer access-1');
    expect(await TokenStore(h.kv).read(), isNull);
  });

  testWidgets('logout works offline (local session cleared anyway)', (tester) async {
    final h = Harness(handler: (r) => throw DioExceptionForTest.connection(r));
    await TokenStore(h.kv).write(h.server.tokens());
    await h.pump(tester);
    await tester.tap(find.text(vi.tabSettings));
    await tester.pumpAndSettle();
    await tapAndSettle(tester, 'settings.logout');
    await tapAndSettle(tester, 'settings.logout.confirm');
    expect(find.byType(LoginScreen), findsOneWidget);
    expect(await TokenStore(h.kv).read(), isNull);
  });

  testWidgets('server ending the session routes to login with a notice', (tester) async {
    final h = Harness();
    await TokenStore(h.kv).write(h.server.tokens());
    h.server
      ..expireAccess()
      ..revoked = true;
    await h.pump(tester);
    expect(find.byType(LibraryScreen), findsOneWidget);

    final container = ProviderScope.containerOf(tester.element(find.byType(LibraryScreen)));
    // Not awaited directly: dio's timers only advance while the test pumps.
    Object? failure;
    unawaited(
      container
          .read(kiokuApiProvider)
          .books
          .list()
          .then<void>((_) {}, onError: (Object e) => failure = e),
    );
    await tester.pumpAndSettle();

    expect(failure, isA<DioException>());
    expect(find.byType(LoginScreen), findsOneWidget);
    expect(find.text(vi.sessionExpired), findsOneWidget);
    expect(h.server.refreshCalls, 1);
  });
}

abstract final class DioExceptionForTest {
  static DioException connection(Recorded r) =>
      DioException.connectionError(requestOptions: r.options, reason: 'offline');
}
