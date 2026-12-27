import 'package:flutter_test/flutter_test.dart';
import 'package:kioku/core/routing/app_router.dart';
import 'package:kioku/features/auth/application/auth_controller.dart';

String? r(AuthState s, String location) => authRedirect(s, Uri.parse(location));

void main() {
  const out = SignedOut();
  const inn = SignedIn();
  const unknown = AuthUnknown();

  test('unknown session waits on the splash screen', () {
    expect(r(unknown, '/library'), '/splash');
    expect(r(unknown, '/splash'), isNull);
    expect(r(unknown, '/settings'), '/splash?from=%2Fsettings');
  });

  test('signed out goes to login, keeping the deep link', () {
    expect(r(out, '/library'), '/login');
    expect(r(out, '/processing'), '/login?from=%2Fprocessing');
    expect(r(out, '/login'), isNull);
    expect(r(out, '/splash?from=%2Fsettings'), '/login?from=%2Fsettings');
  });

  test('signed in leaves the gates for the wanted location', () {
    expect(r(inn, '/login'), '/library');
    expect(r(inn, '/splash'), '/library');
    expect(r(inn, '/login?from=%2Fprocessing'), '/processing');
    expect(r(inn, '/settings'), isNull);
  });

  test('from= cannot point outside the app or loop', () {
    expect(r(inn, '/login?from=https%3A%2F%2Fevil.example'), '/library');
    expect(r(inn, '/login?from=%2F%2Fevil.example'), '/library');
    expect(r(inn, '/login?from=%2Flogin'), '/library');
  });
}
