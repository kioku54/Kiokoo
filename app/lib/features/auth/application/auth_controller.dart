import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../core/providers.dart';
import '../data/auth_repository.dart';

final authRepositoryProvider = Provider<AuthRepository>(
  (ref) => AuthRepository(
    api: ref.watch(kiokuApiProvider).auth,
    tokens: ref.watch(tokenStoreProvider),
    prefs: ref.watch(secureStoreProvider),
    installId: ref.watch(installIdProvider),
  ),
);

/// Why the user is signed out; the login screen explains [expired].
enum SignOutReason { none, userLogout, expired }

sealed class AuthState {
  const AuthState();
}

/// Reading secure storage at startup.
final class AuthUnknown extends AuthState {
  const AuthUnknown();
}

final class SignedOut extends AuthState {
  const SignedOut([this.reason = SignOutReason.none]);
  final SignOutReason reason;
}

final class SignedIn extends AuthState {
  const SignedIn();
}

final authControllerProvider = NotifierProvider<AuthController, AuthState>(AuthController.new);

/// The session state the router redirects on. Starts as [AuthUnknown], then [SignedIn] when
/// tokens are stored (no network needed: the app works offline) or [SignedOut].
class AuthController extends Notifier<AuthState> {
  @override
  AuthState build() {
    final sub = ref.watch(sessionEventsProvider).expired.listen((_) => _expired());
    ref.onDispose(sub.cancel);
    unawaited(_restore());
    return const AuthUnknown();
  }

  AuthRepository get _repo => ref.read(authRepositoryProvider);

  Future<void> _restore() async {
    final hasSession = await _repo.hasSession();
    if (ref.mounted && state is AuthUnknown) {
      state = hasSession ? const SignedIn() : const SignedOut();
    }
  }

  /// Throws `ApiException` on failure (the login screen shows it).
  Future<void> login({required String username, required String password, String? totp}) async {
    await _repo.login(username: username, password: password, totp: totp);
    if (ref.mounted) state = const SignedIn();
  }

  Future<void> logout() async {
    await _repo.logout();
    if (ref.mounted) state = const SignedOut(SignOutReason.userLogout);
  }

  void _expired() {
    if (state is! SignedOut) state = const SignedOut(SignOutReason.expired);
  }
}
